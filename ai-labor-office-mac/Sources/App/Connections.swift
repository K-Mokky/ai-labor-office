import SwiftUI
import AppKit

// 연결할 수 있는 AI와 저장된 연결 목록.
// 연결 하나가 AI 하나다. 사용량과 한도는 그 AI의 공식 앱·CLI가 남긴 기록과 로그인에서만 읽는다.
// 소스 키는 Windows connections.py와 같다. 바꾸면 양쪽 JSON이 어긋난다.
// MARK: - Connectable AIs

/// A supported AI. Usage comes from the provider's own app / CLI on this machine.
enum SourceKind: String, Codable, CaseIterable, Identifiable {
    case claude   // Claude Code CLI / Claude 앱: ~/.claude, Keychain "Claude Code-credentials"
    case gpt      // Codex CLI / Codex 앱: ~/.codex, `codex app-server`
    case gemini   // Antigravity 앱 / Gemini CLI: ~/.gemini
    case grok     // Grok CLI: ~/.grok
    case cursor   // Cursor 앱: state.vscdb + ~/.cursor

    var id: String { rawValue }

    var defaultName: String {
        switch self {
        case .claude: return "Claude"
        case .gpt: return "GPT"
        case .gemini: return "Gemini"
        case .grok: return "Grok"
        case .cursor: return "Cursor"
        }
    }

    /// Flat monthly subscription this AI typically bills against.
    /// API-token estimates on the snapshot are a different meter.
    var subscriptionUSD: Double {
        switch self {
        case .claude: return 200   // Claude Max
        case .gpt: return 200      // ChatGPT Pro
        case .gemini: return 20    // Google AI Pro
        case .grok: return 300     // SuperGrok Heavy
        case .cursor: return 20    // Cursor Pro
        }
    }

    var subscriptionLabel: String {
        switch self {
        case .claude: return "Claude Max"
        case .gpt: return "ChatGPT Pro"
        case .gemini: return "Google AI Pro"
        case .grok: return "SuperGrok Heavy"
        case .cursor: return "Cursor Pro"
        }
    }

    static func uniqueSubscriptions(in sources: [SourceKind]) -> [(label: String, usd: Double)] {
        var seen = Set<SourceKind>()
        return sources.compactMap { s in
            seen.insert(s).inserted ? (s.subscriptionLabel, s.subscriptionUSD) : nil
        }
    }

    /// Which official app / CLI the usage is read from.
    var detail: String {
        switch self {
        case .claude: return "Claude Code CLI · Claude 앱"
        case .gpt: return "Codex CLI · Codex 앱"
        case .gemini: return "Antigravity · Gemini CLI"
        case .grok: return "Grok CLI"
        case .cursor: return "Cursor 앱"
        }
    }

    /// Whether the provider's app or CLI has left anything on this machine.
    var isAvailable: Bool {
        let fm = FileManager.default
        let home = SnapshotIO.realHome
        switch self {
        case .claude:
            return fm.fileExists(atPath: home + "/.claude")
                || fm.fileExists(atPath: home + "/Library/Application Support/Claude")
        case .gpt:
            return fm.fileExists(atPath: home + "/.codex")
        case .gemini:
            return fm.fileExists(atPath: home + "/.gemini")
                || fm.fileExists(atPath: "/Applications/Antigravity.app")
        case .grok:
            return fm.fileExists(atPath: home + "/.grok")
        case .cursor:
            return fm.fileExists(atPath: home + "/.cursor/projects")
                || fm.fileExists(atPath: home
                    + "/Library/Application Support/Cursor/User/globalStorage/state.vscdb")
        }
    }

    var providerKind: ProviderKind {
        switch self {
        case .claude: return .claude
        case .gpt: return .gpt
        case .gemini: return .gemini
        case .grok: return .grok
        case .cursor: return .cursor
        }
    }
}

// MARK: - Menu bar icon style

/// Shape drawn in the menu bar for a connection. `.app` — the AI 노동청
/// starburst splat — is the default; `.auto` follows the detected provider.
enum IconStyle: String, CaseIterable, Identifiable {
    case app, auto, claude, gpt, gemini, cursor, grok, chart, photo

    var id: String { rawValue }

    var title: String {
        switch self {
        case .app: return "앱 아이콘"
        case .auto: return "자동 (프로바이더 감지)"
        case .claude: return "Claude"
        case .gpt: return "GPT"
        case .gemini: return "Gemini"
        case .cursor: return "Cursor"
        case .grok: return "Grok"
        case .chart: return "차트"
        case .photo: return "사진"
        }
    }
}

// MARK: - Connection (one menu bar icon per connection)

struct AIConnection: Codable, Identifiable, Equatable {
    var id: String
    var source: SourceKind
    var name: String
    var colorHex: String     // menu bar icon fill color
    var metricKey: String    // fill basis: "session" | "today" | "week"
    var iconKey: String      // IconStyle rawValue; menu bar glyph shape

    static let defaultColorHex = "00C7BE"   // mint
    static var defaultColor: Color { Color(hex: defaultColorHex) }

