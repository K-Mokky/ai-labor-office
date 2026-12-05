import SwiftUI
import AppKit
import WidgetKit
import UniformTypeIdentifiers

// 메뉴바 클릭 시 열리는 팝오버.
// 연결이 없으면 온보딩, 있으면 요약·모델·기여 그래프·설정이다.
// 위젯 설정을 저장하면 WidgetKit 타임라인을 다시 읽게 한다.
/// Persists per-widget settings and pokes WidgetKit when they change.
final class WidgetSettingsStore: ObservableObject {
    @Published var configs: WidgetConfigs = SnapshotIO.loadWidgetConfigs() {
        didSet {
            SnapshotIO.saveWidgetConfigs(configs)
            WidgetCenter.shared.reloadAllTimelines()
        }
    }
}

struct PopoverView: View {
    @ObservedObject var store: UsageStore
    @ObservedObject var updater: Updater
    var connectionID: String? = nil          // nil → onboarding (no connections yet)
    @AppStorage("menuBarUnit") private var unitKey = "percent"
    @AppStorage("autoUpdate") private var autoUpdate = false
    @State private var launchAtLogin = LoginItem.isEnabled
    @State private var showSettings = false
    @StateObject private var widgetSettings = WidgetSettingsStore()
    @ObservedObject private var claudeLogin = ClaudeLogin.shared
    @State private var photoVersion = 0   // bumps to reload the custom photo preview

    private var unit: UnitKind { UnitKind(rawValue: unitKey) ?? .percent }

