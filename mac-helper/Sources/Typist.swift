import AppKit
import ApplicationServices

/// Turns button presses from the Flipper into keys, for the Claude app only.
///
/// `handle` is called for lines that came from the Flipper and nothing else.
/// Local clients cannot reach it, so Claude (or anything it runs) cannot use
/// this app to type, not even into Claude itself.
final class Typist {
    /// Claude's own signature, so an app that merely calls itself Claude does not count.
    private static let allowedApp = """
        identifier "com.anthropic.claudefordesktop" and anchor apple generic \
        and certificate leaf[subject.OU] = "Q6L2SF6YDW"
        """
    private static let keys: [String: (CGKeyCode, CGEventFlags)] = [
        "esc": (53, []), "down": (125, []), "backspace": (51, []),
        "pgup": (116, []), "pgdown": (121, []), "shift_tab": (48, .maskShift),
        "ctrl_o": (31, .maskControl), "ctrl_e": (14, .maskControl), "interrupt": (8, .maskControl),
    ]
    private static let space: CGKeyCode = 49

    /// Menu label on the Flipper (26 characters at most) → full command.
    private var fullCommands: [String: String] = [:]
    private var spaceTimer: Timer?
    private var spaceEnds = Date()
    private var asked = false
    private var verified: (pid: pid_t, ok: Bool)?

    // MARK: Input

    func handle(_ m: Message) {
        // Set on the Flipper: submit with Command+Enter instead of Enter.
        let submit: CGEventFlags = m.data["cmd"] as? Bool == true ? .maskCommand : []
        switch m.type {
        case "enter":
            if let pid = target(submit.isEmpty ? "enter" : "cmd+enter") { key(36, submit, pid) }
        case "yes":
            if let pid = target(m.type) { text("yes", pid); usleep(50_000); again(pid) { key(36, submit, $0) } }
        case "cmd":
            // The menu comes from the bridge, so a label could hide a line break
            // that sends the text instead of leaving it for review.
            guard let label = m.data["text"] as? String, !label.isEmpty, Self.isPlain(label), let pid = target(m.type) else { return }
            text((fullCommands[label] ?? label) + " ", pid)
        case "voice":
            if let pid = target(m.type) { toggleDictation(pid) }
        case "space_down": startSpace()
        case "space_up": stopSpace()
        case "perm_resp":
            if m.data["esc"] as? Bool == true, let pid = target(m.type) { key(53, [], pid) }
        default:
            if let (code, flags) = Self.keys[m.type], let pid = target(m.type) { key(code, flags, pid) }
        }
    }

    /// The bridge may only complete a label that was cut off on the Flipper's
    /// screen.  It cannot make a label type something else.
    func setCommands(_ map: [String: Any]) {
        fullCommands = [:]
        for case let (label, full as String) in map
        where label.count == 26 && full.hasPrefix(label) && full.count <= 200
            && Self.isPlain(full) {
            fullCommands[label] = full
        }
    }

    private static func isPlain(_ s: String) -> Bool {
        !s.unicodeScalars.contains { CharacterSet.controlCharacters.contains($0) || CharacterSet.newlines.contains($0) }
    }

    func reset() { stopSpace(); fullCommands = [:] }

    // MARK: Target

    private func target(_ what: String) -> pid_t? {
        #if TESTING
        let env = ProcessInfo.processInfo.environment
        guard env["FBH_FRONT"] == "claude" else { log("button \(what): ignored, Claude is not in front"); return nil }
        return -1
        #else
        guard let app = NSWorkspace.shared.frontmostApplication, isClaude(app.processIdentifier) else {
            log("button \(what): ignored, Claude is not in front")
            return nil
        }
        guard AXIsProcessTrusted() else {
            log("button \(what): ignored, no Accessibility permission")
            if !asked { asked = true; askForPermission() }
            return nil
        }
        log("button \(what): sent to Claude")
        return app.processIdentifier
        #endif
    }