    init(id: String, source: SourceKind, name: String, colorHex: String,
         metricKey: String, iconKey: String = IconStyle.app.rawValue) {
        self.id = id
        self.source = source
        self.name = name
        self.colorHex = colorHex
        self.metricKey = metricKey
        self.iconKey = iconKey
    }

    /// v2.5 and earlier persisted connections without `iconKey`; decoding must
    /// not wipe them, so the missing key falls back to the app-icon default.
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decode(String.self, forKey: .id)
        source = try c.decode(SourceKind.self, forKey: .source)
        name = try c.decode(String.self, forKey: .name)
        colorHex = try c.decode(String.self, forKey: .colorHex)
        metricKey = try c.decode(String.self, forKey: .metricKey)
        iconKey = (try? c.decode(String.self, forKey: .iconKey)) ?? IconStyle.app.rawValue
    }

    var color: Color { Color(hex: colorHex) }
    var metric: MetricKind { MetricKind.from(key: metricKey) }
    var icon: IconStyle { IconStyle(rawValue: iconKey) ?? .app }
}

/// Persists connections as JSON in user defaults.
enum ConnectionStore {
    static let key = "aiConnections"

    /// Entries whose source is no longer supported are skipped one by one so
    /// the remaining connections survive.
    static func load() -> [AIConnection] {
        guard let data = UserDefaults.standard.data(forKey: key),
              let entries = try? JSONDecoder().decode([Lenient].self, from: data)
        else { return [] }
        return entries.compactMap(\.connection)
    }

    private struct Lenient: Decodable {
        let connection: AIConnection?
        init(from decoder: Decoder) throws {
            connection = try? AIConnection(from: decoder)
        }
    }

    static func save(_ connections: [AIConnection]) {
        if let data = try? JSONEncoder().encode(connections) {
            UserDefaults.standard.set(data, forKey: key)
        }
    }
}

// MARK: - Color <-> hex

extension Color {
    /// Parses "RRGGBB" (with or without "#"); falls back to mint.
    init(hex: String) {
        var h = hex.trimmingCharacters(in: .whitespaces)
        if h.hasPrefix("#") { h.removeFirst() }
        var v: UInt64 = 0
        guard h.count == 6, Scanner(string: h).scanHexInt64(&v) else {
            self = .mint
            return
        }
        self.init(red: Double((v >> 16) & 0xFF) / 255,
                  green: Double((v >> 8) & 0xFF) / 255,
                  blue: Double(v & 0xFF) / 255)
    }

    var hexRGB: String {
        let ns = NSColor(self).usingColorSpace(.sRGB) ?? .systemMint
        return String(format: "%02X%02X%02X",
                      Int(round(ns.redComponent * 255)),
                      Int(round(ns.greenComponent * 255)),
                      Int(round(ns.blueComponent * 255)))
    }
}

// MARK: - Custom menu bar photos

/// Per-connection custom menu bar images (the `.photo` icon style). Stored as
/// small square PNGs under Application Support, keyed by connection id, so the
/// connection JSON in user defaults stays light.
enum IconStore {
    static var dir: URL {
        SnapshotIO.directory.appendingPathComponent("icons", isDirectory: true)
    }

    private static func url(for id: String) -> URL {
        dir.appendingPathComponent(id + ".png")
    }

    static func exists(_ id: String) -> Bool {
        !id.isEmpty && FileManager.default.fileExists(atPath: url(for: id).path)
    }

    static func load(_ id: String) -> NSImage? {
        guard !id.isEmpty else { return nil }
        return NSImage(contentsOf: url(for: id))
    }

    static func remove(_ id: String) {
        try? FileManager.default.removeItem(at: url(for: id))
    }

    /// Downscales `image` to a menu-bar-sized square PNG (aspect-fill) and saves it.
    @discardableResult
    static func save(_ image: NSImage, for id: String) -> Bool {
        guard !id.isEmpty, let png = squarePNG(image, side: 96) else { return false }
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        return (try? png.write(to: url(for: id), options: .atomic)) != nil
    }

    private static func squarePNG(_ image: NSImage, side: Int) -> Data? {
        guard let rep = NSBitmapImageRep(
            bitmapDataPlanes: nil, pixelsWide: side, pixelsHigh: side,
            bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false,
            colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0) else { return nil }
        rep.size = NSSize(width: side, height: side)
        NSGraphicsContext.saveGraphicsState()
        defer { NSGraphicsContext.restoreGraphicsState() }
        NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)
        // Aspect-fill: cover the square, cropping the overflow.
        let s = image.size
        let scale = Swift.max(CGFloat(side) / Swift.max(s.width, 1),
                              CGFloat(side) / Swift.max(s.height, 1))
        let w = s.width * scale, h = s.height * scale
        image.draw(in: NSRect(x: (CGFloat(side) - w) / 2, y: (CGFloat(side) - h) / 2,
                              width: w, height: h),
                   from: .zero, operation: .copy, fraction: 1)
        return rep.representation(using: .png, properties: [:])
    }
}