    private var connection: AIConnection? {
        store.connections.first { $0.id == connectionID } ?? store.connections.first
    }
    private var snapshot: UsageSnapshot? {
        connection.flatMap { store.snapshots[$0.id] }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            header
            Divider()
            ScrollView {
                VStack(alignment: .leading, spacing: 14) {
                    updateBanner
                    if connection == nil {
                        onboarding
                        connectSection
                    } else {
                        summaryCards
                        modelSection
                        heatmapSection
                        if showSettings {
                            settingsSection
                            widgetSection
                            connectSection
                        }
                    }
                    footer
                }
                .padding(14)
            }
        }
        .frame(width: 384)
        .frame(maxHeight: 680)
        .onAppear { claudeLogin.onSuccess = { [store] in store.refresh() } }
    }

    // MARK: Update banner

    @ViewBuilder private var updateBanner: some View {
        switch updater.phase {
        case .available(let r):
            HStack(spacing: 8) {
                Image(systemName: "sparkles").foregroundStyle(.tint)
                VStack(alignment: .leading, spacing: 1) {
                    Text("새 버전 \(r.tag) 사용 가능").font(.caption.bold())
                    Text("현재 v\(Updater.currentVersionText)")
                        .font(.caption2).foregroundStyle(.secondary)
                }
                Spacer()
                Button("업데이트") { updater.install(r) }.font(.caption)
            }
            .padding(10)
            .background(RoundedRectangle(cornerRadius: 10).fill(.tint.opacity(0.12)))
        case .downloading(let r):
            HStack(spacing: 8) {
                ProgressView().controlSize(.small)
                Text("\(r.tag) 다운로드 중…").font(.caption)
            }
            .padding(10)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(RoundedRectangle(cornerRadius: 10).fill(.tint.opacity(0.12)))
        case .installing(let r):
            HStack(spacing: 8) {
                ProgressView().controlSize(.small)
                Text("\(r.tag) 설치 중 — 곧 재시작됩니다").font(.caption)
            }
            .padding(10)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(RoundedRectangle(cornerRadius: 10).fill(.tint.opacity(0.12)))
        case .failed(let msg):
            HStack(alignment: .top, spacing: 8) {
                Image(systemName: "exclamationmark.triangle").foregroundStyle(.orange)
                Text(msg).font(.caption2).foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
                Spacer()
                Button("재시도") { updater.check() }.font(.caption)
            }
            .padding(10)
            .background(RoundedRectangle(cornerRadius: 10).fill(.quaternary.opacity(0.5)))
        default:
            EmptyView()
        }
    }

    /// The settings row answers the 업데이트 확인 click in place: the banner at
    /// the top of the scroll view is out of sight while settings are open, so
    /// a found release used to look like the button did nothing.
    private var updateRow: some View {
        VStack(alignment: .leading, spacing: 4) {
            HStack {
                Text("버전 v\(Updater.currentVersionText)")
                    .font(.caption).foregroundStyle(.secondary)
                Spacer()
                switch updater.phase {
                case .checking:
                    ProgressView().controlSize(.small)
                    Text("확인 중…").font(.caption2).foregroundStyle(.secondary)
                case .available(let r):
                    Text("새 버전 \(r.tag)").font(.caption2.bold()).foregroundStyle(.tint)
                    Button("업데이트") { updater.install(r) }.font(.caption)
                case .downloading(let r):
                    ProgressView().controlSize(.small)
                    Text("\(r.tag) 다운로드 중…").font(.caption2).foregroundStyle(.secondary)
                case .installing(let r):
                    ProgressView().controlSize(.small)
                    Text("\(r.tag) 설치 중…").font(.caption2).foregroundStyle(.secondary)
                case .upToDate:
                    Text("최신 버전").font(.caption2).foregroundStyle(.secondary)
                    Button("업데이트 확인") { updater.check() }.font(.caption)
                default:
                    Button("업데이트 확인") { updater.check() }.font(.caption)
                }
            }
            if case .failed(let msg) = updater.phase {
                Text(msg).font(.caption2).foregroundStyle(.orange)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
    }

    // MARK: Header

    private var header: some View {
        HStack(spacing: 8) {
            if let c = connection {
                Circle().fill(c.color).frame(width: 9, height: 9)
                Text("AI 노동청 · \(c.name)").font(.headline)
            } else {
                Text("AI 노동청").font(.headline)
            }
            Spacer()
            if let t = store.lastRefresh {
                Text(t, style: .time).font(.caption2).foregroundStyle(.secondary)
            }
            if connection != nil {
                Button {
                    NotificationCenter.default.post(
                        name: .openLifetimeStats,
                        object: nil,
                        userInfo: ["connectionID": connectionID as Any])
                } label: {
                    Image(systemName: "chart.bar.doc.horizontal")
                }
                .buttonStyle(.borderless)
                .help("전체 통계")
                Button {
                    withAnimation { showSettings.toggle() }
                } label: {
                    Image(systemName: showSettings ? "gearshape.fill" : "gearshape")
                }
                .buttonStyle(.borderless)
                .help("설정")
            }
            Button {
                store.refresh()
            } label: {
                Image(systemName: "arrow.clockwise")
            }
            .buttonStyle(.borderless)
            .help("새로고침")
            Button {
                NSApplication.shared.terminate(nil)
            } label: {
                Image(systemName: "power")
            }
            .buttonStyle(.borderless)
            .help("종료")
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 10)
    }

    // MARK: Onboarding (no connections yet)

    private var onboarding: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text("내 AI가 노동착취를 얼마나 당했는지 확인할 수 있는 앱")
                .font(.callout)
            Text("아래에서 사용량을 집계할 AI를 연결하세요. 연결한 AI마다 메뉴바에 아이콘이 하나씩 생깁니다.")
                .font(.caption).foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
        }
    }
    private var lifetimeSub: String? {
        guard let s = snapshot else { return nil }
        var parts = ["\(s.totalMessages)개 메시지"]
        if let range = s.historyRange {
            parts.append("\(fmtDayKey(range.first))–\(fmtDayKey(range.last))")
        }
        return parts.joined(separator: " · ")
    }


    // MARK: Summary cards

    private var summaryCards: some View {
        let s = snapshot
        let tint = connection?.color ?? .accentColor
        return VStack(spacing: 8) {
            VStack(alignment: .leading, spacing: 4) {
                HStack(spacing: 8) {
                    TokenCard(title: "오늘", tokens: s?.todayTokens, cost: s?.todayCost)
                    TokenCard(title: "이번 달", tokens: s?.monthTokens, cost: s?.monthCost)
                    TokenCard(title: "전체 기간", tokens: s?.totalTokens, cost: s?.totalCost)
                }
                if let lifetimeSub {
                    Text("전체 기간 · \(lifetimeSub)").font(.caption2).foregroundStyle(.tertiary)
                }
            }
            HStack(alignment: .top, spacing: 8) {
                if connection?.source == .grok {
                    // Grok has no 5h session quota; its session slot instead
                    // breaks the weekly credits down by product (Build/Chat/Imagine).
                    grokProductCard(tint: tint)
                    grokWeekCard(snapshot: s, tint: tint)
                } else if connection?.source == .cursor {
                    StatCard(title: "세션 사용량", cost: s?.sessionCost, tokens: s?.sessionTokens,
                             sub: sessionSub, fraction: s.flatMap { $0.fraction(for: .session) },
                             tint: tint)
                    cursorMonthCard(snapshot: s, tint: tint)
                } else {
                    StatCard(title: "세션 사용량", cost: s?.sessionCost, tokens: s?.sessionTokens,
                             sub: sessionSub, fraction: s.flatMap { $0.fraction(for: .session) },
                             tint: tint)
                    StatCard(title: "주간 사용량", cost: s?.weekCost, tokens: s?.weekTokens,
                             sub: weekSub,
                             fraction: weekFraction,
                             tint: tint)
                }
            }
            if let issue = limitIssue {
                VStack(alignment: .leading, spacing: 6) {
                    HStack(alignment: .top, spacing: 6) {
                        Image(systemName: "exclamationmark.triangle.fill").foregroundStyle(.orange)
                        Text(issue).font(.caption2).foregroundStyle(.secondary)
                            .fixedSize(horizontal: false, vertical: true)
                        Spacer(minLength: 0)
                    }
                    if connection?.source == .claude { ClaudeLoginControls(login: claudeLogin) }
                }
                .padding(8)
                .background(RoundedRectangle(cornerRadius: 8).fill(.orange.opacity(0.1)))
            } else if connection?.source == .claude, claudeLogin.phase != .idle {
                ClaudeLoginControls(login: claudeLogin)
            }
        }
    }

    /// Why this AI's official quota is missing or stale, with the fix.
    private var limitIssue: String? {
        connection.flatMap { store.limitIssues[$0.source] }
    }

    /// Grok's weekly percent comes only from its real quota window — never the
    /// local-history fallback, which would misleadingly read ~100%.
    private var weekFraction: Double? {
        guard let s = snapshot else { return nil }
        if connection?.source == .grok || connection?.source == .cursor {
            return s.limitWindow("7d")?.usedFraction
        }
        return s.fraction(for: .week)
    }

    /// Prefers the provider's real 5h quota; falls back to the locally derived block.
    private var sessionSub: String? {
        guard let s = snapshot else { return nil }
        if let w = s.limitWindow("5h") {
            return "\(w.label) · \(resetText(w.resetsAt))\(staleSuffix(w))"
        }
        guard let end = s.sessionEnd, end > Date() else { return "활성 세션 없음" }
        return "종료까지 \(fmtRemaining(end))"
    }

    private var weekSub: String? {
        guard let s = snapshot else { return nil }
        if let w = s.limitWindow("7d") {
            return "\(w.label) · \(resetText(w.resetsAt))\(staleSuffix(w))"
        }
        return "최근 7일 · 역대 최고 대비"
    }

    /// SuperGrok weekly credits are a percent meter, not dollars. Showing the
    /// local API-price estimate as the big number next to that ring made 10%
    /// look like $0.11.
    private func grokWeekCard(snapshot s: UsageSnapshot?, tint: Color) -> some View {
        let fraction = s?.limitWindow("7d")?.usedFraction
        return HStack(alignment: .center, spacing: 8) {
            VStack(alignment: .leading, spacing: 3) {
                Text("주간 한도").font(.caption).foregroundStyle(.secondary)
                Text(fraction.map(fmtPercent) ?? "—")
                    .font(.title3.bold()).monospacedDigit()
                HStack(spacing: 4) {
                    if let tokens = s?.weekTokens {
                        Text("\(fmtTokens(tokens)) tok")
                            .font(.caption2).foregroundStyle(.secondary)
                    }
                    if let sub = grokWeekSub {
                        Text("· \(sub)").font(.caption2).foregroundStyle(.tertiary)
                    }
                }
                if let cost = s?.weekCost, cost > 0 {
                    Text("로컬 추정 \(fmtCost(cost)) · SuperGrok 크레딧과 별개")
                        .font(.caption2).foregroundStyle(.tertiary)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            if let fraction {
                Spacer(minLength: 0)
                RingGauge(fraction: fraction, size: 34, lineWidth: 3.5,
                          tint: tint, showLabel: true)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(10)
        .background(RoundedRectangle(cornerRadius: 10).fill(.quaternary.opacity(0.5)))
    }

    /// Cursor's included-usage meter is a percent of the monthly allotment,
    /// not dollars. The local API-price estimate stays a footnote.
    private func cursorMonthCard(snapshot s: UsageSnapshot?, tint: Color) -> some View {
        let fraction = s?.limitWindow("7d")?.usedFraction
        return HStack(alignment: .center, spacing: 8) {
            VStack(alignment: .leading, spacing: 3) {
                Text("월간 한도").font(.caption).foregroundStyle(.secondary)
                Text(fraction.map(fmtPercent) ?? "—")
                    .font(.title3.bold()).monospacedDigit()
                HStack(spacing: 4) {
                    if let tokens = s?.weekTokens {
                        Text("\(fmtTokens(tokens)) tok")
                            .font(.caption2).foregroundStyle(.secondary)
                    }
                    if let sub = cursorMonthSub {
                        Text("· \(sub)").font(.caption2).foregroundStyle(.tertiary)
                    }
                }
                if let cost = s?.weekCost, cost > 0 {
                    Text("로컬 추정 \(fmtCost(cost)) · Cursor 한도와 별개")
                        .font(.caption2).foregroundStyle(.tertiary)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            if let fraction {
                Spacer(minLength: 0)
                RingGauge(fraction: fraction, size: 34, lineWidth: 3.5,
                          tint: tint, showLabel: true)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(10)
        .background(RoundedRectangle(cornerRadius: 10).fill(.quaternary.opacity(0.5)))
    }

    private var cursorMonthSub: String? {
        guard let s = snapshot else { return nil }
        if let w = s.limitWindow("7d") {
            return "\(resetText(w.resetsAt))\(staleSuffix(w))"
        }
        return "한도를 읽지 못했어요"
    }

    private var grokWeekSub: String? {
        guard let s = snapshot else { return nil }
        if let w = s.limitWindow("7d") {
            return "\(resetText(w.resetsAt))\(staleSuffix(w))"
        }
        return "한도를 읽지 못했어요"
    }

    /// " · N시간 전 기준" when the window came from a stale cached report.
    private func staleSuffix(_ w: LimitWindow) -> String {
        guard let asOf = w.asOf, Date().timeIntervalSince(asOf) > 15 * 60 else { return "" }
        return " · \(fmtAgo(asOf)) 기준"
    }

    private func resetText(_ date: Date?) -> String {
        guard let date, date > Date() else { return "곧 초기화" }
        return "\(fmtRemaining(date)) 후 초기화"
    }

    // MARK: Grok weekly per-product usage (fills the session slot for Grok)

    /// Grok has no 5h session quota, so the session card is replaced with the
    /// weekly SuperGrok credits broken down by product as horizontal bars.
    private func grokProductCard(tint: Color) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Text("제품별 주간 사용").font(.caption).foregroundStyle(.secondary)
            if let products = store.grokBilling?.products, !products.isEmpty {
                ForEach(products) { p in
                    HStack(spacing: 6) {
                        Text(prettyGrokProduct(p.name))
                            .font(.caption2).lineLimit(1)
                            .frame(width: 54, alignment: .leading)
                        GeometryReader { geo in
                            ZStack(alignment: .leading) {
                                Capsule().fill(.quaternary)
                                Capsule().fill(tint)
                                    .frame(width: Swift.max(3, geo.size.width * barFraction(p.percent)))
                            }
                        }
                        .frame(height: 5)
                        Text(p.percent.map { fmtPercent($0 / 100) } ?? "—")
                            .font(.caption2).monospacedDigit().foregroundStyle(.secondary)
                            .frame(width: 30, alignment: .trailing)
                    }
                }
            } else {
                Text("주간 크레딧을 읽지 못했어요.")
                    .font(.caption2).foregroundStyle(.tertiary)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .padding(10)
        .background(RoundedRectangle(cornerRadius: 10).fill(.quaternary.opacity(0.5)))
    }

    /// 0…1 bar length for a product's weekly usage percent (0…100).
    private func barFraction(_ percent: Double?) -> Double {
        Swift.min(Swift.max((percent ?? 0) / 100, 0), 1)
    }

    private func prettyGrokProduct(_ raw: String) -> String {
        switch raw {
        case "GrokBuild": return "Build"
        case "GrokChat": return "Chat"
        case "GrokImagine": return "Imagine"
        default: return raw
        }
    }

    // MARK: Models

    private var modelSection: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text("모델별 사용량").font(.subheadline.bold())
            if let models = snapshot?.models, !models.isEmpty {
                let maxCost = models.map(\.cost).max() ?? 1
                let maxTok = models.map(\.tokens).max() ?? 1
                ForEach(models) { m in
                    ModelRow(model: m, fraction: unit != .tokens
                             ? m.cost / Swift.max(maxCost, 0.0001)
                             : Double(m.tokens) / Double(Swift.max(maxTok, 1)),
                             unit: unit)
                }
            } else {
                Text("데이터 없음").font(.caption).foregroundStyle(.secondary)
            }
        }
        .padding(12)
        .background(RoundedRectangle(cornerRadius: 10).fill(.quaternary.opacity(0.5)))
    }

    // MARK: Heatmap

    private var heatmapSection: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                Text("기여 그래프").font(.subheadline.bold())
                Spacer()
                Text(unit == .tokens ? "일일 토큰 기준" : "일일 비용 기준")
                    .font(.caption2).foregroundStyle(.secondary)
            }
            HeatmapView(dayMap: snapshot?.dayMap ?? [:],
                        weeks: min(snapshot?.historyWeeks ?? 24, 24),
                        cellSize: 10.5, spacing: 3,
                        unit: unit == .tokens ? .tokens : .cost)
            Button("기록된 전체 기간 통계 열기") {
                NotificationCenter.default.post(
                    name: .openLifetimeStats,
                    object: nil,
                    userInfo: ["connectionID": connectionID as Any])
            }
            .font(.caption)
            .buttonStyle(.borderless)
        }
        .padding(12)
        .background(RoundedRectangle(cornerRadius: 10).fill(.quaternary.opacity(0.5)))
    }

    // MARK: Icon settings (per connection)

    private var metricBinding: Binding<String> {
        Binding(get: { connection?.metricKey ?? "session" },
                set: { key in
                    guard var c = connection else { return }
                    c.metricKey = key
                    store.updateConnection(c)
                })
    }

    private var colorBinding: Binding<Color> {
        Binding(get: { connection?.color ?? AIConnection.defaultColor },
                set: { color in
                    guard var c = connection else { return }
                    c.colorHex = color.hexRGB
                    store.updateConnection(c)
                })
    }

    private var iconBinding: Binding<String> {
        Binding(get: { connection?.iconKey ?? IconStyle.app.rawValue },
                set: { key in
                    guard var c = connection else { return }
                    c.iconKey = key
                    store.updateConnection(c)
                })
    }

    /// Provider kind the `.auto` icon style resolves to for this connection.
    private var iconPreviewProvider: ProviderKind {
        guard let c = connection else { return .generic }
        let kind = snapshot?.providerKind ?? .generic
        return kind == .generic ? c.source.providerKind : kind
    }

    private func pickPhoto() {
        guard let c = connection else { return }
        let panel = NSOpenPanel()
        panel.allowedContentTypes = [.image]
        panel.allowsMultipleSelection = false
        panel.canChooseDirectories = false
        panel.prompt = "선택"
        NSApp.activate(ignoringOtherApps: true)
        guard panel.runModal() == .OK, let url = panel.url,
              let img = NSImage(contentsOf: url) else { return }
        IconStore.save(img, for: c.id)
        photoVersion &+= 1
        store.iconChanged()   // re-render the menu bar label with the new photo
    }

    private func removePhoto() {
        guard let c = connection else { return }
        IconStore.remove(c.id)
        photoVersion &+= 1
        store.iconChanged()
    }

    private var settingsSection: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text("아이콘 설정").font(.subheadline.bold())
            Picker("채움 기준", selection: metricBinding) {
                Text("세션 사용량").tag("session")
                Text("오늘 사용량").tag("today")
                Text("주간 사용량").tag("week")
            }
            .pickerStyle(.segmented)
            HStack(spacing: 10) {
                Picker("아이콘 모양", selection: iconBinding) {
                    ForEach(IconStyle.allCases) { s in
                        Text(s.title).tag(s.rawValue)
                    }
                }
                .pickerStyle(.menu)
                .font(.caption)
                MenuBarGlyph(style: connection?.icon ?? .app,
                             provider: iconPreviewProvider,
                             size: 16,
                             color: connection?.color ?? AIConnection.defaultColor,
                             image: connection?.icon == .photo
                                 ? IconStore.load(connection?.id ?? "") : nil)
                    .id(photoVersion)
            }
            if connection?.icon == .photo {
                HStack(spacing: 8) {
                    Button(IconStore.exists(connection?.id ?? "") ? "사진 변경…" : "사진 선택…") { pickPhoto() }
                        .font(.caption)
                    if IconStore.exists(connection?.id ?? "") {
                        Button("제거") { removePhoto() }
                            .font(.caption).foregroundStyle(.red).buttonStyle(.borderless)
                    }
                    Spacer()
                }
                Text("고른 사진이 메뉴바 아이콘이 돼요. 사용량이 낮으면 흐리게, 높을수록 또렷하게(0%→100%) 표시돼요.")
                    .font(.caption2).foregroundStyle(.tertiary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            ColorPicker("아이콘 색", selection: colorBinding, supportsOpacity: false)
                .font(.caption)
            Picker("단위 (모델별·히트맵 표시)", selection: $unitKey) {
                ForEach(UnitKind.allCases, id: \.rawValue) { u in
                    Text(u.title).tag(u.rawValue)
                }
            }
            .pickerStyle(.menu)
            .font(.caption)
            Divider()
            updateRow
            Toggle("컴퓨터를 켤 때 자동으로 실행", isOn: $launchAtLogin)
                .font(.caption)
                .onChange(of: launchAtLogin) { _, on in
                    let applied = LoginItem.setEnabled(on)
                    if applied != on { launchAtLogin = applied }   // system refused
                }
            Toggle("새 버전이 있으면 자동으로 설치", isOn: $autoUpdate)
                .font(.caption)
            Text("메뉴바 아이콘은 채움 기준 지표의 사용률만큼 아래에서 위로 채워집니다. 세션·주간은 각 AI의 공식 앱·CLI 로그인으로 읽은 한도 기준입니다(100% = 한도 소진) — Claude는 5시간·7일, GPT는 5시간·주간, Gemini는 가장 많이 쓴 모델의 할당량, Grok은 주간 크레딧, Cursor는 결제 주기 사용량. 한도를 읽지 못하면 역대 최대 기록 대비로 표시하고, 오늘은 항상 최고 일간 대비입니다.")
                .font(.caption2).foregroundStyle(.tertiary)
                .fixedSize(horizontal: false, vertical: true)
        }
        .padding(12)
        .onAppear { launchAtLogin = LoginItem.isEnabled }   // may have changed in System Settings
        .background(RoundedRectangle(cornerRadius: 10).fill(.quaternary.opacity(0.5)))
    }

    // MARK: Widget settings

    private var widgetSection: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text("위젯 설정").font(.subheadline.bold())
            widgetRow("기여 그래프", kind: "contribution")
            widgetRow("요약", kind: "summary")
            widgetRow("모델별", kind: "models")
            widgetRow("세션", kind: "session")
            Text("위젯마다 어떤 AI의 데이터를 어떤 단위로 보여줄지 고릅니다. 변경 즉시 위젯에 반영됩니다.")
                .font(.caption2).foregroundStyle(.tertiary)
                .fixedSize(horizontal: false, vertical: true)
        }
        .padding(12)
        .background(RoundedRectangle(cornerRadius: 10).fill(.quaternary.opacity(0.5)))
    }

    private func widgetRow(_ title: String, kind: String) -> some View {
        let sourceBinding = Binding<String>(
            get: { widgetSettings.configs.config(for: kind).source },
            set: { v in
                var c = widgetSettings.configs.config(for: kind)
                c.source = v
                widgetSettings.configs.set(c, for: kind)
            })
        let unitBinding = Binding<String>(
            get: { widgetSettings.configs.config(for: kind).unit },
            set: { v in
                var c = widgetSettings.configs.config(for: kind)
                c.unit = v
                widgetSettings.configs.set(c, for: kind)
            })
        return HStack(spacing: 6) {
            Text(title).font(.caption).frame(width: 72, alignment: .leading)
            Picker("", selection: sourceBinding) {
                Text("전체 합산").tag("all")
                ForEach(store.connections) { c in
                    Text(c.name).tag(c.source.rawValue)
                }
            }
            .labelsHidden()
            .controlSize(.small)
            Picker("", selection: unitBinding) {
                Text("비용($)").tag("cost")
                Text("토큰").tag("tokens")
            }
            .labelsHidden()
            .controlSize(.small)
            .frame(width: 92)
        }
    }

    // MARK: Connections

    private var connectSection: some View {
        let unconnected = SourceKind.allCases.filter { s in
            !store.connections.contains { $0.source == s }
        }
        return VStack(alignment: .leading, spacing: 10) {
            Text("AI 연결").font(.subheadline.bold())
            ForEach(store.connections) { c in
                HStack(spacing: 8) {
                    Circle().fill(c.color).frame(width: 9, height: 9)
                    VStack(alignment: .leading, spacing: 1) {
                        Text(c.name).font(.caption.bold())
                        Text(c.source.detail).font(.caption2).foregroundStyle(.tertiary)
                    }
                    Spacer()
                    if c.id == connection?.id {
                        Text("현재 보는 중").font(.caption2).foregroundStyle(.secondary)
                    }
                    Button("해제") { store.removeConnection(id: c.id) }
                        .buttonStyle(.borderless)
                        .font(.caption)
                        .foregroundStyle(.red)
                }
            }
            ForEach(unconnected) { source in
                ConnectRow(source: source, store: store)
            }
            Text("연결한 AI마다 메뉴바에 아이콘이 하나씩 생기고, 아이콘을 클릭하면 해당 AI의 통계와 설정이 열립니다.")
                .font(.caption2).foregroundStyle(.tertiary)
                .fixedSize(horizontal: false, vertical: true)
        }
        .padding(12)
        .background(RoundedRectangle(cornerRadius: 10).fill(.quaternary.opacity(0.5)))
    }

    // MARK: Footer

    private var footer: some View {
        VStack(alignment: .leading, spacing: 4) {
            if let err = store.lastError {
                Text(err).font(.caption2).foregroundStyle(.red)
            }
            Text("위젯: 데스크탑 우클릭 → '위젯 편집' 또는 알림 센터에서 'AI 노동청' 위젯을 추가하세요.")
                .font(.caption2)
                .foregroundStyle(.secondary)
            Text("Made by KMokky")
                .font(.caption2)
                .foregroundStyle(.secondary)
                .opacity(0.45)
                .frame(maxWidth: .infinity, alignment: .center)
                .padding(.top, 6)
        }
    }
}

