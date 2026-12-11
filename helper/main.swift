// CapCutHelper: the one helper app the CapCut MCP server launches to drive CapCut's UI (merged from
// CapCutUIHelper + CapCutClickHelper, 22/11/2026). Its own app (stable path + bundle id) so macOS permissions
// are granted to it once:
//   Accessibility     -> scroll / click / key / type events, reading CapCut's accessibility tree
//   Screen Recording  -> capturing the CapCut window
//
// usage, one shot: `open -W -n -g -a CapCutHelper.app --args <out.json> <command> ...` (result JSON in <out.json>)
//        resident (25/11/2026): `open -n -g -a CapCutHelper.app --args serve <socket> <idle_s>`: listens on a
//        Unix socket, one request per connection = one JSON line [command, args...] -> one JSON line back;
//        exits after idle_s without requests. Saves the ~0.1-0.4 s app launch per command.
//   status | request                          permissions (request shows the macOS prompts)
//   windows                                   CapCut's windows
//   scroll <fx> <fy> <dx> <dy> <style> <activate>
//   capture <out.png>                         main CapCut window, no shadow
//   click <fx> <fy> <button> <count> <activate>   fx, fy: fraction of CapCut's main window (0..1)
//   click_abs <x> <y> <button> <count> <activate> screen points
//   key <combo> <activate>                    e.g. cmd+q, return, escape, space, left
//   type <text> <activate>                    unicode text into the focused field
//   ax <max_depth> [filter]                   accessibility elements of CapCut's windows
//   press <x> <y>                             AXPress the element at a screen point
// The result is written as JSON to <out.json>.

import AppKit
import ApplicationServices
import CoreGraphics
import Foundation

let capcutBundle = "com.lemon.lvoverseas"
let args = CommandLine.arguments
guard args.count >= 3 else {
    FileHandle.standardError.write("usage: CapCutHelper <out.json> <command> ... | serve <socket> <idle_s>\n".data(using: .utf8)!)
    exit(2)
}

struct Done: Error { let obj: [String: Any] }
func fail(_ m: String) throws -> Never { throw Done(obj: ["ok": false, "error": m]) }

/// Let AppKit process pending notifications (frontmost app, launched / quit apps). A resident process that never
/// spins its run loop would keep seeing the state from when it started.
func pump(_ seconds: Double = 0) {
    RunLoop.current.run(mode: .default, before: Date(timeIntervalSinceNow: seconds))
}
func capcutApp() -> NSRunningApplication? { NSRunningApplication.runningApplications(withBundleIdentifier: capcutBundle).first }

let src = CGEventSource(stateID: .hidSystemState)
func post(_ e: CGEvent?) { e?.post(tap: .cghidEventTap) }

struct Win { let id: Int; let bounds: CGRect; let title: String; let onScreen: Bool }

func capcutWindows() -> [Win] {
    guard let app = capcutApp() else { return [] }
    let pid = app.processIdentifier
    let list = CGWindowListCopyWindowInfo([.optionAll, .excludeDesktopElements], kCGNullWindowID) as? [[String: Any]] ?? []
    var out: [Win] = []
    for w in list {
        guard (w[kCGWindowOwnerPID as String] as? Int32) == pid,
              (w[kCGWindowLayer as String] as? Int) == 0,
              let b = w[kCGWindowBounds as String] as? [String: CGFloat],
              let id = w[kCGWindowNumber as String] as? Int else { continue }
        let r = CGRect(x: b["X"] ?? 0, y: b["Y"] ?? 0, width: b["Width"] ?? 0, height: b["Height"] ?? 0)
        if r.width < 200 || r.height < 200 { continue }
        out.append(Win(id: id, bounds: r, title: w[kCGWindowName as String] as? String ?? "",
                       onScreen: (w[kCGWindowIsOnscreen as String] as? Bool) ?? false))
    }
    return out.sorted { ($0.onScreen ? 1 : 0, $0.bounds.width * $0.bounds.height) > ($1.onScreen ? 1 : 0, $1.bounds.width * $1.bounds.height) }
}

func winDict(_ w: Win) -> [String: Any] {
    ["id": w.id, "title": w.title, "on_screen": w.onScreen,
     "x": w.bounds.minX, "y": w.bounds.minY, "width": w.bounds.width, "height": w.bounds.height]
}

func perms() -> [String: Any] {
    ["accessibility": AXIsProcessTrusted(), "screen_recording": CGPreflightScreenCaptureAccess()]
}

