"""트레이 앱. 연결한 AI마다 아이콘 하나, 60초마다 갱신.
Claude Code가 로그를 쓰는 동안에는 Claude만 5초마다 갱신한다.

수집은 백그라운드 스레드에서 한다. UI 갱신은 refreshed 시그널로 메인 스레드에 돌아온다.
로더가 실패해도 트레이는 죽지 않고 last_error에 소스 이름을 남긴다.
한도는 각 AI의 공식 앱·CLI 로그인으로 읽고, 못 읽은 이유는 limit_issues에 남긴다.
연결 창은 첫 실행에 연결이 없을 때만 연다.
"""

from __future__ import annotations

import threading
import time
from datetime import datetime

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QIcon
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from . import __version__
from .aggregate import aggregate, preferred_for
from .autostart import is_enabled, set_enabled
from .connections import AIConnection, ConnectionStore, IconStore, source_available
from .icons import tray_icon
from .loaders import claude_busy, load_claude, load_gjc, load_codex, load_cursor, load_gemini, load_grok
from .models import SnapshotIO, UsageSnapshot
from .desktop import DesktopWidget, default_widget, normalize_config, source_title
from .probes import (
    ClaudeLogin,
    LimitReport,
    fetch_claude_limits,
    fetch_cursor_billing,
    fetch_gemini_limits,
    fetch_gpt_limits,
    fetch_grok_billing,
)
from .updater import check as check_update
from .updater import install as install_update
from .updater import open_release
from .windows import PopoverWindow, StatsWindow


