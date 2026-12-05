import Foundation

// 한도 조회 공통 타입과 HTTP 도우미.
// 한도는 프로바이더가 서버에서 재는 값이라 로컬 로그로 재현할 수 없다.
// 그래서 각 AI의 공식 앱·CLI 로그인으로 서버에 묻고, 못 읽으면 이유를 사용자에게 보여준다.

/// One AI's quota read: the windows that could be read, and — when they are
/// missing or stale — a user-facing reason with the fix ("claude auth login").
struct LimitReport {
    var windows: [LimitWindow] = []
    var issue: String? = nil
}

/// Spaces out live quota reads and keeps the last good windows.
///
/// The Claude usage endpoint answers bursts with `429 Retry-After: 0`, which
/// URLSession keeps retrying until the request times out — so polling it every
/// 60s (next to other clients polling the same account) left the meter blank.
/// After a failure the last good windows are shown, stamped with their fetch
/// time so the UI can say how old they are, until their reset time passes.
final class ProbeCache {
    private let interval: TimeInterval
    private let backoff: TimeInterval
    private var good: (windows: [LimitWindow], at: Date)?
    private var lastLive = Date.distantPast
    private var lastFailed = false
    private var issue: String?
    private let lock = NSLock()

    init(interval: TimeInterval, backoff: TimeInterval) {
        self.interval = interval
        self.backoff = backoff
    }

    /// Makes the next read go live, e.g. right after the user logs in again.
    func expire() {
        lock.lock()
        defer { lock.unlock() }
        lastLive = .distantPast
    }

    /// `interval` overrides the spacing after a good read for this call, so a
    /// caller can read faster while the account is busy. A failed read always
    /// waits out `backoff`.
    func read(interval override: TimeInterval? = nil, _ live: () -> LimitReport) -> LimitReport {
        lock.lock()
        defer { lock.unlock() }
        let now = Date()
        let wait = lastFailed ? backoff : (override ?? interval)
        if now < lastLive.addingTimeInterval(wait) {
            return LimitReport(windows: good.map { stamped($0, now: now) } ?? [], issue: issue)
        }
        let report = live()
        lastLive = now
        if report.issue == nil, !report.windows.isEmpty, report.windows.allSatisfy({ $0.asOf == nil }) {
            good = (report.windows, now)
            issue = nil
            lastFailed = false
            return report
        }
        issue = report.issue
        lastFailed = true
        guard let good else { return report }
        let kept = stamped(good, now: now)
        return kept.isEmpty ? report : LimitReport(windows: kept, issue: report.issue)
    }

    private func stamped(_ good: (windows: [LimitWindow], at: Date), now: Date) -> [LimitWindow] {
        good.windows
            .filter { ($0.resetsAt ?? .distantFuture) > now }
            .map { var w = $0; w.asOf = good.at; return w }
    }
}

enum ProbeHTTP {
    static let timeout: TimeInterval = 8

    /// A quota report is only interesting live; `URLSession.shared` caches
    /// these endpoints on disk and replays them, freezing the meter.
    static let session: URLSession = {
        let cfg = URLSessionConfiguration.ephemeral
        cfg.requestCachePolicy = .reloadIgnoringLocalAndRemoteCacheData
        cfg.urlCache = nil
        cfg.timeoutIntervalForRequest = timeout
        return URLSession(configuration: cfg)
    }()

    /// Synchronous on purpose: every caller already runs on a background queue.
    /// `status` is 0 when the request never got an HTTP response.
    static func send(_ req: URLRequest, session: URLSession = session) -> (status: Int, data: Data?) {
        var status = 0
        var body: Data?
        let done = DispatchSemaphore(value: 0)
        session.dataTask(with: req) { data, response, _ in
            status = (response as? HTTPURLResponse)?.statusCode ?? 0
            body = data
            done.signal()
        }.resume()
        guard done.wait(timeout: .now() + req.timeoutInterval + 2) == .success else { return (0, nil) }
        return (status, body)
    }

    static func json(_ data: Data?) -> [String: Any]? {
        data.flatMap { try? JSONSerialization.jsonObject(with: $0) as? [String: Any] }
    }

    static func number(_ any: Any?) -> Double? {
        switch any {
        case let d as Double: return d
        case let i as Int: return Double(i)
        case let n as NSNumber: return n.doubleValue
        case let s as String: return Double(s)
        default: return nil
        }
    }

    /// ISO-8601 with any number of fractional digits (`…59.537947+00:00`,
    /// `…59.123456789Z`); ISO8601DateFormatter only takes up to three.
    static func isoDate(_ raw: String?) -> Date? {
        guard var s = raw else { return nil }
        if let dot = s.firstIndex(of: "."),
           let tz = s[dot...].firstIndex(where: { $0 == "+" || $0 == "-" || $0 == "Z" }) {
            s.removeSubrange(dot..<tz)
        }
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withInternetDateTime]
        return f.date(from: s)
    }
}