    /// For multi-step input: carry on only if Claude is still in front.
    private func again(_ pid: pid_t, _ body: (pid_t) -> Void) {
        #if !TESTING
        guard NSWorkspace.shared.frontmostApplication?.processIdentifier == pid else { return }
        #endif
        body(pid)
    }

    func askForPermission() {
        _ = AXIsProcessTrustedWithOptions([kAXTrustedCheckOptionPrompt.takeUnretainedValue() as String: true] as CFDictionary)
    }

    private func isClaude(_ pid: pid_t) -> Bool {
        if let v = verified, v.pid == pid { return v.ok }
        var code: SecCode?
        var req: SecRequirement?
        let ok = SecCodeCopyGuestWithAttributes(nil, [kSecGuestAttributePid: pid] as CFDictionary, [], &code) == errSecSuccess
            && SecRequirementCreateWithString(Self.allowedApp as CFString, [], &req) == errSecSuccess
            && SecCodeCheckValidity(code!, [], req) == errSecSuccess
        verified = (pid, ok)
        return ok
    }

    // MARK: Keys.  Events go to Claude's process, never to "whatever is in front".

    private func key(_ code: CGKeyCode, _ flags: CGEventFlags, _ pid: pid_t) {
        #if TESTING
        log("TYPED key \(code) flags \(flags.rawValue)")
        #else
        for down in [true, false] {
            let e = CGEvent(keyboardEventSource: nil, virtualKey: code, keyDown: down)
            e?.flags = flags
            e?.postToPid(pid)
        }
        #endif
    }

    private func text(_ s: String, _ pid: pid_t) {
        #if TESTING
        log("TYPED text [\(s)]")
        #else
        for ch in s {
            let u = Array(String(ch).utf16)
            for down in [true, false] {
                let e = CGEvent(keyboardEventSource: nil, virtualKey: 0, keyDown: down)
                e?.flags = []
                e?.keyboardSetUnicodeString(stringLength: u.count, unicodeString: u)
                e?.postToPid(pid)
            }
            usleep(3000)
        }
        #endif
    }

    private func startSpace() {
        guard spaceTimer == nil, target("space") != nil else { return }
        spaceEnds = Date().addingTimeInterval(120)
        spaceTimer = Timer.scheduledTimer(withTimeInterval: 0.05, repeats: true) { [weak self] _ in
            guard let self else { return }
            #if TESTING
            self.key(Self.space, [], -1)
            #else
            guard Date() < self.spaceEnds, let app = NSWorkspace.shared.frontmostApplication,
                  self.isClaude(app.processIdentifier) else { return self.stopSpace() }
            self.key(Self.space, [], app.processIdentifier)
            #endif
        }
    }

    private func stopSpace() { spaceTimer?.invalidate(); spaceTimer = nil }

    /// Presses Claude's own Edit > Start/Stop Dictation menu item.
    private func toggleDictation(_ pid: pid_t) {
        #if TESTING
        log("TYPED dictation")
        #else
        func get(_ e: AXUIElement, _ a: String) -> AnyObject? {
            var v: AnyObject?
            return AXUIElementCopyAttributeValue(e, a as CFString, &v) == .success ? v : nil
        }
        func children(_ e: AXUIElement) -> [AXUIElement] { get(e, kAXChildrenAttribute) as? [AXUIElement] ?? [] }
        let app = AXUIElementCreateApplication(pid)
        guard let bar = get(app, kAXMenuBarAttribute) else { return log("dictation: no menu bar") }
        for menu in children(bar as! AXUIElement).flatMap(children) {
            for item in children(menu) {
                let id = get(item, kAXIdentifierAttribute) as? String ?? ""
                let title = get(item, kAXTitleAttribute) as? String ?? ""
                if id.hasPrefix("startDictation") || id.hasPrefix("stopDictation")
                    || (title.contains("Dictation") && !title.contains("Cancel")) {
                    AXUIElementPerformAction(item, kAXPressAction as CFString)
                    return
                }
            }
        }
        log("dictation: menu item not found")
        #endif
    }
}