class AppState(QObject):
    refreshed = Signal()
    # 백그라운드 검사가 메인 스레드에서 Claude 갱신을 시작하게 한다.
    claude_busy_seen = Signal()
    FULL_INTERVAL = 60
    BUSY_INTERVAL = 5
    # Claude Code transcript가 이 안에 쓰였으면 사용 중으로 본다.
    BUSY_WINDOW = 120

    def __init__(self) -> None:
        super().__init__()
        self.connections = ConnectionStore.load()
        self.widget_config = normalize_config(SnapshotIO.load_widget_configs())
        self.snapshots: dict[str, UsageSnapshot] = {}
        self.combined: UsageSnapshot | None = None
        self.grok_billing = None
        self.cursor_billing = None
        self.limit_issues: dict[str, str] = {}
        self.last_error: str | None = None
        self.last_refresh: datetime | None = None
        self.update_info: dict | None = None
        self.update_error: str | None = None
        self.claude_login = ClaudeLogin(self._login_changed)
        self._busy = False
        self._queued = False
        self._queued_only: set[str] | None = None
        self._last_full = 0.0
        self._claude_busy = False
        self._busy_check = False
        # 직전 갱신의 AI별 결과. Claude만 갱신할 때 나머지는 이것을 쓴다.
        self._last_events: dict[str, list] = {}
        self._last_reports: dict[str, LimitReport] = {}
        self._last_errors: dict[str, str] = {}
        self.claude_busy_seen.connect(self._refresh_claude, Qt.ConnectionType.QueuedConnection)

    def tick(self) -> None:
        """5초마다: 60초가 지났으면 전체, 아니면 Claude Code가 쓰는 중일 때만 Claude."""
        if time.monotonic() - self._last_full >= self.FULL_INTERVAL:
            self.refresh()
            return
        if self._busy or self._busy_check or not any(c.source == "claude" for c in self.connections):
            return
        self._busy_check = True

        def check() -> None:
            busy = claude_busy(self.BUSY_WINDOW)
            self._claude_busy = busy
            self._busy_check = False
            if busy:
                self.claude_busy_seen.emit()

        threading.Thread(target=check, daemon=True).start()

    def _refresh_claude(self) -> None:
        self.refresh({"claude"})

    def refresh(self, only: set[str] | None = None) -> None:
        """`only`이 있으면 그 AI만 갱신하고 나머지는 직전 결과를 쓴다."""
        if self._busy:
            if self._queued and self._queued_only is not None and only is not None:
                self._queued_only |= only
            else:
                self._queued_only = None if self._queued else only
            self._queued = True
            return
        self._busy = True
        if only is None:
            self._last_full = time.monotonic()
        conns = list(self.connections)
        threading.Thread(target=self._refresh_worker, args=(conns, only), daemon=True).start()

    def _refresh_worker(self, conns: list[AIConnection], only: set[str] | None) -> None:
        # AI마다 한 갈래: 로컬 기록을 읽고, 같은 앱·CLI 로그인으로 한도를 읽는다.
        # CLI를 띄우는 프로브(codex app-server, claude 갱신)는 몇 초 걸려서 갈래를 병렬로 돌린다.
        # 로더 예외는 그 AI만 건너뛴다. 한 로그가 깨져도 나머지 아이콘은 갱신된다.
        connected = {c.source for c in conns}
        lanes = connected if only is None else only & connected
        kept = connected - lanes
        errors_by: dict[str, str] = {s: e for s, e in self._last_errors.items() if s in kept}
        by_source: dict[str, list] = {s: e for s, e in self._last_events.items() if s in kept}
        reports: dict[str, LimitReport] = {s: r for s, r in self._last_reports.items() if s in kept}
        billing: dict[str, object] = {}
        if "grok" in kept:
            billing["grok"] = self.grok_billing
        if "cursor" in kept:
            billing["cursor"] = self.cursor_billing
        claude_is_busy = self._claude_busy
        lock = threading.Lock()

        def lane(source: str) -> None:
            events: list = []
            report = LimitReport()
            error = None
            try:
                if source == "claude":
                    events = load_claude()
                    report = fetch_claude_limits(claude_is_busy)
                elif source == "gpt":
                    codex = load_codex()
                    events = codex.events
                    report = fetch_gpt_limits(codex.limits)
                elif source == "gemini":
                    events = load_gemini()
                    report = fetch_gemini_limits()
                elif source == "grok":
                    try:
                        events = load_grok()
                    except Exception as exc:  # a broken log must not hide the quota
                        error = f"grok: {exc}"
                    grok, issue = fetch_grok_billing()
                    report = LimitReport([grok.weekly_window()] if grok else [], issue)
                    billing["grok"] = grok
                elif source == "cursor":
                    events = load_cursor()
                    cursor, issue = fetch_cursor_billing()
                    report = LimitReport([cursor.monthly_window()] if cursor else [], issue)
                    billing["cursor"] = cursor
            except Exception as exc:  # a broken log must not kill the tray
                error = f"{source}: {exc}"
            try:  # this AI's replies through GJC, attributed by provider
                events = events + load_gjc(source)
            except Exception as exc:
                error = error or f"gjc: {exc}"
            with lock:
                by_source[source] = events
                reports[source] = report
                if error:
                    errors_by[source] = error

        threads = [threading.Thread(target=lane, args=(s,), daemon=True) for s in lanes]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        errors = list(errors_by.values())

        limits = {source: report.windows for source, report in reports.items()}
        now = datetime.now().astimezone()
        snaps = {
            c.id: aggregate(by_source.get(c.source, []), now, limits=limits,
                            preferred_provider=preferred_for(c.source))
            for c in conns
        }
        sources = {c.source for c in conns}
        combined = aggregate(
            [event for events in by_source.values() for event in events],
            now,
            limits=limits,
            preferred_provider=preferred_for(next(iter(sources))) if len(sources) == 1 else None,
        )
        grok_billing = billing.get("grok")
        cursor_billing = billing.get("cursor")
        payload = {
            "combined": None,
            "sources": {},
            "names": {c.source: c.name for c in conns},
        }
        try:
            SnapshotIO.save(combined)
            SnapshotIO.save_payload(payload)
        except OSError as exc:
            errors.append(f"save: {exc}")
        self._last_events = by_source
        self._last_reports = reports
        self._last_errors = errors_by
        self.snapshots = snaps
        self.combined = combined
        self.grok_billing = grok_billing
        self.cursor_billing = cursor_billing
        self.limit_issues = {source: r.issue for source, r in reports.items() if r.issue}
        self.last_error = " / ".join(errors) or None
        self.last_refresh = now
        self._busy = False
        self.refreshed.emit()
        if self._queued:
            self._queued = False
            only, self._queued_only = self._queued_only, None
            self.refresh(only)

    def add_connection(self, source: str, color: str) -> None:
        if any(c.source == source for c in self.connections):
            return
        if not source_available(source):
            return
        self.connections.append(AIConnection.create(source, color))
        ConnectionStore.save(self.connections)
        self.refresh()

    def remove_connection(self, connection_id: str) -> None:
        self.connections = [c for c in self.connections if c.id != connection_id]
        self.snapshots.pop(connection_id, None)
        ConnectionStore.save(self.connections)
        self.refresh()
    def _save_widgets(self) -> None:
        SnapshotIO.save_widget_configs(self.widget_config)
        self.refreshed.emit()

    def add_widget(self, kind: str, placement: str) -> None:
        widgets = self.widget_config.setdefault("widgets", [])
        spec = default_widget(kind, placement)
        if placement == "menubar":
            spec["locked"] = True
            spec["y"] = 8
        else:
            spec["x"] = 96 + 28 * len(widgets)
            spec["y"] = 96 + 28 * len(widgets)
        widgets.append(spec)
        self._save_widgets()

    def remove_widget(self, widget_id: str) -> None:
        self.widget_config["widgets"] = [
            item for item in self.widget_config.get("widgets", []) if item.get("id") != widget_id
        ]
        self._save_widgets()

    def set_widget_opacity(self, widget_id: str, opacity: float) -> None:
        for item in self.widget_config.get("widgets", []):
            if item.get("id") == widget_id:
                item["opacity"] = float(opacity)
        self._save_widgets()

    def update_widget(self, spec: dict) -> None:
        widgets = self.widget_config.setdefault("widgets", [])
        for index, item in enumerate(widgets):
            if item.get("id") == spec.get("id"):
                widgets[index] = spec
                break
        self._save_widgets()

    def snapshot_for_widget(self, spec: dict) -> UsageSnapshot | None:
        source = spec.get("source") or "all"
        if source == "all":
            return self.combined
        for conn in self.connections:
            if conn.source == source:
                return self.snapshots.get(conn.id)
        return self.combined

    def update_connection(self, conn: AIConnection) -> None:
        for index, current in enumerate(self.connections):
            if current.id == conn.id:
                self.connections[index] = conn
                break
        ConnectionStore.save(self.connections)
        self.refreshed.emit()

    def icon_changed(self) -> None:
        self.refreshed.emit()

    def autostart_enabled(self) -> bool:
        return is_enabled()

    def set_autostart(self, on: bool) -> None:
        set_enabled(on)

    def _login_changed(self) -> None:
        # Called from the login watcher thread; the signal hops back to the UI thread.
        if self.claude_login.state == "succeeded":
            self.refresh()
        self.refreshed.emit()

    def check_updates(self) -> None:
        def work() -> None:
            self.update_info = check_update(__version__)
            self.refreshed.emit()

        threading.Thread(target=work, daemon=True).start()

    def open_update(self) -> None:
        if self.update_info:
            open_release(self.update_info)

    def install_update(self) -> str | None:
        if not self.update_info:
            return "확인할 업데이트가 없습니다"
        error = install_update(self.update_info)
        self.update_error = error
        self.refreshed.emit()
        return error