/// Row offering an unconnected source; the color picked here becomes the
/// connection's menu bar icon color (mint by default).
private struct ConnectRow: View {
    let source: SourceKind
    let store: UsageStore
    @State private var color: Color = AIConnection.defaultColor

    var body: some View {
        HStack(spacing: 8) {
            VStack(alignment: .leading, spacing: 1) {
                Text(source.defaultName).font(.caption.bold())
                Text(source.detail).font(.caption2).foregroundStyle(.tertiary)
            }
            Spacer()
            if source.isAvailable {
                ColorPicker("", selection: $color, supportsOpacity: false)
                    .labelsHidden()
                    .help("메뉴바 아이콘 색")
                Button("연결") { store.addConnection(source: source, color: color) }
                    .font(.caption)
            } else {
                Text("감지되지 않음").font(.caption2).foregroundStyle(.secondary)
            }
        }
    }
}

// MARK: - Components

/// Login button for the Claude Code CLI login, with the paste-code fallback.
struct ClaudeLoginControls: View {
    @ObservedObject var login: ClaudeLogin
    @State private var code = ""

    var body: some View {
        switch login.phase {
        case .idle, .failed:
            VStack(alignment: .leading, spacing: 4) {
                if case .failed(let msg) = login.phase {
                    Text(msg).font(.caption2).foregroundStyle(.red)
                        .fixedSize(horizontal: false, vertical: true)
                }
                Button("Claude 로그인") { login.start() }.font(.caption)
            }
        case .waiting(let manualURL):
            VStack(alignment: .leading, spacing: 6) {
                HStack(spacing: 6) {
                    ProgressView().controlSize(.small)
                    Text("브라우저에서 로그인을 마치면 자동으로 연결돼요.").font(.caption2)
                    Spacer(minLength: 0)
                    Button("취소") { login.cancel() }.font(.caption)
                }
                if let manualURL {
                    HStack(spacing: 6) {
                        Text("브라우저가 안 열렸거나 코드가 보이면").font(.caption2).foregroundStyle(.secondary)
                        Link("로그인 페이지 열기", destination: manualURL).font(.caption2)
                    }
                    HStack(spacing: 6) {
                        TextField("코드 붙여넣기", text: $code)
                            .textFieldStyle(.roundedBorder).font(.caption)
                            .onSubmit { send() }
                        Button("확인") { send() }.font(.caption)
                            .disabled(code.trimmingCharacters(in: .whitespaces).isEmpty)
                    }
                }
            }
        case .succeeded:
            Label("Claude에 로그인했어요. 한도를 다시 읽는 중이에요.", systemImage: "checkmark.circle.fill")
                .font(.caption2).foregroundStyle(.green)
        }
    }

