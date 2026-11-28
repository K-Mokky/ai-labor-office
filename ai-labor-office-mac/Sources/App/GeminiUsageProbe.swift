import Foundation

/// Gemini model quotas, read from Antigravity or the Gemini CLI.
///
/// 1. Antigravity (while the app runs): its local language server answers
///    `LanguageServerService/GetUserStatus` with every model's
///    `quotaInfo.remainingFraction` / `resetTime`. The server's CSRF token and
///    ports come from its own command line, so no Google token is touched.
/// 2. Gemini CLI: its login in `~/.gemini/oauth_creds.json` asks Code Assist
///    (`v1internal:loadCodeAssist` → `retrieveUserQuota`) for the per-model
///    buckets. A lapsed access token is renewed in memory with the CLI's own
///    OAuth client, read from the installed CLI; Google refresh tokens do not
///    rotate, so the CLI's login is unaffected and nothing is written back.
///
/// The most constrained model fills the session slot ("5h"); Gemini has no
/// weekly window.
enum GeminiUsageProbe {
    private static let codeAssist = "https://cloudcode-pa.googleapis.com/v1internal"
    private static let tokenURL = URL(string: "https://oauth2.googleapis.com/token")!

    private static let cache = ProbeCache(interval: 120, backoff: 120)

    static func fetch() -> LimitReport { cache.read(fetchLive) }

    private static func fetchLive() -> LimitReport {
        if let windows = Antigravity.fetch(), !windows.isEmpty { return LimitReport(windows: windows) }
        let cli = fetchCLI()
        if let window = cli.window { return LimitReport(windows: [window]) }
        return LimitReport(issue: cli.issue)
    }

    /// The most-used model as the session window.
    static func mostUsed(_ models: [(label: String, remaining: Double, resetsAt: Date?)],
                         source: String) -> LimitWindow? {
        guard let worst = models.min(by: { $0.remaining < $1.remaining }) else { return nil }
        return LimitWindow(id: "5h", label: "\(source) · \(worst.label)",
                           usedFraction: min(max(1 - worst.remaining, 0), 1),
                           resetsAt: worst.resetsAt)
    }

    // MARK: - Antigravity language server

    enum Antigravity {
        /// The language server uses a self-signed certificate on loopback.
        private final class LoopbackTrust: NSObject, URLSessionDelegate {
            func urlSession(_ session: URLSession, didReceive challenge: URLAuthenticationChallenge,
                            completionHandler: @escaping (URLSession.AuthChallengeDisposition, URLCredential?) -> Void) {
                if challenge.protectionSpace.host == "127.0.0.1",
                   let trust = challenge.protectionSpace.serverTrust {
                    completionHandler(.useCredential, URLCredential(trust: trust))
                } else {
                    completionHandler(.performDefaultHandling, nil)
                }
            }
        }

        private static let session: URLSession = {
            let cfg = URLSessionConfiguration.ephemeral
            cfg.urlCache = nil
            cfg.timeoutIntervalForRequest = 4
            return URLSession(configuration: cfg, delegate: LoopbackTrust(), delegateQueue: nil)
        }()

        static func fetch() -> [LimitWindow]? {
            guard let server = findServer() else { return nil }
            for port in server.ports {
                for scheme in ["https", "http"] {
                    if let obj = getUserStatus(scheme: scheme, port: port, csrf: server.csrf) {
                        return parse(obj)
                    }
                }
            }
            return nil
        }

        static func parse(_ obj: [String: Any]) -> [LimitWindow] {
            let status = obj["userStatus"] as? [String: Any] ?? [:]
            let data = status["cascadeModelConfigData"] as? [String: Any] ?? [:]
            let configs = data["clientModelConfigs"] as? [[String: Any]] ?? []
            let models: [(label: String, remaining: Double, resetsAt: Date?)] = configs.compactMap { c in
                guard let quota = c["quotaInfo"] as? [String: Any] else { return nil }
                // proto3 JSON omits zero values: a quota with no fraction is spent.
                let remaining = ProbeHTTP.number(quota["remainingFraction"]) ?? 0
                let label = c["label"] as? String ?? "Gemini"
                return (label, remaining, ProbeHTTP.isoDate(quota["resetTime"] as? String))
            }
            return mostUsed(models, source: "Antigravity").map { [$0] } ?? []
        }

