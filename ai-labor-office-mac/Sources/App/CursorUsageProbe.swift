import Foundation
import SQLite3

/// Cursor's official included-usage meter for the current billing cycle.
///
/// Those percentages are metered provider-side and cannot be reproduced from
/// local transcripts: the plan ceiling is never written to disk. The report
/// comes from `DashboardService/GetCurrentPeriodUsage` (Connect JSON),
/// authenticated with the Cursor IDE token in
/// `~/Library/Application Support/Cursor/User/globalStorage/state.vscdb`.
///
/// The stored access token is only ever read. A 401 triggers an in-memory
/// `refresh_token` grant against `/oauth/token` so this probe keeps working
/// after the access JWT lapses, but the rotated pair is not written back —
/// Cursor owns that database and rewriting it while the IDE is running would
/// race its own storage.
enum CursorUsageProbe {
    private static let usageURL = URL(
        string: "https://api2.cursor.sh/aiserver.v1.DashboardService/GetCurrentPeriodUsage")!
    private static let tokenURL = URL(string: "https://api2.cursor.sh/oauth/token")!
    /// Public desktop OAuth client id shipped in Cursor's own credentials.
    private static let fallbackClientID = "KbZUR41cY7W6zRSdpSUJ7I7mLYBKOCmB"
    private static let timeout: TimeInterval = 8

    private static let session: URLSession = {
        let cfg = URLSessionConfiguration.ephemeral
        cfg.requestCachePolicy = .reloadIgnoringLocalAndRemoteCacheData
        cfg.urlCache = nil
        cfg.timeoutIntervalForRequest = timeout
        return URLSession(configuration: cfg)
    }()

    private static let loginHint = "Cursor 앱에서 다시 로그인하세요."

    /// The live billing-cycle meter, or the reason it could not be read.
    /// Synchronous: callers run on a background queue.
    static func fetch() -> (billing: CursorBilling?, issue: String?) {
        guard let token = accessToken() else {
            return (nil, "Cursor 앱에 로그인돼 있지 않아요. \(loginHint)")
        }
        if let live = fetchLive(token: token) { return (live, nil) }
        if let refreshed = refreshAccessToken(), let live = fetchLive(token: refreshed) {
            return (live, nil)
        }
        return (nil, "Cursor가 저장된 로그인을 받지 않아요. \(loginHint)")
    }

    // MARK: - Credentials

    private static var stateDB: String {
        SnapshotIO.realHome
            + "/Library/Application Support/Cursor/User/globalStorage/state.vscdb"
    }

    private static func accessToken() -> String? {
        itemValue("cursorAuth/accessToken")
    }

    private static func refreshToken() -> String? {
        itemValue("cursorAuth/refreshToken")
    }

    private static func clientID() -> String {
        if let raw = itemValue(
            "src.vs.platform.reactivestorage.browser.reactiveStorageServiceImpl.persistentStorage.applicationUser"),
           let obj = try? JSONSerialization.jsonObject(with: Data(raw.utf8)) as? [String: Any],
           let creds = obj["cursorCreds"] as? [String: Any],
           let id = creds["authClientId"] as? String, !id.isEmpty {
            return id
        }
        return fallbackClientID
    }

    private static func itemValue(_ key: String) -> String? {
        guard FileManager.default.fileExists(atPath: stateDB) else { return nil }
        let escaped = key.replacingOccurrences(of: "'", with: "''")
        return try? UsageStore.withSQLiteCopy(of: stateDB, label: "cursor-auth") { db in
            var stmt: OpaquePointer?
            let sql = "SELECT value FROM ItemTable WHERE key = '\(escaped)'"
            guard sqlite3_prepare_v2(db, sql, -1, &stmt, nil) == SQLITE_OK else { return nil }
            defer { sqlite3_finalize(stmt) }
            guard sqlite3_step(stmt) == SQLITE_ROW,
                  let ptr = sqlite3_column_text(stmt, 0) else { return nil }
            let s = String(cString: ptr)
            return s.isEmpty ? nil : s
        }
    }

