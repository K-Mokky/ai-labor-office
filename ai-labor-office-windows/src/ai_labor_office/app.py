"""트레이 앱. 연결한 AI마다 아이콘 하나, 60초마다 갱신.

수집은 백그라운드 스레드에서 한다. UI 갱신은 refreshed 시그널로 메인 스레드에 돌아온다.
로더가 실패해도 트레이는 죽지 않고 last_error에 소스 이름을 남긴다.
로그인 창은 첫 실행에 연결이 없을 때만 연다.
"""

from __future__ import annotations

import threading
from datetime import datetime

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QIcon
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from . import __version__
from .aggregate import aggregate, preferred_for
from .autostart import is_enabled, set_enabled
from .connections import AIConnection, ConnectionStore, IconStore, source_available
from .icons import tray_icon
from .loaders import SQLiteError, load_agent_apps, load_claude, load_codex, load_cursor, load_gemini, load_gjc, load_grok
from .models import SnapshotIO, UsageSnapshot
from .desktop import DesktopWidget, default_widget, normalize_config, source_title
from .oauth_flow import LoginSession
from .probes import AccountTokenStore, fetch_claude_limits, fetch_cursor_billing, fetch_grok_billing
from .updater import check as check_update
from .updater import install as install_update
from .updater import open_release
from .windows import PopoverWindow, StatsWindow


class AppState(QObject):
    refreshed = Signal()
    login_finished = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.connections = ConnectionStore.load()
        self.widget_config = normalize_config(SnapshotIO.load_widget_configs())
        self.snapshots: dict[str, UsageSnapshot] = {}
        self.combined: UsageSnapshot | None = None
        self.grok_billing = None
        self.cursor_billing = None
        self.last_error: str | None = None
        self.last_refresh: datetime | None = None
        self.update_info: dict | None = None
        self.login: LoginSession | None = None
        self.login_error: str | None = None
        self._busy = False
        self._queued = False

    def refresh(self) -> None:
        if self._busy:
            self._queued = True
            return
        self._busy = True
        conns = list(self.connections)
        threading.Thread(target=self._refresh_worker, args=(conns,), daemon=True).start()

    def _refresh_worker(self, conns: list[AIConnection]) -> None:
        # 로더 예외는 그 소스만 건너뛴다. 한 로그가 깨져도 나머지 아이콘은 갱신된다.
        errors: list[str] = []
        by_source: dict[str, list] = {}
        gpt_limits = []
        wanted = {c.source for c in conns}
        loaders = {
            "gjc": ("gjc", load_gjc),
            "claudeCode": ("claude", load_claude),
            "gemini": ("gemini", load_gemini),
            "cursor": ("cursor", load_cursor),
            "grok": ("grok", load_grok),
            "agentApps": ("agent", load_agent_apps),
        }
        for source, (label, loader) in loaders.items():
            if source not in wanted:
                continue
            try:
                by_source[source] = loader()
            except SQLiteError as exc:
                errors.append(f"{label}: {exc}")
            except Exception as exc:  # a broken log must not kill the tray
                errors.append(f"{label}: {exc}")
        if "codex" in wanted:
            try:
                codex = load_codex()
                by_source["codex"] = codex.events
                gpt_limits = codex.limits
            except Exception as exc:
                errors.append(f"codex: {exc}")

        wants_claude = any(c.source in ("claudeCode", "gjc") for c in conns)
        claude_limits = fetch_claude_limits() if wants_claude else []
        grok_billing = fetch_grok_billing() if any(c.source == "grok" for c in conns) else None
        grok_limits = [grok_billing.weekly_window()] if grok_billing else []
        cursor_billing = fetch_cursor_billing() if any(c.source == "cursor" for c in conns) else None
        cursor_limits = [cursor_billing.monthly_window()] if cursor_billing else []
        now = datetime.now().astimezone()
        snaps = {
            c.id: aggregate(
                by_source.get(c.source, []),
                now,
                claude_limits=claude_limits,
                gpt_limits=gpt_limits,
                grok_limits=grok_limits,
                cursor_limits=cursor_limits,
                preferred_provider=preferred_for(c.source),
            )
            for c in conns
        }
        sources = {c.source for c in conns}
        combined = aggregate(
            [event for events in by_source.values() for event in events],
            now,
            claude_limits=claude_limits,
            gpt_limits=gpt_limits,
            grok_limits=grok_limits,
            cursor_limits=cursor_limits,
            preferred_provider=preferred_for(next(iter(sources))) if len(sources) == 1 else None,
        )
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
        self.snapshots = snaps
        self.combined = combined
        self.grok_billing = grok_billing
        self.cursor_billing = cursor_billing
        self.last_error = " / ".join(errors) or None
        self.last_refresh = now
        self._busy = False
        self.refreshed.emit()
        if self._queued:
            self._queued = False
            self.refresh()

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

    def begin_login(self) -> None:
        self.login_error = None
        session = LoginSession()
        self.login = session
        session.start()
        session.open_browser()
        threading.Thread(target=self._wait_login, args=(session,), daemon=True).start()
        self.refreshed.emit()

    def _wait_login(self, session: LoginSession) -> None:
        session.done.wait(timeout=600)
        if session.error:
            self.login_error = session.error
        elif AccountTokenStore.load() is not None:
            self.login = None
            self.refresh()
        self.login_finished.emit()

    def complete_pasted(self, raw: str) -> None:
        if self.login is None:
            self.login_error = "먼저 '브라우저에서 로그인'을 눌러주세요"
            return
        error = self.login.complete_pasted(raw)
        self.login_error = error
        if error is None:
            self.login = None
            self.refresh()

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
        self.login_error = error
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
        self.state.login_finished.connect(self.popover.rebuild)
        self.popover.quit_requested.connect(self.qt.quit)
        self.popover.open_stats.connect(lambda cid, combined: self.stats.show_for(cid or None, combined))
        self.timer = QTimer()
        self.timer.setInterval(60_000)
        self.timer.timeout.connect(self.state.refresh)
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
        refresh.triggered.connect(self.state.refresh)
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