        private struct Server { var csrf: String; var ports: [Int] }

        /// The running Antigravity language server: CSRF token from its
        /// arguments, candidate ports from its listening sockets.
        private static func findServer() -> Server? {
            guard let ps = CLIRunner.run("/bin/ps", ["-axww", "-o", "pid=,command="], timeout: 5),
                  let text = String(data: ps.out, encoding: .utf8) else { return nil }
            for line in text.split(separator: "\n") {
                let s = line.trimmingCharacters(in: .whitespaces)
                guard s.contains("language_server"), s.lowercased().contains("antigravity"),
                      let csrf = argument("--csrf_token", in: s),
                      let pid = s.split(separator: " ").first.flatMap({ Int($0) }) else { continue }
                var ports = listeningPorts(pid: pid)
                if let ext = argument("--extension_server_port", in: s).flatMap(Int.init) {
                    ports.removeAll { $0 == ext }
                    ports.append(ext)   // the extension port answers last, if at all
                }
                if !ports.isEmpty { return Server(csrf: csrf, ports: ports) }
            }
            return nil
        }

        private static func argument(_ flag: String, in command: String) -> String? {
            let parts = command.split(separator: " ")
            for (i, p) in parts.enumerated() {
                if p == flag, i + 1 < parts.count { return String(parts[i + 1]) }
                if p.hasPrefix(flag + "=") { return String(p.dropFirst(flag.count + 1)) }
            }
            return nil
        }

        private static func listeningPorts(pid: Int) -> [Int] {
            guard let r = CLIRunner.run("/usr/sbin/lsof",
                                        ["-nP", "-a", "-iTCP", "-sTCP:LISTEN", "-p", String(pid)],
                                        timeout: 5),
                  let text = String(data: r.out, encoding: .utf8) else { return [] }
            var ports: [Int] = []
            for line in text.split(separator: "\n") {
                guard let addr = line.split(separator: " ").first(where: { $0.contains(":") && $0.first != "(" }),
                      let port = addr.split(separator: ":").last.flatMap({ Int($0) }),
                      !ports.contains(port) else { continue }
                ports.append(port)
            }
            return ports
        }

