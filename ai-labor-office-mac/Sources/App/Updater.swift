import SwiftUI
import AppKit
import CryptoKit

/// 최신 GitHub Release 태그가 앱 버전보다 크면 DMG를 받아 번들을 바꾸고 다시 실행한다.
/// 버전 비교는 점 단위 정수다. v2.9와 v2.9.1은 다르다.
/// DMG는 latest.json의 ML-DSA-65(FIPS 204) 서명을 내장 공개키로 검증한 뒤에만
/// 마운트한다. 서명 형식은 tools/release_sign.py와 같아야 한다.
@MainActor
final class Updater: ObservableObject {

    struct Release: Equatable {
        let tag: String            // e.g. "v2.3"
        let version: [Int]         // e.g. [2, 3]
        let dmgURL: URL
        let signature: Data?       // latest.json signatures.mac
        var versionText: String { version.map(String.init).joined(separator: ".") }
    }

    enum Phase: Equatable {
        case idle
        case checking
        case upToDate
        case available(Release)
        case downloading(Release)
        case installing(Release)
        case failed(String)
    }

    static let repo = "K-Mokky/ai-labor-office"
    /// 설치 페이지가 게시하는 버전. GitHub Release 태그와 별도로, 페이지의 latest.json이 기준이다.
    static let pageLatest = URL(string: "https://ai-labor-office.mokky.store/latest.json")!

    /// 업데이트 서명 공개키(ML-DSA-65). 개인키는 릴리스 담당자만 오프라인으로 가진다.
    nonisolated static let updatePublicKey = Data(base64Encoded:
        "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")!
    nonisolated static let updateContext = Data("ai-labor-office/update/v1".utf8)

    nonisolated static func signedMessage(version: String, fileSHA512 digest: SHA512.Digest) -> Data {
        let hex = digest.map { String(format: "%02x", $0) }.joined()
        return Data("mac\n\(version)\n\(hex)\n".utf8)
    }