    private func send() {
        login.submit(code: code)
        code = ""
    }
}

/// Token usage for one period: tokens first, the API-price estimate under it.
private struct TokenCard: View {
    let title: String
    let tokens: Int?
    let cost: Double?

    var body: some View {
        VStack(alignment: .leading, spacing: 3) {
            Text(title).font(.caption).foregroundStyle(.secondary)
            Text("\(tokens.map(fmtTokens) ?? "—") tok")
                .font(.title3.bold()).monospacedDigit()
                .lineLimit(1).minimumScaleFactor(0.7)
            Text(cost.map(fmtCost) ?? "—")
                .font(.caption2).monospacedDigit().foregroundStyle(.secondary)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(10)
        .background(RoundedRectangle(cornerRadius: 10).fill(.quaternary.opacity(0.5)))
    }
}

private struct StatCard: View {
    let title: String
    let cost: Double?
    let tokens: Int?
    let sub: String?
    var fraction: Double? = nil
    var tint: Color = .accentColor

    var body: some View {
        HStack(alignment: .center, spacing: 8) {
            VStack(alignment: .leading, spacing: 3) {
                Text(title).font(.caption).foregroundStyle(.secondary)
                Text(cost.map(fmtCost) ?? "—")
                    .font(.title3.bold()).monospacedDigit()
                HStack(spacing: 4) {
                    Text("\(tokens.map(fmtTokens) ?? "—") tok")
                        .font(.caption2).foregroundStyle(.secondary)
                    if let sub {
                        Text("· \(sub)").font(.caption2).foregroundStyle(.tertiary)
                    }
                }
            }
            if let fraction {
                Spacer(minLength: 0)
                RingGauge(fraction: fraction, size: 34, lineWidth: 3.5,
                          tint: tint, showLabel: true)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(10)
        .background(RoundedRectangle(cornerRadius: 10).fill(.quaternary.opacity(0.5)))
    }
}

private struct ModelRow: View {
    let model: ModelUsage
    let fraction: Double
    let unit: UnitKind

    var body: some View {
        VStack(alignment: .leading, spacing: 3) {
            HStack {
                Text(model.name).font(.caption.bold())
                Text(model.id).font(.caption2).foregroundStyle(.tertiary)
                Spacer()
                Text("\(fmtCost(model.cost)) · \(fmtTokens(model.tokens)) tok · \(model.messages)회")
                    .font(.caption2).monospacedDigit().foregroundStyle(.secondary)
            }
            GeometryReader { geo in
                ZStack(alignment: .leading) {
                    Capsule().fill(.quaternary)
                    Capsule().fill(.tint)
                        .frame(width: Swift.max(3, geo.size.width * fraction))
                }
            }
            .frame(height: 5)
        }
    }

}