    /// In-memory refresh only. Never writes the rotated tokens back to Cursor.
    private static func refreshAccessToken() -> String? {
        guard let refresh = refreshToken(), !refresh.isEmpty else { return nil }
        var req = URLRequest(url: tokenURL, timeoutInterval: timeout)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.setValue("ide", forHTTPHeaderField: "x-cursor-client-type")
        req.httpBody = try? JSONSerialization.data(withJSONObject: [
            "grant_type": "refresh_token",
            "client_id": clientID(),
            "refresh_token": refresh,
        ])
        guard let obj = send(req),
              let access = obj["access_token"] as? String ?? obj["accessToken"] as? String,
              !access.isEmpty else { return nil }
        return access
    }

    // MARK: - Live report

    private static func fetchLive(token: String) -> CursorBilling? {
        var req = URLRequest(url: usageURL,
                             cachePolicy: .reloadIgnoringLocalAndRemoteCacheData,
                             timeoutInterval: timeout)
        req.httpMethod = "POST"
        req.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.setValue("1", forHTTPHeaderField: "Connect-Protocol-Version")
        req.setValue("ide", forHTTPHeaderField: "x-cursor-client-type")
        req.httpBody = Data("{}".utf8)
        guard let obj = send(req) else { return nil }
        return parse(obj)
    }

    /// `totalPercentUsed` is 0…100 of the included allotment. Spend fields are
    /// cents in the protobuf and omitted from JSON when zero, so the percent
    /// is the only field that is always present.
    static func parse(_ obj: [String: Any]) -> CursorBilling? {
        let plan = obj["planUsage"] as? [String: Any] ?? [:]
        guard let percent = numberValue(plan["totalPercentUsed"])
                ?? computedPercent(plan) else { return nil }
        let start = parseMillis(obj["billingCycleStart"])
        let end = parseMillis(obj["billingCycleEnd"])
        return CursorBilling(usedPercent: percent, periodStart: start,
                             periodEnd: end, fetchedAt: Date())
    }

    /// Fallback when the server omitted `totalPercentUsed` but still sent
    /// included spend / limit (cents).
    private static func computedPercent(_ plan: [String: Any]) -> Double? {
        guard let limit = numberValue(plan["limit"]), limit > 0 else { return nil }
        let used = numberValue(plan["includedSpend"]) ?? numberValue(plan["totalSpend"]) ?? 0
        return min(max(used / limit * 100, 0), 100)
    }

    // MARK: - HTTP + parsing helpers

    private static func send(_ req: URLRequest) -> [String: Any]? {
        var result: [String: Any]?
        let done = DispatchSemaphore(value: 0)
        session.dataTask(with: req) { data, response, _ in
            if (response as? HTTPURLResponse)?.statusCode == 200, let data {
                result = try? JSONSerialization.jsonObject(with: data) as? [String: Any]
            }
            done.signal()
        }.resume()
        _ = done.wait(timeout: .now() + timeout + 2)
        return result
    }

    private static func numberValue(_ any: Any?) -> Double? {
        switch any {
        case let d as Double: return d
        case let i as Int: return Double(i)
        case let n as NSNumber: return n.doubleValue
        case let s as String: return Double(s)
        default: return nil
        }
    }

    /// Billing-cycle timestamps arrive as millisecond strings (`"1787154007097"`)
    /// or as numbers; seconds are accepted as a last resort.
    private static func parseMillis(_ any: Any?) -> Date? {
        guard let n = numberValue(any), n > 0 else { return nil }
        let seconds = n > 1_000_000_000_000 ? n / 1000 : n
        return Date(timeIntervalSince1970: seconds)
    }
}

/// Cursor's included-usage meter for the current monthly billing cycle.
struct CursorBilling {
    var usedPercent: Double
    var periodStart: Date?
    var periodEnd: Date?
    var fetchedAt: Date

    var fraction: Double { min(max(usedPercent / 100, 0), 1) }

    /// Reuses the existing `limitWindow("7d")` slot so the week card / week
    /// menu-bar fill light up. Cursor has no 5-hour session quota.
    var monthlyWindow: LimitWindow {
        LimitWindow(id: "7d", label: "월간 한도",
                    usedFraction: fraction, resetsAt: periodEnd, asOf: fetchedAt)
    }
}
