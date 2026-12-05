import Foundation

/// Claude's enforced quota windows (rolling 5 hour / 7 day), read with the
/// Claude Code login.
///
/// Claude Code CLI and the Claude app's Code sessions share one login: the
/// Keychain item "Claude Code-credentials" (or `~/.claude/.credentials.json`).
/// The report is `GET /api/oauth/usage` with that access token.
///
/// The access token lives about eight hours. When it has lapsed the CLI itself
/// is asked to renew it: `claude -p /usage` runs a local slash command (no
/// model call, $0) and on the way loads — and if needed refreshes — its own
/// credentials. This app never spends the refresh token itself; that token
/// rotates on use and spending it here would log the CLI out.
enum ClaudeUsageProbe {
    private static let endpoint = URL(string: "https://api.anthropic.com/api/oauth/usage")!
    private static let betaHeader = "oauth-2025-04-20"
    private static let loginHint = "아래 로그인 버튼을 누르거나 터미널에서 claude auth login 을 실행하세요."

    /// Last time the CLI was asked to renew; a dead refresh token must not
    /// make every 60s refresh spawn the CLI again.
    private static var lastRenewal: Date?
    private static let renewalLock = NSLock()
    private static let renewalInterval: TimeInterval = 15 * 60

    /// The endpoint rate-limits bursts per account (other clients poll it
    /// too), and the 5h/7d meters move slowly: read live every 3 minutes.
    /// While Claude Code is writing logs the meters move, so read every 30s;
    /// a 429 still backs off 3 minutes.
    private static let cache = ProbeCache(interval: 180, backoff: 180)
    static let busyInterval: TimeInterval = 30

    static func fetch(busy: Bool) -> LimitReport {
        cache.read(interval: busy ? busyInterval : nil, fetchLive)
    }

    /// Called after `claude auth login` succeeds: read the new login now.
    static func loginChanged() {
        cache.expire()
        renewalLock.lock()
        lastRenewal = nil
        renewalLock.unlock()
    }

    private static func fetchLive() -> LimitReport {
        var creds = Credentials.read()
        if creds?.isFresh != true, renewViaCLI() {
            creds = Credentials.read()
        }
        guard let creds else {
            return LimitReport(issue: "Claude Code에 로그인돼 있지 않아요. \(loginHint)")
        }
        guard creds.isFresh else {
            return LimitReport(issue: "Claude 로그인이 만료됐어요. \(loginHint)")
        }
        var req = URLRequest(url: endpoint, cachePolicy: .reloadIgnoringLocalAndRemoteCacheData,
                             timeoutInterval: ProbeHTTP.timeout)
        req.setValue("Bearer \(creds.accessToken)", forHTTPHeaderField: "Authorization")
        req.setValue(betaHeader, forHTTPHeaderField: "anthropic-beta")
        let (status, data) = ProbeHTTP.send(req)
        switch status {
        case 200:
            let windows = parse(ProbeHTTP.json(data) ?? [:])
            return windows.isEmpty
                ? LimitReport(issue: "Claude 한도 응답을 읽지 못했어요.")
                : LimitReport(windows: windows)
        case 401, 403:
            return LimitReport(issue: "Claude가 로그인을 거부했어요. \(loginHint)")
        case 0, 429:
            return LimitReport(issue: "Claude 한도 서버가 응답하지 않았어요(요청 제한 또는 네트워크). 곧 다시 읽어요.")
        default:
            return LimitReport(issue: "Claude 한도 서버에 연결하지 못했어요.")
        }
    }

    static func parse(_ obj: [String: Any]) -> [LimitWindow] {
        [("5h", "five_hour", "5시간 한도"), ("7d", "seven_day", "7일 한도")].compactMap { id, key, label in
            guard let w = obj[key] as? [String: Any],
                  let percent = ProbeHTTP.number(w["utilization"]) else { return nil }
            return LimitWindow(id: id, label: label, usedFraction: percent / 100,
                               resetsAt: ProbeHTTP.isoDate(w["resets_at"] as? String))
        }
    }

    // MARK: - Credentials (read-only)

    struct Credentials {
        var accessToken: String
        var expiresAt: Date

        /// An emptied token (a failed refresh leaves `""` with `expiresAt` 0)
        /// counts as expired. Five minutes of slack so a token never expires mid-request.
        var isFresh: Bool { !accessToken.isEmpty && expiresAt.timeIntervalSinceNow > 300 }

        static func read() -> Credentials? {
            for raw in [keychain(), file()] {
                guard let raw,
                      let obj = try? JSONSerialization.jsonObject(with: Data(raw.utf8)) as? [String: Any],
                      let oauth = obj["claudeAiOauth"] as? [String: Any],
                      let token = oauth["accessToken"] as? String,
                      let expires = ProbeHTTP.number(oauth["expiresAt"])
                else { continue }
                return Credentials(accessToken: token,
                                   expiresAt: Date(timeIntervalSince1970: expires / 1000))
            }
            return nil
        }

        /// Read through the `security` CLI, which created the item and so sits
        /// in its ACL: no permission prompt, and nothing is written back.
        private static func keychain() -> String? {
            guard let r = CLIRunner.run("/usr/bin/security",
                                        ["find-generic-password", "-s", "Claude Code-credentials", "-w"],
                                        timeout: 5),
                  r.status == 0 else { return nil }
            return String(data: r.out, encoding: .utf8)?
                .trimmingCharacters(in: .whitespacesAndNewlines)
        }

        private static func file() -> String? {
            let path = SnapshotIO.realHome + "/.claude/.credentials.json"
            return FileManager.default.contents(atPath: path).flatMap { String(data: $0, encoding: .utf8) }
        }
    }

    /// Lets the Claude CLI renew its own login. True when it ran (the caller
    /// re-reads the credentials to see whether renewal worked).
    private static func renewViaCLI() -> Bool {
        renewalLock.lock()
        if let last = lastRenewal, Date().timeIntervalSince(last) < renewalInterval {
            renewalLock.unlock()
            return false
        }
        lastRenewal = Date()
        renewalLock.unlock()
        guard let claude = CLILocator.path(for: "claude") else { return false }
        let r = CLIRunner.run(claude, ["-p", "/usage", "--output-format", "json",
                                       "--no-session-persistence", "--strict-mcp-config"],
                              timeout: 60)
        return r != nil
    }
}
