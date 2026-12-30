import CoreBluetooth
import Foundation

/// A connection on which Claude Buddy has answered.
protocol Link: AnyObject {
    var via: String { get }
    var rssi: Int? { get }
    /// Call once the link is registered: it may fail, and report `down`, right away.
    func start()
    func send(_ line: Data)
    func close()
}

/// Callbacks run on the main queue.
struct LinkEvents {
    var up: (Link, Data) -> Void      // the app answered; Data is its first line
    var line: (Link, Data) -> Void
    var down: (Link) -> Void
}

// MARK: - USB

final class SerialLink: Link {
    let via = "usb"
    let rssi: Int? = nil
    private let fd: Int32
    private let events: LinkEvents
    private var source: DispatchSourceRead?
    private var buffer = LineBuffer(limit: 8192)
    private var isUp = false
    private var closed = false

    init?(path: String, events: LinkEvents) {
        fd = open(path, O_RDWR | O_NOCTTY | O_NONBLOCK)
        guard fd >= 0 else { return nil }
        self.events = events
        var t = termios()
        tcgetattr(fd, &t); cfmakeraw(&t); cfsetspeed(&t, speed_t(B115200)); tcsetattr(fd, TCSANOW, &t)
        _ = ioctl(fd, TIOCEXCL)
        let fd = self.fd
        let s = DispatchSource.makeReadSource(fileDescriptor: fd, queue: .main)
        s.setEventHandler { [weak self] in self?.readable() }
        s.setCancelHandler { tcflush(fd, TCIOFLUSH); _ = ioctl(fd, TIOCNXCL); Darwin.close(fd) }
        source = s
        s.resume()
    }

    func start() {
        send(Message.encode("ping"))
        DispatchQueue.main.asyncAfter(deadline: .now() + 2) { [weak self] in
            if let self, !self.isUp { self.close() }
        }
    }

    private func readable() {
        var b = [UInt8](repeating: 0, count: 4096)
        let n = read(fd, &b, b.count)
        if n < 0 && (errno == EAGAIN || errno == EINTR) { return }
        guard n > 0 else { return close() }
        for line in buffer.add(Data(b[0..<n])) {
            if isUp {
                events.line(self, line)
            } else if let m = Message(line), m.type == "hello" || m.type == "pong" {
                isUp = true
                events.up(self, line)
            }
            if closed { return }
        }
        // With the app closed this is the firmware's command line, which echoes
        // our ping.  Let go at once so qFlipper can use the port.
        if !isUp, buffer.rest.range(of: Data("\"ping\"".utf8)) != nil { close() }
    }

    func send(_ line: Data) {
        let d = [UInt8](line) + [10]
        var off = 0
        var waits = 0
        while off < d.count, !closed {
            let n = d[off...].withUnsafeBytes { write(fd, $0.baseAddress, $0.count) }
            if n > 0 { off += n; continue }
            guard errno == EAGAIN, waits < 100 else { return close() }
            waits += 1
            usleep(2000)
        }
    }

    func close() {
        guard !closed else { return }
        closed = true
        source?.cancel()
        events.down(self)
    }
}

// MARK: - Bluetooth

final class BleLink: NSObject, Link, CBCentralManagerDelegate, CBPeripheralDelegate {
    private static let tx = CBUUID(string: "19ed82ae-ed21-4c9d-4145-228e61fe0000")  // Flipper → Mac
    private static let rx = CBUUID(string: "19ed82ae-ed21-4c9d-4145-228e62fe0000")  // Mac → Flipper

    let via = "ble"
    private(set) var rssi: Int?
    private let wantedName: String
    private let events: LinkEvents
    private var central: CBCentralManager!
    private var peripheral: CBPeripheral?
    private var rxChar: CBCharacteristic?
    private var outbox: [Data] = []
    private var buffer = LineBuffer(limit: 8192)
    private var isUp = false
    private var closed = false
    private var hello: Timer?
    private let patience: TimeInterval
    /// How the attempt ended; decides when to try again.
    private(set) var result = BleBackoff.Result.dropped

    /// `pairing`: the PIN may still have to be typed, so allow time for that.
    init(name: String, pairing: Bool, events: LinkEvents) {
        wantedName = petName(name)
        patience = pairing ? 60 : 15
        self.events = events
        super.init()
    }

    func start() { central = CBCentralManager(delegate: self, queue: .main) }