func mainWindowBounds() -> CGRect? {
    guard let app = capcutApp() else { return nil }
    let list = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID) as? [[String: Any]] ?? []
    var best: CGRect? = nil
    for w in list where (w[kCGWindowOwnerPID as String] as? Int32) == app.processIdentifier && (w[kCGWindowLayer as String] as? Int) == 0 {
        guard let b = w[kCGWindowBounds as String] as? [String: CGFloat] else { continue }
        let r = CGRect(x: b["X"] ?? 0, y: b["Y"] ?? 0, width: b["Width"] ?? 0, height: b["Height"] ?? 0)
        if r.width < 300 || r.height < 300 { continue }
        if best == nil || r.width * r.height > best!.width * best!.height { best = r }
    }
    return best
}

func activate() throws {
    guard let app = capcutApp() else { try fail("CapCut is not running.") }
    if NSWorkspace.shared.frontmostApplication?.bundleIdentifier == capcutBundle { return }  // already in front
    app.activate(options: [.activateAllWindows])
    for _ in 0..<30 where NSWorkspace.shared.frontmostApplication?.bundleIdentifier != capcutBundle { pump(0.05) }
    usleep(120_000)
}

func needAX() throws { if !AXIsProcessTrusted() { try fail("CapCutHelper has no Accessibility permission (System Settings > Privacy & Security > Accessibility).") } }


func clickAt(_ pt: CGPoint, right: Bool, count: Int) {
    let down: CGEventType = right ? .rightMouseDown : .leftMouseDown
    let up: CGEventType = right ? .rightMouseUp : .leftMouseUp
    let btn: CGMouseButton = right ? .right : .left
    post(CGEvent(mouseEventSource: src, mouseType: .mouseMoved, mouseCursorPosition: pt, mouseButton: btn))
    usleep(60_000)
    for i in 1...max(1, count) {
        let d = CGEvent(mouseEventSource: src, mouseType: down, mouseCursorPosition: pt, mouseButton: btn)
        d?.setIntegerValueField(.mouseEventClickState, value: Int64(i)); post(d)
        usleep(30_000)
        let u = CGEvent(mouseEventSource: src, mouseType: up, mouseCursorPosition: pt, mouseButton: btn)
        u?.setIntegerValueField(.mouseEventClickState, value: Int64(i)); post(u)
        usleep(60_000)
    }
}

let keyCodes: [String: CGKeyCode] = [
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8, "v": 9, "b": 11, "q": 12, "w": 13, "e": 14,
    "r": 15, "y": 16, "t": 17, "1": 18, "2": 19, "3": 20, "4": 21, "6": 22, "5": 23, "=": 24, "9": 25, "7": 26, "-": 27,
    "8": 28, "0": 29, "]": 30, "o": 31, "u": 32, "[": 33, "i": 34, "p": 35, "return": 36, "enter": 36, "l": 37, "j": 38,
    "'": 39, "k": 40, ";": 41, "\\": 42, ",": 43, "/": 44, "n": 45, "m": 46, ".": 47, "tab": 48, "space": 49, "`": 50,
    "delete": 51, "backspace": 51, "escape": 53, "esc": 53, "home": 115, "pageup": 116, "forwarddelete": 117, "end": 119,
    "pagedown": 121, "left": 123, "right": 124, "down": 125, "up": 126]

func pressKey(_ combo: String) throws {
    var flags: CGEventFlags = []
    var key: CGKeyCode? = nil
    for part in combo.lowercased().split(separator: "+").map(String.init) {
        switch part {
        case "cmd", "command": flags.insert(.maskCommand)
        case "shift": flags.insert(.maskShift)
        case "alt", "option", "opt": flags.insert(.maskAlternate)
        case "ctrl", "control": flags.insert(.maskControl)
        default: key = keyCodes[part]
        }
    }
    guard let k = key else { try fail("Unknown key in '\(combo)'.") }
    let d = CGEvent(keyboardEventSource: src, virtualKey: k, keyDown: true); d?.flags = flags; post(d)
    usleep(30_000)
    let u = CGEvent(keyboardEventSource: src, virtualKey: k, keyDown: false); u?.flags = flags; post(u)
    usleep(60_000)
}

