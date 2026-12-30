import Foundation

/// Per-user private directory, the same one the hooks and the Python bridge use.
/// Nothing here is configurable from outside in a release build: anything that
/// could be, could also be used to point the app at a fake Flipper.
let runtimeDir: String = {
    #if TESTING
    if let d = ProcessInfo.processInfo.environment["FBH_DIR"] { return d }
    #endif
    var buf = [CChar](repeating: 0, count: 1024)
    guard confstr(_CS_DARWIN_USER_TEMP_DIR, &buf, buf.count) > 0 else { fatalError("no temp dir") }
    let s = String(cString: buf)
    return s.hasSuffix("/") ? String(s.dropLast()) : s
}()

private let logURL = URL(fileURLWithPath: runtimeDir + "/claude-flipper-helper.log")
private let stamp: DateFormatter = {
    let f = DateFormatter(); f.dateFormat = "yyyy-MM-dd HH:mm:ss.SSS"; return f
}()

func log(_ s: String) {
    let line = Data("\(stamp.string(from: Date())) \(s)\n".utf8)
    if let size = try? FileManager.default.attributesOfItem(atPath: logURL.path)[.size] as? Int, size > 1_000_000 {
        try? FileManager.default.removeItem(at: logURL)
    }
    if let h = try? FileHandle(forWritingTo: logURL) {
        h.seekToEndOfFile(); h.write(line); try? h.close()
    } else {
        FileManager.default.createFile(atPath: logURL.path, contents: line, attributes: [.posixPermissions: 0o600])
    }
}

struct Message {
    let type: String
    let data: [String: Any]

    init?(_ line: Data) {
        guard let o = try? JSONSerialization.jsonObject(with: line) as? [String: Any],
              let t = o["t"] as? String else { return nil }
        type = t
        data = o["d"] as? [String: Any] ?? [:]
    }

    static func encode(_ type: String, _ data: [String: Any] = [:]) -> Data {
        let o: [String: Any] = ["v": 1, "t": type, "d": data]
        return (try? JSONSerialization.data(withJSONObject: o, options: [.sortedKeys, .withoutEscapingSlashes])) ?? Data()
    }
}

/// When to try Bluetooth again.
struct BleBackoff {
    enum Result { case answered, dropped, noAnswer }
    private var last = Result.answered
    private var unanswered = 0

    /// `paired`: Claude Buddy has answered this Mac before.
    mutating func pause(after r: Result, paired: Bool) -> TimeInterval {
        defer { last = r }
        switch r {
        case .answered:
            unanswered = 0
            return 3
        case .dropped:
            // Claude Buddy restarts the Flipper's Bluetooth when it opens, so
            // look again soon, but do not keep hammering a link that drops.
            return last == .dropped ? 30 : 3
        case .noAnswer:
            unanswered += 1
            // Without pairing every attempt brings up a PIN request.
            return paired ? 30 : min(30 * pow(2, Double(unanswered - 1)), 120)
        }
    }
}

/// Splits a byte stream into lines, without the newline.
struct LineBuffer {
    private(set) var rest = Data()
    let limit: Int

    init(limit: Int) { self.limit = limit }

    mutating func add(_ d: Data) -> [Data] {
        rest.append(d)
        var out: [Data] = []
        while let i = rest.firstIndex(of: 10) {
            out.append(Data(rest[rest.startIndex..<i]))
            rest = Data(rest[(i + 1)...])
        }
        if rest.count > limit { rest.removeAll() }
        return out
    }
}

/// "Pixelo", "Flipper Pixelo" and "flip_Pixelo" are all the same Flipper.
func petName(_ name: String) -> String {
    var n = name.trimmingCharacters(in: .whitespaces).lowercased()
    for p in ["flipper", "flip_"] where n.hasPrefix(p) {
        n = String(n.dropFirst(p.count)).trimmingCharacters(in: .whitespaces)
        break
    }
    return n
}