    /// latest.json의 mac 서명이 이 DMG·버전에 대한 것인지 확인한다.
    nonisolated static func verifyUpdate(_ file: URL, version: String, signature: Data?,
                                         publicKey: Data = updatePublicKey) throws {
        guard let signature else { throw err("설치 페이지에 업데이트 서명이 없어 설치하지 않았습니다") }
        guard #available(macOS 26, *) else {
            throw err("업데이트 서명(ML-DSA) 검증은 macOS 26 이상에서만 돼요 — 설치 페이지에서 직접 받아 주세요")
        }
        let data = try Data(contentsOf: file, options: .mappedIfSafe)
        let message = signedMessage(version: version, fileSHA512: SHA512.hash(data: data))
        let key = try MLDSA65.PublicKey(rawRepresentation: publicKey)
        guard key.isValidSignature(signature, for: message, context: updateContext) else {
            throw err("업데이트 서명이 맞지 않아 설치하지 않았습니다")
        }
    }

    @Published private(set) var phase: Phase = .idle
    @Published private(set) var lastChecked: Date?

    static var currentVersionText: String {
        Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String ?? "0"
    }
    static var currentVersion: [Int] { parse(currentVersionText) ?? [0] }

    /// "v2.3" / "2.3.1" → [2,3] / [2,3,1]; nil when no numeric dot-version.
    static func parse(_ raw: String) -> [Int]? {
        let stripped = raw.trimmingCharacters(in: .whitespaces)
            .drop(while: { $0 == "v" || $0 == "V" })
        let parts = stripped.split(separator: ".")
        let ints = parts.compactMap { Int($0.prefix(while: \.isNumber)) }
        return ints.count == parts.count && !ints.isEmpty ? ints : nil
    }

    static func isNewer(_ a: [Int], than b: [Int]) -> Bool {
        for i in 0..<Swift.max(a.count, b.count) {
            let x = i < a.count ? a[i] : 0
            let y = i < b.count ? b[i] : 0
            if x != y { return x > y }
        }
        return false
    }

    /// Auto-install newer releases (settings toggle, default **off**). When off
    /// (the default), a new release only lights up the banner and waits for the
    /// user to press 업데이트 — the app never quits itself. Users who opt in still
    /// get the old download-and-relaunch behavior.
    var autoInstall: Bool {
        UserDefaults.standard.object(forKey: "autoUpdate") as? Bool ?? false
    }

    /// Release tags already auto-installed this session. A bundle whose
    /// CFBundleShortVersionString does not match the release tag would otherwise
    /// look "outdated" right after updating, so an opted-in auto-install could
    /// loop download → relaunch → download forever — the app appearing to quit
    /// itself over and over. Installing each tag at most once breaks that loop.
    private var autoInstalledTags: Set<String> = []

    init() {
        Self.removeCompletedInstaller()
    }

    private var isBusy: Bool {
        switch phase {
        case .checking, .downloading, .installing: return true
        default: return false
        }
    }

    // MARK: - Check

    func check() {
        guard !isBusy else { return }
        phase = .checking
        Task {
            do {
                let release = try await Self.fetchLatest()
                lastChecked = Date()
                if let release, Self.isNewer(release.version, than: Self.currentVersion) {
                    phase = .available(release)
                    if autoInstall, !autoInstalledTags.contains(release.tag) {
                        autoInstalledTags.insert(release.tag)
                        install(release)
                    }
                } else {
                    phase = .upToDate
                }
            } catch {
                lastChecked = Date()
                phase = .failed("업데이트 확인 실패: \(error.localizedDescription)")
            }
        }
    }

    /// 설치 페이지의 latest.json. 페이지 버전이 앱보다 크면 그 태그의 DMG를 받는다.
    /// 연결·계정은 번들 밖 Application Support에 있어서 교체해도 남지 않는다.
    static func fetchLatest() async throws -> Release? {
        var req = URLRequest(url: pageLatest, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 15)
        req.setValue("application/json", forHTTPHeaderField: "Accept")
        let (data, resp) = try await URLSession.shared.data(for: req)
        guard let http = resp as? HTTPURLResponse else { throw err("설치 페이지 응답이 없습니다") }
        guard http.statusCode == 200 else { throw err("설치 페이지 HTTP \(http.statusCode)") }
        guard let obj = try JSONSerialization.jsonObject(with: data) as? [String: Any] else {
            throw err("설치 페이지 버전을 읽지 못했습니다")
        }
        let versionText = (obj["version"] as? String) ?? (obj["tag"] as? String) ?? ""
        guard let version = parse(versionText) else { throw err("설치 페이지 버전이 아닙니다: \(versionText)") }
        let tag = (obj["tag"] as? String) ?? "v\(version.map(String.init).joined(separator: "."))"
        let signature = ((obj["signatures"] as? [String: Any])?["mac"] as? String)
            .flatMap { Data(base64Encoded: $0) }
        if let mac = obj["mac"] as? String,
           let url = URL(string: mac, relativeTo: pageLatest)?.absoluteURL {
            return Release(tag: tag, version: version, dmgURL: url, signature: signature)
        }
        return try await fetchReleaseAsset(tag: tag, version: version, signature: signature)
    }

    /// latest.json에 DMG 경로가 없으면 같은 태그의 GitHub Release 에셋을 쓴다.
    private static func fetchReleaseAsset(tag: String, version: [Int],
                                          signature: Data?) async throws -> Release {
        var req = URLRequest(url: URL(string: "https://api.github.com/repos/\(repo)/releases/tags/\(tag)")!)
        req.setValue("application/vnd.github+json", forHTTPHeaderField: "Accept")
        req.timeoutInterval = 15
        let (data, resp) = try await URLSession.shared.data(for: req)
        guard let http = resp as? HTTPURLResponse, http.statusCode == 200 else {
            throw err("릴리스 \(tag)를 찾지 못했습니다")
        }
        guard let obj = try JSONSerialization.jsonObject(with: data) as? [String: Any] else {
            throw err("릴리스 응답을 읽지 못했습니다")
        }
        let assets = obj["assets"] as? [[String: Any]] ?? []
        let dmgs: [(String, URL)] = assets.compactMap { a in
            guard let name = a["name"] as? String, name.hasSuffix(".dmg"),
                  let s = a["browser_download_url"] as? String,
                  let url = URL(string: s) else { return nil }
            return (name, url)
        }
        let dmg = dmgs.min(by: { a, b in
            func rank(_ name: String) -> Int {
                if name.hasPrefix("AI-Labor-Office-") { return 0 }
                if name.hasPrefix("AI-Nodongcheong-") { return 2 }
                return 1
            }
            return rank(a.0) < rank(b.0)
        })?.1
        guard let dmg else { throw err("릴리스 \(tag)에 .dmg 에셋이 없습니다") }
        return Release(tag: tag, version: version, dmgURL: dmg, signature: signature)
    }

    // MARK: - Install

    func install(_ release: Release) {
        if case .downloading = phase { return }
        if case .installing = phase { return }
        phase = .downloading(release)
        Task {
            do {
                let dmg = try await Self.download(release.dmgURL, version: release.versionText)
                do {
                    try await Task.detached {
                        try Self.verifyUpdate(dmg, version: release.versionText, signature: release.signature)
                    }.value
                } catch {
                    try? FileManager.default.removeItem(at: dmg)
                    throw error
                }
                phase = .installing(release)
                let target: URL
                do {
                    target = try await Task.detached {
                        try Self.replaceBundle(with: dmg)
                    }.value
                } catch {
                    try? FileManager.default.removeItem(at: dmg)
                    throw error
                }
                // 새 버전이 실제로 뜬 뒤에 이 DMG 하나만 지운다(removeCompletedInstaller).
                Self.recordInstaller(dmg, version: release.versionText)
                if !Self.relaunch(target) {
                    // 새 번들은 이미 설치됨 — 다음 수동 실행 때 반영된다. busy 상태로
                    // 남으면 이후 업데이트 확인까지 막히므로 .failed로 풀어준다.
                    phase = .failed("업데이트는 설치되었지만 재시작에 실패했습니다 — 앱을 수동으로 다시 실행하세요")
                }
            } catch {
                NSLog("[Updater] install failed: %@", error.localizedDescription)
                phase = .failed("업데이트 실패: \(error.localizedDescription)")
            }
        }
    }

    nonisolated private static func download(_ url: URL, version: String) async throws -> URL {
        let (tmp, resp) = try await URLSession.shared.download(from: url)
        guard (resp as? HTTPURLResponse)?.statusCode == 200 else {
            try? FileManager.default.removeItem(at: tmp)
            throw err("DMG 다운로드 실패")
        }
        let dst = installerURL(version: version)
        try? FileManager.default.removeItem(at: dst)   // 같은 버전의 이전 시도분
        try FileManager.default.moveItem(at: tmp, to: dst)
        return dst
    }

    // MARK: - Installer cleanup

    /// 업데이트에 쓴 DMG. 버전마다 이름이 달라서 지울 파일을 버전으로 특정한다.
    nonisolated static func installerURL(version: String) -> URL {
        FileManager.default.temporaryDirectory
            .appendingPathComponent("AI-Labor-Office-\(version)-update.dmg")
    }

    private static let pendingInstallerKey = "pendingInstallerCleanup"

    /// 번들 교체가 끝난 DMG를 기억해 둔다. 지우는 건 새 버전이 실행된 뒤다.
    private static func recordInstaller(_ dmg: URL, version: String) {
        UserDefaults.standard.set(["version": version, "path": dmg.path], forKey: pendingInstallerKey)
    }

    /// 실행 중인 앱이 기록된 버전 이상이면 그 버전으로의 업데이트가 끝난 것이다.
    /// 그 버전의 DMG 경로 하나만 지우고, 다른 파일은 건드리지 않는다.
    /// 아직 이전 버전이 실행 중이면(재시작 전) 기록을 남겨 다음 실행 때 지운다.
    static func removeCompletedInstaller(defaults: UserDefaults = .standard,
                                         current: [Int]? = nil) {
        let current = current ?? currentVersion
        guard let record = defaults.dictionary(forKey: pendingInstallerKey) else { return }
        guard let versionText = record["version"] as? String,
              let path = record["path"] as? String,
              let version = parse(versionText) else {
            defaults.removeObject(forKey: pendingInstallerKey)
            return
        }
        if isNewer(version, than: current) { return }
        defaults.removeObject(forKey: pendingInstallerKey)
        let expected = installerURL(version: versionText).standardizedFileURL.path
        guard URL(fileURLWithPath: path).standardizedFileURL.path == expected else { return }
        try? FileManager.default.removeItem(atPath: expected)
    }

    /// Mounts the DMG, swaps the running bundle for the .app inside, unmounts.
    /// Rolls the old bundle back if the copy fails.
    nonisolated private static func replaceBundle(with dmg: URL) throws -> URL {
        let fm = FileManager.default
        let mount = fm.temporaryDirectory
            .appendingPathComponent("AI Labor Office-mount-\(UUID().uuidString)")
        try run("/usr/bin/hdiutil", "attach", dmg.path,
                "-nobrowse", "-readonly", "-mountpoint", mount.path)
        defer {
            _ = try? run("/usr/bin/hdiutil", "detach", mount.path, "-force")
        }

        // 아무 .app이나 설치하면 위험하다 — 번들 ID가 우리 앱과 일치하는 것만 채택.
        let expectedID = Bundle.main.bundleIdentifier ?? "com.mokky.aiusage"
        let apps = try fm.contentsOfDirectory(atPath: mount.path).filter { $0.hasSuffix(".app") }
        var foundIDs: [String] = []
        var matched: String?
        for name in apps {
            let id = Bundle(url: mount.appendingPathComponent(name))?.bundleIdentifier ?? "(식별자 없음)"
            foundIDs.append(id)
            if id == expectedID { matched = name; break }
        }
        guard let appName = matched else {
            throw err(apps.isEmpty
                ? "DMG 안에 .app이 없습니다"
                : "DMG 안에 \(expectedID) 앱이 없습니다 (발견: \(foundIDs.joined(separator: ", ")))")
        }
        let source = mount.appendingPathComponent(appName)
        let target = Bundle.main.bundleURL
        let parked = fm.temporaryDirectory
            .appendingPathComponent("AI Labor Office-old-\(UUID().uuidString).app")

        try fm.moveItem(at: target, to: parked)
        do {
            try run("/usr/bin/ditto", source.path, target.path)
        } catch {
            try? fm.removeItem(at: target)
            try? fm.moveItem(at: parked, to: target)   // roll back
            throw error
        }
        _ = try? run("/usr/bin/xattr", "-r", "-d", "com.apple.quarantine", target.path)
        try? fm.removeItem(at: parked)
        return target
    }

    /// Spawns a detached opener that outlives this process, then quits so the
    /// new binary takes over the status items. Returns false when the opener
    /// could not be spawned — the caller must then keep the app running.
    nonisolated private static func relaunch(_ appURL: URL) -> Bool {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/bin/sh")
        p.arguments = ["-c", "sleep 1; exec /usr/bin/open \"$0\"", appURL.path]
        do {
            try p.run()
        } catch {
            NSLog("[Updater] relaunch spawn failed: %@", error.localizedDescription)
            return false
        }
        DispatchQueue.main.async { NSApp.terminate(nil) }
        return true
    }

    // MARK: - Helpers

    @discardableResult
    nonisolated private static func run(_ tool: String, _ args: String...) throws -> String {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: tool)
        p.arguments = args
        let pipe = Pipe()
        p.standardOutput = pipe
        p.standardError = pipe
        try p.run()
        p.waitUntilExit()
        let out = String(data: pipe.fileHandleForReading.readDataToEndOfFile(),
                         encoding: .utf8) ?? ""
        guard p.terminationStatus == 0 else {
            let name = URL(fileURLWithPath: tool).lastPathComponent
            throw err("\(name) 실패(\(p.terminationStatus)): \(out.prefix(200))")
        }
        return out
    }

    nonisolated private static func err(_ msg: String) -> Error {
        NSError(domain: "Updater", code: 1,
                userInfo: [NSLocalizedDescriptionKey: msg])
    }
}