class TrayApp:
    def __init__(self) -> None:
        self.qt = QApplication.instance() or QApplication([])
        self.qt.setQuitOnLastWindowClosed(False)
        self.qt.setApplicationName("AI 노동청")
        self.state = AppState()
        self.popover = PopoverWindow(self.state)
        self.stats = StatsWindow(self.state)
        self.icons: dict[str, QSystemTrayIcon] = {}
        self.widgets: dict[str, DesktopWidget] = {}
        self.state.refreshed.connect(self._on_refresh)
        self.popover.quit_requested.connect(self.qt.quit)
        self.popover.open_stats.connect(lambda cid, combined: self.stats.show_for(cid or None, combined))
        self.timer = QTimer()
        self.timer.setInterval(AppState.BUSY_INTERVAL * 1000)
        self.timer.timeout.connect(self.state.tick)
        self.timer.start()
        self._sync_icons()
        self._sync_widgets()
        self.state.refresh()
        QTimer.singleShot(4000, self.state.check_updates)
        if not self.state.connections:
            QTimer.singleShot(600, lambda: self.popover.show_for(None))

    def _sync_icons(self) -> None:
        wanted = [c.id for c in self.state.connections] or [""]
        for gone in [key for key in self.icons if key not in wanted]:
            self.icons.pop(gone).hide()
        for connection_id in wanted:
            icon = self.icons.get(connection_id)
            if icon is None:
                icon = QSystemTrayIcon()
                icon.setContextMenu(self._menu(connection_id))
                icon.activated.connect(lambda reason, cid=connection_id: self._activated(cid, reason))
                icon.show()
                self.icons[connection_id] = icon
            self._paint(connection_id, icon)
    def _sync_widgets(self) -> None:
        wanted = {item["id"]: item for item in self.state.widget_config.get("widgets", [])}
        for gone in [key for key in self.widgets if key not in wanted]:
            self.widgets.pop(gone).close()
        for widget_id, spec in wanted.items():
            panel = self.widgets.get(widget_id)
            if panel is None:
                panel = DesktopWidget(spec, self)
                panel.show()
                self.widgets[widget_id] = panel
            else:
                panel.set_spec(spec)
            panel.render(*self.snapshot_for(spec))

    def snapshot_for(self, spec: dict):
        return self.state.snapshot_for_widget(spec), source_title(spec, self.state.connections)

    def persist_widget(self, spec: dict) -> None:
        widgets = self.state.widget_config.setdefault("widgets", [])
        for index, item in enumerate(widgets):
            if item.get("id") == spec.get("id"):
                widgets[index] = dict(spec)
                break
        SnapshotIO.save_widget_configs(self.state.widget_config)

    def widget_menu(self, spec: dict, global_pos) -> None:
        menu = QMenu()
        if spec.get("placement") != "menubar":
            lock = QAction("고정 해제" if spec.get("locked") else "바탕화면에 고정")
            lock.triggered.connect(lambda: self._toggle_lock(dict(spec)))
            menu.addAction(lock)
            for value, label in ((0.55, "투명도 55%"), (0.72, "투명도 72%"), (0.86, "투명도 86%"), (1.0, "투명도 100%")):
                action = QAction(label)
                action.triggered.connect(lambda _=False, v=value, wid=spec["id"]: self.state.set_widget_opacity(wid, v))
                menu.addAction(action)
        remove = QAction("위젯 해제")
        remove.triggered.connect(lambda: self.state.remove_widget(spec["id"]))
        menu.addAction(remove)
        menu.exec(global_pos)

    def _toggle_lock(self, spec: dict) -> None:
        spec["locked"] = not bool(spec.get("locked"))
        self.state.update_widget(spec)

    def _menu(self, connection_id: str) -> QMenu:
        menu = QMenu()
        stats = QAction("전체 통계…")
        stats.triggered.connect(lambda: self.stats.show_for(connection_id or None, False))
        menu.addAction(stats)
        if len(self.state.connections) > 1:
            combined = QAction("연결한 AI 합산 통계…")
            combined.triggered.connect(lambda: self.stats.show_for(None, True))
            menu.addAction(combined)
        menu.addSeparator()
        refresh = QAction("새로고침")
        refresh.triggered.connect(lambda: self.state.refresh())
        menu.addAction(refresh)
        menu.addSeparator()
        desktop = QAction("바탕화면에 요약 고정")
        desktop.triggered.connect(lambda: self.state.add_widget("summary", "desktop"))
        menu.addAction(desktop)
        bar = QAction("메뉴바에 세션 추가")
        bar.triggered.connect(lambda: self.state.add_widget("session", "menubar"))
        menu.addAction(bar)
        quit_action = QAction("종료")
        quit_action.triggered.connect(self.qt.quit)
        menu.addAction(quit_action)
        return menu

    def _paint(self, connection_id: str, icon: QSystemTrayIcon) -> None:
        conn = next((c for c in self.state.connections if c.id == connection_id), None)
        if conn is None:
            pixmap = tray_icon("app", "generic", "00C7BE", None)
            icon.setIcon(QIcon(pixmap))
            icon.setToolTip("AI 노동청 — 클릭해서 AI를 연결하세요")
            return
        snap = self.state.snapshots.get(conn.id)
        provider = snap.provider if snap and snap.provider and snap.provider != "generic" else preferred_for(conn.source)
        fraction = snap.fraction(conn.metric_key) if snap else None
        photo = str(IconStore.path_for(conn.id)) if conn.icon_key == "photo" and IconStore.exists(conn.id) else None
        pixmap = tray_icon(conn.icon_key, provider or "generic", conn.color_hex, fraction, photo)
        icon.setIcon(QIcon(pixmap))
        tip = f"{conn.name} — {conn.metric_key}"
        if fraction is not None:
            tip += f" {fraction * 100:.0f}%"
        icon.setToolTip(tip)

    def _activated(self, connection_id: str, reason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            self.popover.show_for(connection_id or None)

    def _on_refresh(self) -> None:
        self._sync_icons()
        self._sync_widgets()
        if self.popover.isVisible():
            self.popover.rebuild()
        if self.stats.isVisible():
            self.stats.rebuild()

    def run(self) -> int:
        if not QSystemTrayIcon.isSystemTrayAvailable():
            self.popover.show_for(self.state.connections[0].id if self.state.connections else None)
        return self.qt.exec()


def main() -> int:
    import sys

    QApplication.setAttribute(Qt.ApplicationAttribute.AA_UseHighDpiPixmaps, True)
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    tray = TrayApp()
    return tray.run()
