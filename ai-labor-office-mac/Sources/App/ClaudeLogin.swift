import AppKit
import Foundation

// 앱의 로그인 버튼. 앱이 OAuth를 직접 하지 않고 Claude Code CLI의 `claude auth login`을 띄운다.
// CLI가 브라우저를 열고, localhost 콜백으로 로그인을 받아 자기 키체인 항목에 저장한다.
// 브라우저가 콜백에 닿지 못하면 CLI가 stdin으로 코드를 기다리므로, 붙여넣은 코드를 그대로 넘긴다.

@MainActor
final class ClaudeLogin: ObservableObject {
    static let shared = ClaudeLogin()

    enum Phase: Equatable {
        case idle
        /// CLI is waiting for the browser. `manualURL` is the page that shows a
        /// code to paste when the browser can't reach the CLI's localhost callback.
        case waiting(manualURL: URL?)
        case failed(String)
        case succeeded
    }

    @Published private(set) var phase: Phase = .idle

    /// Runs after a successful login (refreshes the store).
    var onSuccess: (() -> Void)?

    private var process: Process?
    private var input: Pipe?
    private var output = ""
    /// Set by cancel/timeout: the CLI may exit with a normal non-zero status on SIGTERM.
    private var stopped = false

    /// A login left waiting this long is abandoned.
    private static let timeout: TimeInterval = 10 * 60

    var isRunning: Bool { if case .waiting = phase { return true } else { return false } }

    func start() {
        guard process == nil else { return }
        phase = .waiting(manualURL: nil)
        output = ""
        stopped = false
        Task.detached(priority: .userInitiated) {
            let path = CLILocator.path(for: "claude")
            await MainActor.run { self.launch(path) }
        }
    }

    func submit(code raw: String) {
        let code = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !code.isEmpty, let input else { return }
        input.fileHandleForWriting.write(Data((code + "\n").utf8))
    }

    func cancel() {
        stopped = true
        process?.terminate()
    }

    private func launch(_ path: String?) {
        guard let path else {
            phase = .failed("Claude Code CLI를 찾지 못했어요. https://claude.com/claude-code 에서 설치한 뒤 다시 눌러 주세요.")
            return
        }
        let p = Process()
        p.executableURL = URL(fileURLWithPath: path)
        p.arguments = ["auth", "login", "--claudeai"]
        var env = ProcessInfo.processInfo.environment
        env["HOME"] = SnapshotIO.realHome
        env["PATH"] = CLILocator.childPath(for: path)
        p.environment = env
        p.currentDirectoryURL = URL(fileURLWithPath: NSTemporaryDirectory())
        let stdin = Pipe(), stdout = Pipe()
        p.standardInput = stdin
        p.standardOutput = stdout
        p.standardError = stdout
        stdout.fileHandleForReading.readabilityHandler = { [weak self] handle in
            let chunk = handle.availableData
            guard !chunk.isEmpty else { handle.readabilityHandler = nil; return }
            let text = String(decoding: chunk, as: UTF8.self)
            Task { @MainActor in self?.consume(text) }
        }
        p.terminationHandler = { [weak self] proc in
            let status = proc.terminationStatus
            let reason = proc.terminationReason
            Task { @MainActor in self?.finished(status: status, reason: reason) }
        }
        do {
            try p.run()
        } catch {
            phase = .failed("claude auth login 을 실행하지 못했어요: \(error.localizedDescription)")
            return
        }
        process = p
        input = stdin
        let started = p
        DispatchQueue.main.asyncAfter(deadline: .now() + Self.timeout) { [weak self] in
            guard let self, self.process === started else { return }
            self.cancel()
        }
    }

    private func consume(_ text: String) {
        output += text
        if case .waiting(nil) = phase, let url = Self.manualURL(in: output) {
            phase = .waiting(manualURL: url)
        }
    }

    private func finished(status: Int32, reason: Process.TerminationReason) {
        process = nil
        try? input?.fileHandleForWriting.close()
        input = nil
        if status == 0, reason == .exit {
            phase = .succeeded
            ClaudeUsageProbe.loginChanged()
            onSuccess?()
        } else if stopped {
            phase = .idle   // cancelled or timed out
        } else {
            // The error follows the prompt on the same line: "Paste code here if prompted > Login failed: …".
            let last = Self.plain(output)
                .split(separator: "\n")
                .map { line -> String in
                    let s = line.components(separatedBy: "> ").last ?? String(line)
                    return s.trimmingCharacters(in: .whitespaces)
                }
                .last { !$0.isEmpty && !$0.contains("http") && !$0.hasPrefix("Paste code") }
            let hint = output.contains("status code 400")
                ? " 코드가 맞는지 확인하고 다시 눌러 주세요." : ""
            phase = .failed("로그인하지 못했어요" + (last.map { ": \($0)." } ?? ".") + hint)
        }
    }

    /// The CLI prints "If the browser didn't open, visit: <url>" (wrapped in an
    /// OSC 8 hyperlink). That page shows a code to paste back.
    static func manualURL(in output: String) -> URL? {
        let text = plain(output)
        guard let visit = text.range(of: "visit:"),
              let range = text.range(of: "https://", range: visit.upperBound..<text.endIndex)
        else { return nil }
        let raw = text[range.lowerBound...].prefix { !$0.isWhitespace }
        return URL(string: String(raw))
    }

    /// Drops terminal escapes: OSC sequences (`ESC ] … BEL|ESC \`) and CSI codes.
    static func plain(_ s: String) -> String {
        var out = ""
        var it = s.unicodeScalars.makeIterator()
        while let c = it.next() {
            guard c == "\u{1B}" else { out.unicodeScalars.append(c); continue }
            guard let kind = it.next() else { break }
            if kind == "]" {
                while let d = it.next() {
                    if d == "\u{07}" { break }
                    if d == "\u{1B}" { _ = it.next(); break }
                }
            } else if kind == "[" {
                while let d = it.next(), !(0x40...0x7E).contains(d.value) {}
            }
        }
        return out
    }
}