func typeText(_ s: String) throws {
    for ch in s {
        if ch == "\n" { try pressKey("return"); continue }
        let units = Array(String(ch).utf16)
        let d = CGEvent(keyboardEventSource: src, virtualKey: 0, keyDown: true)
        d?.keyboardSetUnicodeString(stringLength: units.count, unicodeString: units); post(d)
        let u = CGEvent(keyboardEventSource: src, virtualKey: 0, keyDown: false)
        u?.keyboardSetUnicodeString(stringLength: units.count, unicodeString: units); post(u)
        usleep(15_000)
    }
}

func attr(_ e: AXUIElement, _ name: String) -> AnyObject? {
    var v: AnyObject?
    return AXUIElementCopyAttributeValue(e, name as CFString, &v) == .success ? v : nil
}
func frameOf(_ e: AXUIElement) -> CGRect? {
    guard let p = attr(e, kAXPositionAttribute), let s = attr(e, kAXSizeAttribute) else { return nil }
    var pt = CGPoint.zero, sz = CGSize.zero
    AXValueGetValue(p as! AXValue, .cgPoint, &pt); AXValueGetValue(s as! AXValue, .cgSize, &sz)
    return CGRect(origin: pt, size: sz)
}

func handle(_ command: String, _ rest: [String]) throws -> [String: Any] {
    switch command {
    case "status":
        var r: [String: Any] = ["ok": true, "permissions": perms(), "accessibility": AXIsProcessTrusted(),
                                "capcut_running": capcutApp() != nil]
        if let w = capcutWindows().first { r["main_window"] = winDict(w) }
        return (r)

    case "request":
        let opts = [kAXTrustedCheckOptionPrompt.takeUnretainedValue() as String: true] as CFDictionary
        _ = AXIsProcessTrustedWithOptions(opts)
        _ = CGRequestScreenCaptureAccess()
        return (["ok": true, "permissions": perms(), "accessibility": AXIsProcessTrusted(),
                "note": "Turn CapCutHelper on in System Settings > Privacy & Security > Accessibility and > Screen & System Audio Recording."])

    case "windows":
        return (["ok": true, "windows": capcutWindows().map(winDict)])

    case "scroll":
        guard rest.count >= 6, let fx = Double(rest[0]), let fy = Double(rest[1]),
              let dx = Double(rest[2]), let dy = Double(rest[3]) else { try fail("scroll needs fx fy dx dy style activate") }
        let style = rest[4]
        let activate = rest[5] == "1"
        guard AXIsProcessTrusted() else {
            try fail("CapCutHelper has no Accessibility permission (System Settings > Privacy & Security > Accessibility).")
        }
        guard let app = capcutApp() else { try fail("CapCut is not running.") }
        guard let w = capcutWindows().first else { try fail("No CapCut window found.") }
        if activate {
            app.activate(options: [.activateAllWindows])
            // wait until CapCut really is frontmost
            for _ in 0..<20 where NSWorkspace.shared.frontmostApplication?.bundleIdentifier != capcutBundle {
                pump(0.05)
            }
        }
        let pt = CGPoint(x: w.bounds.minX + w.bounds.width * fx, y: w.bounds.minY + w.bounds.height * fy)
        let saved = CGEvent(source: nil)?.location ?? pt
        post(CGEvent(mouseEventSource: src, mouseType: .mouseMoved, mouseCursorPosition: pt, mouseButton: .left))
        usleep(60_000)
        let steps = 12
        var sent = 0
        if style == "trackpad" || style == "both" {
            // trackpad-style: continuous pixel deltas with began/changed/ended phases
            for i in 0...steps + 1 {
                let isBegin = i == 0, isEnd = i == steps + 1
                let sy = (isBegin || isEnd) ? 0 : Int32((-dy / Double(steps)).rounded())
                let sx = (isBegin || isEnd) ? 0 : Int32((-dx / Double(steps)).rounded())
                guard let e = CGEvent(scrollWheelEvent2Source: src, units: .pixel, wheelCount: 2,
                                      wheel1: sy, wheel2: sx, wheel3: 0) else { continue }
                e.location = pt
                e.setIntegerValueField(.scrollWheelEventIsContinuous, value: 1)
                e.setIntegerValueField(.scrollWheelEventScrollPhase, value: isBegin ? 1 : (isEnd ? 4 : 2))
                e.setIntegerValueField(.scrollWheelEventMomentumPhase, value: 0)
                e.setIntegerValueField(.scrollWheelEventPointDeltaAxis1, value: Int64(sy))
                e.setIntegerValueField(.scrollWheelEventPointDeltaAxis2, value: Int64(sx))
                e.setDoubleValueField(.scrollWheelEventFixedPtDeltaAxis1, value: Double(sy))
                e.setDoubleValueField(.scrollWheelEventFixedPtDeltaAxis2, value: Double(sx))
                post(e)
                sent += 1
                usleep(16_000)
            }
        }
        if style == "wheel" || style == "both" {
            // classic mouse wheel: line units, ~1 line per 10 points
            let lines = max(1, Int((max(abs(dx), abs(dy)) / 10).rounded()))
            for _ in 0..<lines {
                let ly: Int32 = dy == 0 ? 0 : (dy > 0 ? -1 : 1)
                let lx: Int32 = dx == 0 ? 0 : (dx > 0 ? -1 : 1)
                guard let e = CGEvent(scrollWheelEvent2Source: src, units: .line, wheelCount: 2,
                                      wheel1: ly, wheel2: lx, wheel3: 0) else { continue }
                e.location = pt
                post(e)
                sent += 1
                usleep(12_000)
            }
        }
        usleep(80_000)
        post(CGEvent(mouseEventSource: src, mouseType: .mouseMoved, mouseCursorPosition: saved, mouseButton: .left))
        return (["ok": true, "events": sent, "point": ["x": pt.x, "y": pt.y], "window": winDict(w),
                "frontmost": NSWorkspace.shared.frontmostApplication?.bundleIdentifier ?? ""])

    case "capture":
        guard rest.count >= 1 else { try fail("capture needs <out.png>") }
        guard CGPreflightScreenCaptureAccess() else {
            try fail("CapCutHelper has no Screen Recording permission (System Settings > Privacy & Security > Screen & System Audio Recording).")
        }
        guard let w = capcutWindows().first else { try fail("No CapCut window found.") }
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/usr/sbin/screencapture")
        p.arguments = ["-x", "-o", "-l", String(w.id), rest[0]]
        do { try p.run(); p.waitUntilExit() } catch { try fail("screencapture failed: \(error)") }
        guard p.terminationStatus == 0, FileManager.default.fileExists(atPath: rest[0]) else {
            try fail("screencapture could not capture window \(w.id).")
        }
        return (["ok": true, "path": rest[0], "window": winDict(w)])


    case "click", "click_abs":
        guard rest.count >= 5, let a = Double(rest[0]), let b = Double(rest[1]), let n = Int(rest[3]) else { try fail("click needs x y button count activate") }
        try needAX()
        if rest[4] == "1" { try activate() }
        var pt = CGPoint(x: a, y: b)
        if command == "click" {
            guard let w = mainWindowBounds() else { try fail("No CapCut window on screen.") }
            pt = CGPoint(x: w.minX + w.width * a, y: w.minY + w.height * b)
        }
        let saved = CGEvent(source: nil)?.location
        clickAt(pt, right: rest[2] == "right", count: n)
        if let s = saved { post(CGEvent(mouseEventSource: src, mouseType: .mouseMoved, mouseCursorPosition: s, mouseButton: .left)) }
        return (["ok": true, "point": ["x": pt.x, "y": pt.y]])
    case "key":
        guard rest.count >= 2 else { try fail("key needs combo activate") }
        try needAX(); if rest[1] == "1" { try activate() }
        try pressKey(rest[0]); return (["ok": true, "key": rest[0]])
    case "type":
        guard rest.count >= 2 else { try fail("type needs text activate") }
        try needAX(); if rest[1] == "1" { try activate() }
        try typeText(rest[0]); return (["ok": true, "typed": rest[0].count])
    case "ax":
        try needAX()
        guard let app = capcutApp() else { try fail("CapCut is not running.") }
        let maxDepth = Int(rest.first ?? "25") ?? 25
        let filter = rest.count > 1 ? rest[1].lowercased() : ""
        let root = AXUIElementCreateApplication(app.processIdentifier)
        var out: [[String: Any]] = []
        func walk(_ e: AXUIElement, _ depth: Int) {
            if out.count > 4000 || depth > maxDepth { return }
            let role = attr(e, kAXRoleAttribute) as? String ?? ""
            let title = attr(e, kAXTitleAttribute) as? String ?? ""
            let desc = attr(e, kAXDescriptionAttribute) as? String ?? ""
            let ident = attr(e, "AXIdentifier") as? String ?? ""
            let value = (attr(e, kAXValueAttribute) as? String) ?? ""
            let text = "\(role) \(title) \(desc) \(ident) \(value)".lowercased()
            if let f = frameOf(e), filter.isEmpty || text.contains(filter) {
                out.append(["role": role, "title": title, "desc": desc, "id": ident, "value": String(value.prefix(200)),
                            "x": f.minX, "y": f.minY, "w": f.width, "h": f.height, "depth": depth])
            }
            if let kids = attr(e, kAXChildrenAttribute) as? [AXUIElement] { for k in kids { walk(k, depth + 1) } }
        }
        if let wins = attr(root, kAXWindowsAttribute) as? [AXUIElement] { for w in wins { walk(w, 0) } }
        return (["ok": true, "elements": out])
    case "press":
        guard rest.count >= 2, let x = Float(rest[0]), let y = Float(rest[1]) else { try fail("press needs x y") }
        try needAX()
        guard let app = capcutApp() else { try fail("CapCut is not running.") }
        var el: AXUIElement?
        let root = AXUIElementCreateApplication(app.processIdentifier)
        guard AXUIElementCopyElementAtPosition(root, x, y, &el) == .success, let e = el else { try fail("No element there.") }
        let r = AXUIElementPerformAction(e, kAXPressAction as CFString)
        return (["ok": r == .success, "error": r == .success ? "" : "AXPress not supported (\(r.rawValue))."])
    default:
        try fail("unknown command \(command)")
    }
}

