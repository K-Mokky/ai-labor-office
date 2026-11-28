import Foundation

/// ChatGPT plan quota (rolling 5 hour / weekly), read from the Codex CLI.
///
/// `codex app-server` is the JSON-RPC interface the Codex app and IDE
/// extensions use. `account/rateLimits/read` returns the live windows with
/// Codex's own login, and Codex refreshes that login itself — this app never
/// touches `~/.codex/auth.json`.
///
/// When the CLI is missing or not logged in, the newest `rate_limits` line in
/// the Codex session logs is the fallback, stamped with its time so the UI
/// can show how old it is.
enum CodexUsageProbe {
    private static let loginHint = "터미널에서 codex login 을 실행하세요."

    /// Starting the app server costs a process launch; the meter moves slowly.
    private static let cache = ProbeCache(interval: 120, backoff: 120)

    static func fetch(logFallback: [LimitWindow]) -> LimitReport {
        let report = cache.read {
            let live = fetchLive()
            return LimitReport(windows: live.windows ?? [], issue: live.issue)
        }
        if !report.windows.isEmpty { return report }
        let fresh = logFallback.filter { ($0.resetsAt ?? .distantFuture) > Date() }
        return LimitReport(windows: fresh, issue: report.issue)
    }

    private static func fetchLive() -> (windows: [LimitWindow]?, issue: String?) {
        guard let codex = CLILocator.path(for: "codex") else {
            return (nil, "Codex CLI를 찾지 못했어요. 세션 기록에 남은 한도만 보여줘요.")
        }
        let requests: [[String: Any]] = [
            ["jsonrpc": "2.0", "id": 1, "method": "initialize",
             "params": ["clientInfo": ["name": "ai-labor-office", "version": Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String ?? "0"]]],
            ["jsonrpc": "2.0", "method": "initialized"],
            ["jsonrpc": "2.0", "id": 2, "method": "account/rateLimits/read"],
        ]
        guard let reply = CLIRunner.converse(codex, ["app-server"], requests: requests,
                                             timeout: 20,
                                             match: { ($0["id"] as? Int) == 2 })
        else { return (nil, "Codex CLI가 응답하지 않았어요.") }

        if let err = reply["error"] as? [String: Any] {
            let msg = (err["message"] as? String ?? "").lowercased()
            return (nil, msg.contains("auth")
                ? "Codex에 로그인돼 있지 않아요. \(loginHint)"
                : "Codex 한도를 읽지 못했어요.")
        }
        guard let result = reply["result"] as? [String: Any],
              let limits = result["rateLimits"] as? [String: Any]
        else { return (nil, "Codex 한도 응답을 읽지 못했어요.") }
        let windows = parse(limits)
        return (windows, windows.isEmpty ? "이 플랜에는 5시간·주간 한도가 없어요." : nil)
    }

    /// `primary` / `secondary` carry `usedPercent`, `windowDurationMins` and
    /// `resetsAt` (unix seconds). Only the 5h and weekly sizes fit the app's
    /// two slots; other plans' windows are dropped.
    static func parse(_ snapshot: [String: Any]) -> [LimitWindow] {
        var out: [LimitWindow] = []
        for key in ["primary", "secondary"] {
            guard let w = snapshot[key] as? [String: Any],
                  let used = ProbeHTTP.number(w["usedPercent"]),
                  let minutes = ProbeHTTP.number(w["windowDurationMins"]),
                  let slot = slot(minutes: Int(minutes)),
                  !out.contains(where: { $0.id == slot.id }) else { continue }
            let resets = ProbeHTTP.number(w["resetsAt"]).map { Date(timeIntervalSince1970: $0) }
            out.append(LimitWindow(id: slot.id, label: slot.label,
                                   usedFraction: used / 100, resetsAt: resets))
        }
        return out
    }

    static func slot(minutes: Int) -> (id: String, label: String)? {
        switch minutes {
        case ...360: return ("5h", "5시간 한도")
        case 10080: return ("7d", "주간 한도")
        default: return nil
        }
    }
}