        private static func getUserStatus(scheme: String, port: Int, csrf: String) -> [String: Any]? {
            guard let url = URL(string: "\(scheme)://127.0.0.1:\(port)/exa.language_server_pb.LanguageServerService/GetUserStatus")
            else { return nil }
            var req = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalAndRemoteCacheData,
                                 timeoutInterval: 4)
            req.httpMethod = "POST"
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            req.setValue("1", forHTTPHeaderField: "Connect-Protocol-Version")
            req.setValue(csrf, forHTTPHeaderField: "X-Codeium-Csrf-Token")
            req.httpBody = try? JSONSerialization.data(withJSONObject: [
                "metadata": ["ideName": "antigravity", "extensionName": "antigravity", "locale": "en"],
            ])
            let (status, data) = ProbeHTTP.send(req, session: session)
            guard status == 200, let obj = ProbeHTTP.json(data), obj["userStatus"] != nil else { return nil }
            return obj
        }
    }

    // MARK: - Gemini CLI

    private static let cliLoginHint = "Antigravity를 켜 두거나 터미널에서 gemini 로 로그인하세요."

    private static func fetchCLI() -> (window: LimitWindow?, issue: String) {
        let path = SnapshotIO.realHome + "/.gemini/oauth_creds.json"
        guard let data = FileManager.default.contents(atPath: path),
              let creds = try? JSONSerialization.jsonObject(with: data) as? [String: Any]
        else { return (nil, "Gemini 로그인을 찾지 못했어요. \(cliLoginHint)") }

        var token = creds["access_token"] as? String
        let expiry = ProbeHTTP.number(creds["expiry_date"]).map { Date(timeIntervalSince1970: $0 / 1000) }
        if token == nil || (expiry ?? .distantPast).timeIntervalSinceNow < 60 {
            token = (creds["refresh_token"] as? String).flatMap(refresh)
        }
        guard let token else { return (nil, "Gemini CLI 로그인이 만료됐어요. \(cliLoginHint)") }

        let load = post("loadCodeAssist", token: token, body: [
            "metadata": ["ideType": "IDE_UNSPECIFIED", "platform": "PLATFORM_UNSPECIFIED",
                         "pluginType": "GEMINI"],
        ])
        let project = (load?["cloudaicompanionProject"] as? String)
            ?? ((load?["cloudaicompanionProject"] as? [String: Any])?["id"] as? String)
        guard let project else { return (nil, "Gemini Code Assist 프로젝트를 찾지 못했어요.") }
        guard let quota = post("retrieveUserQuota", token: token, body: ["project": project])
        else { return (nil, "Gemini 한도를 읽지 못했어요.") }
        guard let window = parseBuckets(quota) else { return (nil, "Gemini 한도 응답이 비어 있어요.") }
        return (window, "")
    }

    static func parseBuckets(_ obj: [String: Any]) -> LimitWindow? {
        let buckets = obj["buckets"] as? [[String: Any]] ?? []
        let models: [(label: String, remaining: Double, resetsAt: Date?)] = buckets.compactMap { b in
            guard let remaining = ProbeHTTP.number(b["remainingFraction"]) else { return nil }
            let label = prettyModelName(b["modelId"] as? String ?? "gemini")
            return (label, remaining, ProbeHTTP.isoDate(b["resetTime"] as? String))
        }
        return mostUsed(models, source: "Gemini CLI")
    }

    private static func post(_ method: String, token: String, body: [String: Any]) -> [String: Any]? {
        guard let url = URL(string: "\(codeAssist):\(method)") else { return nil }
        var req = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalAndRemoteCacheData,
                             timeoutInterval: ProbeHTTP.timeout)
        req.httpMethod = "POST"
        req.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = try? JSONSerialization.data(withJSONObject: body)
        let (status, data) = ProbeHTTP.send(req)
        return status == 200 ? ProbeHTTP.json(data) : nil
    }

    /// In-memory refresh with the Gemini CLI's OAuth client.
    private static func refresh(_ refreshToken: String) -> String? {
        guard let client = cliOAuthClient() else { return nil }
        var req = URLRequest(url: tokenURL, timeoutInterval: ProbeHTTP.timeout)
        req.httpMethod = "POST"
        req.setValue("application/x-www-form-urlencoded", forHTTPHeaderField: "Content-Type")
        var form = URLComponents()
        form.queryItems = [
            .init(name: "grant_type", value: "refresh_token"),
            .init(name: "refresh_token", value: refreshToken),
            .init(name: "client_id", value: client.id),
            .init(name: "client_secret", value: client.secret),
        ]
        req.httpBody = form.percentEncodedQuery?
            .replacingOccurrences(of: "+", with: "%2B").data(using: .utf8)
        let (status, data) = ProbeHTTP.send(req)
        guard status == 200 else { return nil }
        return ProbeHTTP.json(data)?["access_token"] as? String
    }

    private static var cachedClient: (id: String, secret: String)??

    /// The installed-app OAuth client the Gemini CLI ships in its bundle.
    private static func cliOAuthClient() -> (id: String, secret: String)? {
        if let cached = cachedClient { return cached }
        var found: (String, String)?
        if let bin = CLILocator.path(for: "gemini") {
            let real = (try? FileManager.default.destinationOfSymbolicLink(atPath: bin))
                .map { URL(fileURLWithPath: $0, relativeTo: URL(fileURLWithPath: bin)
                    .deletingLastPathComponent()).standardized.path } ?? bin
            let bundle = (real as NSString).deletingLastPathComponent
            let files = (try? FileManager.default.contentsOfDirectory(atPath: bundle)) ?? []
            for name in files where name.hasSuffix(".js") {
                guard let text = try? String(contentsOfFile: bundle + "/" + name, encoding: .utf8),
                      let id = capture(#"OAUTH_CLIENT_ID = "([^"]+)""#, in: text),
                      let secret = capture(#"OAUTH_CLIENT_SECRET = "([^"]+)""#, in: text)
                else { continue }
                found = (id, secret)
                break
            }
        }
        cachedClient = .some(found)
        return found
    }

    private static func capture(_ pattern: String, in text: String) -> String? {
        guard let re = try? NSRegularExpression(pattern: pattern),
              let m = re.firstMatch(in: text, range: NSRange(text.startIndex..., in: text)),
              let r = Range(m.range(at: 1), in: text) else { return nil }
        return String(text[r])
    }
}