    func centralManagerDidUpdateState(_ c: CBCentralManager) {
        guard !closed else { return }
        switch c.state {
        case .poweredOn: c.scanForPeripherals(withServices: nil)
        case .unauthorized: log("bluetooth: not allowed in System Settings"); fallthrough
        case .poweredOff, .unsupported, .resetting: if peripheral != nil { close() }
        default: break
        }
    }

    func centralManager(_ c: CBCentralManager, didDiscover p: CBPeripheral, advertisementData ad: [String: Any], rssi r: NSNumber) {
        let names = [ad[CBAdvertisementDataLocalNameKey] as? String, p.name].compactMap { $0 }
        guard peripheral == nil, names.contains(where: { petName($0) == wantedName }) else { return }
        c.stopScan()
        peripheral = p
        p.delegate = self
        c.connect(p)
        // With Claude Buddy closed, this is the stock firmware, which never
        // answers.  Free the Flipper's only connection for other devices.
        DispatchQueue.main.asyncAfter(deadline: .now() + patience) { [weak self] in
            if let self, !self.isUp, !self.closed { self.result = .noAnswer; self.close() }
        }
    }

    func centralManager(_ c: CBCentralManager, didConnect p: CBPeripheral) { p.discoverServices(nil) }
    func centralManager(_ c: CBCentralManager, didFailToConnect p: CBPeripheral, error: Error?) { close() }
    func centralManager(_ c: CBCentralManager, didDisconnectPeripheral p: CBPeripheral, error: Error?) { close() }

    func peripheral(_ p: CBPeripheral, didDiscoverServices error: Error?) {
        p.services?.forEach { p.discoverCharacteristics([Self.tx, Self.rx], for: $0) }
    }

    func peripheral(_ p: CBPeripheral, didDiscoverCharacteristicsFor s: CBService, error: Error?) {
        for ch in s.characteristics ?? [] {
            if ch.uuid == Self.rx { rxChar = ch }
            if ch.uuid == Self.tx { p.setNotifyValue(true, for: ch) }
        }
    }

    func peripheral(_ p: CBPeripheral, didUpdateNotificationStateFor ch: CBCharacteristic, error: Error?) {
        guard error == nil else { log("bluetooth: pairing failed"); result = .noAnswer; return close() }
        ping()
        hello = Timer.scheduledTimer(withTimeInterval: 2, repeats: true) { [weak self] _ in self?.ping() }
    }

    private func ping() { if !isUp { send(Message.encode("ping")) } }

    func peripheral(_ p: CBPeripheral, didUpdateValueFor ch: CBCharacteristic, error: Error?) {
        guard ch.uuid == Self.tx, let v = ch.value else { return }
        for line in buffer.add(v) {
            if isUp {
                events.line(self, line)
            } else if let m = Message(line), m.type == "hello" || m.type == "pong" {
                isUp = true
                result = .answered
                hello?.invalidate()
                p.readRSSI()
                events.up(self, line)
            }
            if closed { return }
        }
    }

    func peripheral(_ p: CBPeripheral, didReadRSSI r: NSNumber, error: Error?) { if error == nil { rssi = r.intValue } }
    func peripheralIsReady(toSendWriteWithoutResponse p: CBPeripheral) { drain() }

    func send(_ line: Data) {
        guard let p = peripheral, rxChar != nil, !closed else { return }
        let size = max(1, min(128, p.maximumWriteValueLength(for: .withoutResponse)))
        let d = line + Data([10])
        var i = d.startIndex
        while i < d.endIndex {
            let j = min(i + size, d.endIndex)
            outbox.append(Data(d[i..<j]))
            i = j
        }
        if outbox.count > 500 { return close() }
        drain()
        if isUp { p.readRSSI() }
    }

    private func drain() {
        guard let p = peripheral, let ch = rxChar else { return }
        while !outbox.isEmpty, p.canSendWriteWithoutResponse {
            p.writeValue(outbox.removeFirst(), for: ch, type: .withoutResponse)
        }
    }

    func close() {
        guard !closed else { return }
        closed = true
        hello?.invalidate()
        if let central, central.state == .poweredOn {
            central.stopScan()
            if let p = peripheral { central.cancelPeripheralConnection(p) }
        }
        // Keep ourselves alive until CoreBluetooth has sent the disconnect.
        DispatchQueue.main.asyncAfter(deadline: .now() + 1) { _ = self }
        events.down(self)
    }
}