func run(_ command: String, _ rest: [String]) -> [String: Any] {
    pump()
    do { return try handle(command, rest) }
    catch let d as Done { return d.obj }
    catch { return ["ok": false, "error": "\(error)"] }
}

func encode(_ obj: [String: Any]) -> Data {
    (try? JSONSerialization.data(withJSONObject: obj, options: [])) ?? Data("{\"ok\":false,\"error\":\"bad result\"}".utf8)
}

func serve(_ path: String, idle: Double) -> Never {
    let fd = socket(AF_UNIX, SOCK_STREAM, 0)
    guard fd >= 0 else { exit(1) }
    var addr = sockaddr_un()
    addr.sun_family = sa_family_t(AF_UNIX)
    let bytes = Array(path.utf8)
    guard bytes.count < MemoryLayout.size(ofValue: addr.sun_path) else { exit(1) }
    withUnsafeMutableBytes(of: &addr.sun_path) { buf in
        for (i, b) in bytes.enumerated() { buf[i] = b }
        buf[bytes.count] = 0
    }
    unlink(path)
    let len = socklen_t(MemoryLayout<sockaddr_un>.size)
    let ok = withUnsafePointer(to: &addr) { $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { bind(fd, $0, len) } }
    guard ok == 0, listen(fd, 8) == 0 else { exit(1) }
    chmod(path, 0o600)
    var last = Date()
    while Date().timeIntervalSince(last) < idle {
        var pfd = pollfd(fd: fd, events: Int16(POLLIN), revents: 0)
        if poll(&pfd, 1, 500) <= 0 { pump(); continue }
        let c = accept(fd, nil, nil)
        if c < 0 { continue }
        var tv = timeval(tv_sec: 30, tv_usec: 0)
        setsockopt(c, SOL_SOCKET, SO_RCVTIMEO, &tv, socklen_t(MemoryLayout<timeval>.size))
        var data = Data()
        var buf = [UInt8](repeating: 0, count: 65536)
        while !data.contains(10) {
            let n = read(c, &buf, buf.count)
            if n <= 0 { break }
            data.append(contentsOf: buf[0..<n])
        }
        var reply: [String: Any]
        if let line = data.split(separator: 10).first,
           let arr = try? JSONSerialization.jsonObject(with: Data(line)) as? [String], let cmd = arr.first {
            reply = cmd == "ping" ? ["ok": true, "pid": Int(getpid())] : run(cmd, Array(arr.dropFirst()))
        } else {
            reply = ["ok": false, "error": "bad request"]
        }
        var out = encode(reply)
        out.append(10)
        out.withUnsafeBytes { _ = write(c, $0.baseAddress, out.count) }
        close(c)
        last = Date()
    }
    close(fd)
    unlink(path)
    exit(0)
}

if args[1] == "serve" {
    serve(args[2], idle: Double(args.count > 3 ? args[3] : "600") ?? 600)
}
let outPath = args[1]
try? encode(run(args[2], Array(args.dropFirst(3)))).write(to: URL(fileURLWithPath: outPath))
exit(0)
