import Foundation

// 공식 CLI를 찾고 실행하는 도구.
// 메뉴바 앱은 로그인 셸의 PATH를 물려받지 않는다. 그래서 사용자 셸에 먼저 묻고
// (터미널에서 쓰는 바로 그 CLI), 실패하면 설치 관리자가 흔히 쓰는 디렉터리를 훑는다.
// 찾은 경로는 프로세스 수명 동안 캐시한다. 셸을 띄우므로 백그라운드에서만 부른다.

enum CLILocator {
    private static var cache: [String: String?] = [:]
    private static let lock = NSLock()

    /// Directories the usual installers (native installer, Homebrew, npm,
    /// bun, volta, nvm, per-tool homes) put CLI binaries in.
    static var searchDirs: [String] {
        let home = SnapshotIO.realHome
        var dirs = [
            home + "/.local/bin",
            home + "/.claude/local",
            home + "/.grok/bin",
            "/opt/homebrew/bin",
            "/usr/local/bin",
            home + "/.npm-global/bin",
            home + "/.bun/bin",
            home + "/.volta/bin",
            home + "/bin",
            "/usr/bin",
        ]
        let nvm = home + "/.nvm/versions/node"
        if let versions = try? FileManager.default.contentsOfDirectory(atPath: nvm) {
            dirs += versions.sorted(by: >).map { nvm + "/" + $0 + "/bin" }
        }
        return dirs
    }

    /// Absolute path of an executable named `name`, or nil when not installed.
    /// Blocking (may start the user's shell): call off the main thread.
    static func path(for name: String) -> String? {
        lock.lock()
        defer { lock.unlock() }
        if let hit = cache[name] { return hit }
        let fm = FileManager.default
        let found = shellLookup(name)
            ?? searchDirs.map { $0 + "/" + name }.first { fm.isExecutableFile(atPath: $0) }
        cache[name] = found
        return found
    }

    /// `command -v name` in the user's interactive login shell, so a stale
    /// second install elsewhere on disk never shadows the one the user runs.
    private static func shellLookup(_ name: String) -> String? {
        let shell = ProcessInfo.processInfo.environment["SHELL"].flatMap { $0.isEmpty ? nil : $0 }
            ?? "/bin/zsh"
        guard let r = CLIRunner.run(shell, ["-ilc", "command -v \(name)"], timeout: 8),
              r.status == 0, let text = String(data: r.out, encoding: .utf8) else { return nil }
        let path = text.split(separator: "\n").map { $0.trimmingCharacters(in: .whitespaces) }
            .last { $0.hasPrefix("/") }
        return path.flatMap { FileManager.default.isExecutableFile(atPath: $0) ? $0 : nil }
    }

    /// PATH for child processes: the tool's own directory first (npm shims
    /// need `node` next to them), then the usual install locations.
    static func childPath(for executable: String) -> String {
        var dirs = [(executable as NSString).deletingLastPathComponent]
        dirs += searchDirs
        dirs += ["/bin", "/usr/sbin", "/sbin"]
        var seen = Set<String>()
        return dirs.filter { seen.insert($0).inserted }.joined(separator: ":")
    }
}

enum CLIRunner {
    private static func makeProcess(_ path: String, _ args: [String], cwd: String?) -> Process {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: path)
        p.arguments = args
        var env = ProcessInfo.processInfo.environment
        env["HOME"] = SnapshotIO.realHome
        env["PATH"] = CLILocator.childPath(for: path)
        p.environment = env
        p.currentDirectoryURL = URL(fileURLWithPath: cwd ?? NSTemporaryDirectory())
        p.standardInput = FileHandle.nullDevice
        p.standardError = FileHandle.nullDevice
        return p
    }

    /// Runs a command to completion. Returns its exit status and stdout, or nil
    /// when it could not start or outlived `timeout` (it is then terminated).
    static func run(_ path: String, _ args: [String], cwd: String? = nil,
                    timeout: TimeInterval) -> (status: Int32, out: Data)? {
        let p = makeProcess(path, args, cwd: cwd)
        let out = Pipe()
        p.standardOutput = out
        var data = Data()
        let reader = DispatchGroup()
        reader.enter()
        DispatchQueue.global().async {
            data = out.fileHandleForReading.readDataToEndOfFile()
            reader.leave()
        }
        let exited = DispatchSemaphore(value: 0)
        p.terminationHandler = { _ in exited.signal() }
        guard (try? p.run()) != nil else {
            try? out.fileHandleForWriting.close()   // unblocks the reader
            return nil
        }
        if exited.wait(timeout: .now() + timeout) == .timedOut {
            p.terminate()
            _ = reader.wait(timeout: .now() + 2)
            return nil
        }
        _ = reader.wait(timeout: .now() + 2)
        return (p.terminationStatus, data)
    }

    /// Starts a JSON-lines server (e.g. `codex app-server`), writes `requests`
    /// to its stdin, and returns the first stdout object `match` accepts. The
    /// process is terminated as soon as that object arrives or `timeout` hits.
    static func converse(_ path: String, _ args: [String], requests: [[String: Any]],
                         timeout: TimeInterval,
                         match: @escaping ([String: Any]) -> Bool) -> [String: Any]? {
        let p = makeProcess(path, args, cwd: nil)
        let input = Pipe(), output = Pipe()
        p.standardInput = input
        p.standardOutput = output

        let lock = NSLock()
        var buffer = Data()
        var answer: [String: Any]?
        let done = DispatchSemaphore(value: 0)
        output.fileHandleForReading.readabilityHandler = { handle in
            let chunk = handle.availableData
            lock.lock()
            defer { lock.unlock() }
            guard answer == nil else { return }
            if chunk.isEmpty { done.signal(); return }   // EOF: server exited
            buffer.append(chunk)
            while let nl = buffer.firstIndex(of: 0x0A) {
                let line = buffer[buffer.startIndex..<nl]
                buffer.removeSubrange(buffer.startIndex...nl)
                if let obj = try? JSONSerialization.jsonObject(with: line) as? [String: Any],
                   match(obj) {
                    answer = obj
                    done.signal()
                    return
                }
            }
        }
        guard (try? p.run()) != nil else {
            output.fileHandleForReading.readabilityHandler = nil
            return nil
        }
        for req in requests {
            guard let line = try? JSONSerialization.data(withJSONObject: req) else { continue }
            input.fileHandleForWriting.write(line + Data([0x0A]))
        }
        // stdin stays open: closing it would make the server exit before replying.
        _ = done.wait(timeout: .now() + timeout)
        output.fileHandleForReading.readabilityHandler = nil
        try? input.fileHandleForWriting.close()
        if p.isRunning { p.terminate() }
        lock.lock()
        defer { lock.unlock() }
        return answer
    }
}
