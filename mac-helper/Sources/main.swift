// Flipper Bridge: owns the connection to the Flipper and types its button
// presses into Claude.  The Python bridge connects through a local socket to
// exchange messages with the Flipper; it has no way to request typing.
import AppKit

final class Client {
    private let fd: Int32
    private var source: DispatchSourceRead?
    private var buffer = LineBuffer(limit: 65536)
    var onLine: ((Data) -> Void)?
    var onClose: (() -> Void)?
    private var closed = false

    init(fd: Int32) {
        self.fd = fd
        _ = fcntl(fd, F_SETFL, O_NONBLOCK)
        var on: Int32 = 1
        setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &on, 4)
        let s = DispatchSource.makeReadSource(fileDescriptor: fd, queue: .main)
        s.setEventHandler { [weak self] in self?.readable() }
        s.setCancelHandler { Darwin.close(fd) }
        source = s
        s.resume()
    }

    private func readable() {
        var b = [UInt8](repeating: 0, count: 16384)
        let n = read(fd, &b, b.count)
        if n < 0 && (errno == EAGAIN || errno == EINTR) { return }
        guard n > 0 else { return close() }
        for l in buffer.add(Data(b[0..<n])) where !closed { onLine?(l) }
    }

    func send(_ line: Data) {
        let d = [UInt8](line) + [10]
        // Lines are tiny; a client that lets the socket buffer fill up is dead.
        if !closed, write(fd, d, d.count) != d.count { close() }
    }

    func close() {
        guard !closed else { return }
        closed = true
        source?.cancel()
        onClose?()
    }
}

final class Helper {
    private let typist = Typist()
    private var listener: DispatchSourceRead?
    private var client: Client?
    private var link: Link?              // Claude Buddy has answered on this one
    private var trying: [Link] = []      // still waiting for an answer
    private var bleRetry = Date.distantPast
    private var bleBackoff = BleBackoff()
    private var paired: Bool {  // only affects waiting times
        get { UserDefaults.standard.bool(forKey: "paired") }
        set { UserDefaults.standard.set(newValue, forKey: "paired") }
    }
    private var lastClient = Date()

    func start() {
        let path = runtimeDir + "/claude-flipper-helper.sock"
        var addr = sockaddr_un()
        addr.sun_family = sa_family_t(AF_UNIX)
        withUnsafeMutableBytes(of: &addr.sun_path) { $0.copyBytes(from: Array(path.utf8.prefix(103))) }
        func call(_ f: (Int32, UnsafePointer<sockaddr>, socklen_t) -> Int32, _ s: Int32) -> Int32 {
            withUnsafePointer(to: &addr) { $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { f(s, $0, socklen_t(MemoryLayout<sockaddr_un>.size)) } }
        }
        let probe = socket(AF_UNIX, SOCK_STREAM, 0)
        if call(connect, probe) == 0 { log("already running"); exit(0) }
        close(probe)
        unlink(path)
        let fd = socket(AF_UNIX, SOCK_STREAM, 0)
        umask(0o177)
        guard call(bind, fd) == 0, listen(fd, 4) == 0 else { log("cannot listen: \(errno)"); exit(1) }
        umask(0o077)
        let s = DispatchSource.makeReadSource(fileDescriptor: fd, queue: .main)
        s.setEventHandler { [weak self] in
            let c = accept(fd, nil, nil)
            if c >= 0 { self?.accepted(c) }
        }
        listener = s
        s.resume()
        Timer.scheduledTimer(withTimeInterval: 2, repeats: true) { [weak self] _ in self?.tick() }
        log("started, waiting for the bridge")
        #if !TESTING
        if !AXIsProcessTrusted(), !UserDefaults.standard.bool(forKey: "asked") {
            UserDefaults.standard.set(true, forKey: "asked")
            typist.askForPermission()
        }
        #endif
    }

    private func accepted(_ fd: Int32) {
        var uid = uid_t(), gid = gid_t()
        guard client == nil, getpeereid(fd, &uid, &gid) == 0, uid == getuid() else { close(fd); return }
        let c = Client(fd: fd)
        client = c
        c.onLine = { [weak self] in self?.fromBridge($0) }
        c.onClose = { [weak self] in self?.bridgeGone() }
        log("bridge connected")
        tick()
    }

    private func bridgeGone() {
        log("bridge disconnected")
        client = nil
        lastClient = Date()
        typist.reset()
        // Without a session the Flipper should show that Claude is gone.
        let all = trying + [link].compactMap { $0 }
        link = nil
        trying = []
        all.forEach { $0.close() }
    }

    // MARK: Finding the Flipper

    private func usbPort() -> String? {
        #if TESTING
        if let p = ProcessInfo.processInfo.environment["FBH_PORT"] { return p }
        #endif
        let want = "cu.usbmodemflip_" + petName(flipperName)
        return (try? FileManager.default.contentsOfDirectory(atPath: "/dev"))?
            .first { $0.lowercased().hasPrefix(want) }.map { "/dev/" + $0 }
    }

    private func tick() {
        guard client != nil else {
            // Started on demand by the session hook, so no need to stay around.
            if Date().timeIntervalSince(lastClient) > 600 { log("idle, quitting"); exit(0) }
            return
        }
        guard link == nil else { return }
        let ev = LinkEvents(
            up: { [weak self] in self?.linkUp($0, $1) },
            line: { [weak self] in self?.fromFlipper($0, $1) },
            down: { [weak self] in self?.linkDown($0) })
        if let port = usbPort() {
            // On the cable the app uses USB.  Bluetooth would only find the
            // firmware's own service, which never answers.
            trying.filter { $0.via == "ble" }.forEach { $0.close() }
            if !trying.contains(where: { $0.via == "usb" }), let l = SerialLink(path: port, events: ev) {
                trying.append(l)
                l.start()
            }
        } else if trying.isEmpty, Date() > bleRetry {
            #if !TESTING
            let l = BleLink(name: flipperName, pairing: !paired, events: ev)
            trying.append(l)
            l.start()
            #endif
        }
    }

    private func linkUp(_ l: Link, _ first: Data) {
        trying.removeAll { $0 === l }
        guard link == nil, let client else { return l.close() }
        link = l
        if l.via == "ble", !paired { paired = true }
        trying.forEach { $0.close() }
        log("Flipper connected over \(l.via)")
        client.send(Message.encode("link", ["up": true, "via": l.via]))
        client.send(first)
    }

    private func linkDown(_ l: Link) {
        trying.removeAll { $0 === l }
        if let b = l as? BleLink { bleRetry = Date().addingTimeInterval(bleBackoff.pause(after: b.result, paired: paired)) }
        guard link === l else { return }
        link = nil
        log("Flipper disconnected")
        typist.reset()
        client?.close()  // the bridge reconnects and starts afresh
    }

    // MARK: Messages

    private func fromFlipper(_ l: Link, _ line: Data) {
        guard link === l else { return }
        if let m = Message(line) { typist.handle(m) }
        client?.send(line)
    }

    private func fromBridge(_ line: Data) {
        guard let link, let m = Message(line) else { return }
        switch m.type {
        case "cmdmap": typist.setCommands(m.data)
        case "ping" where link.rssi != nil: link.send(Message.encode("ping", ["rssi": link.rssi!]))
        default: link.send(line)
        }
    }
}

signal(SIGPIPE, SIG_IGN)
let app = NSApplication.shared
app.setActivationPolicy(.accessory)
let helper = Helper()
helper.start()
app.run()
