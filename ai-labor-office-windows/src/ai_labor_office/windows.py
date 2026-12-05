"""팝오버와 전체 통계 창.

구성은 Mac PopoverView / LifetimeStatsView와 같다.
요약 카드, 모델 막대, 기여 그래프, 아이콘 설정, 계정 연결, 연결 관리 순이다.
WidgetKit이 없어서 Mac의 위젯 섹션은 없고, 바탕화면·메뉴바 위젯은 desktop.py가 그린다.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QCheckBox,
    QColorDialog,
    QComboBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from . import __version__
from .connections import (
    DEFAULT_COLOR,
    ICON_STYLES,
    METRICS,
    SOURCE_META,
    SOURCES,
    UNITS,
    IconStore,
    SettingsStore,
    source_available,
    unique_subscriptions,
)
from .desktop import KINDS
from .icons import qcolor
from .models import (
    UsageSnapshot,
    fmt_ago,
    fmt_cost,
    fmt_day_key,
    fmt_percent,
    fmt_remaining,
    fmt_tokens,
    local_now,
)
from .theme import CARD, DIM, QSS
from .widgets_ui import Heatmap, RingGauge

GROK_NAMES = {"GrokBuild": "Build", "GrokChat": "Chat", "GrokImagine": "Imagine"}


def _card() -> QFrame:
    frame = QFrame()
    frame.setObjectName("card")
    return frame


def _muted(text: str, dim: bool = False) -> QLabel:
    label = QLabel(text)
    label.setObjectName("dim" if dim else "muted")
    label.setWordWrap(True)
    return label


class PopoverWindow(QWidget):
    changed = Signal()
    quit_requested = Signal()
    open_stats = Signal(str, bool)  # connection id, combined

    def __init__(self, app_state, parent=None) -> None:
        super().__init__(parent)
        self.state = app_state
        self.connection_id: str | None = None
        self._settings_open = False
        self.setWindowTitle("AI 노동청")
        self.setStyleSheet(QSS)
        self.setFixedWidth(420)
        self.setWindowFlag(Qt.WindowType.Tool)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        self.header = QHBoxLayout()
        self.header.setContentsMargins(14, 10, 14, 10)
        self.title = QLabel("AI 노동청")
        self.title.setObjectName("title")
        self.header.addWidget(self.title)
        self.header.addStretch(1)
        self.stamp = QLabel("")
        self.stamp.setObjectName("dim")
        self.header.addWidget(self.stamp)
        self.stats_btn = QPushButton("통계")
        self.stats_btn.clicked.connect(self._open_stats)
        self.gear_btn = QPushButton("설정")
        self.gear_btn.clicked.connect(self._toggle_settings)
        self.refresh_btn = QPushButton("새로고침")
        self.refresh_btn.clicked.connect(lambda: self.state.refresh())
        self.quit_btn = QPushButton("종료")
        self.quit_btn.clicked.connect(self.quit_requested.emit)
        for button in (self.stats_btn, self.gear_btn, self.refresh_btn, self.quit_btn):
            self.header.addWidget(button)
        root.addLayout(self.header)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.body = QWidget()
        self.body_layout = QVBoxLayout(self.body)
        self.body_layout.setContentsMargins(14, 8, 14, 14)
        self.body_layout.setSpacing(12)
        scroll.setWidget(self.body)
        root.addWidget(scroll)
        self.setMinimumHeight(280)
        self.setMaximumHeight(760)

    def show_for(self, connection_id: str | None) -> None:
        self.connection_id = connection_id
        self.rebuild()
        self.show()
        self.raise_()
        self.activateWindow()

    def _connection(self):
        if self.connection_id:
            for conn in self.state.connections:
                if conn.id == self.connection_id:
                    return conn
        return self.state.connections[0] if self.state.connections else None

    def _snapshot(self) -> UsageSnapshot | None:
        conn = self._connection()
        if conn is None:
            return None
        return self.state.snapshots.get(conn.id)

    def _toggle_settings(self) -> None:
        self._settings_open = not self._settings_open
        self.rebuild()

    def _open_stats(self) -> None:
        conn = self._connection()
        self.open_stats.emit(conn.id if conn else "", False)

    def rebuild(self) -> None:
        while self.body_layout.count():
            item = self.body_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        conn = self._connection()
        snap = self._snapshot()
        if conn:
            self.title.setText(f"AI 노동청 · {conn.name}")
            self.stats_btn.show()
            self.gear_btn.show()
        else:
            self.title.setText("AI 노동청")
            self.stats_btn.hide()
            self.gear_btn.hide()
        if self.state.last_refresh:
            self.stamp.setText(self.state.last_refresh.strftime("%H:%M"))
        else:
            self.stamp.setText("")
        if self.state.update_info:
            self.body_layout.addWidget(self._update_banner())
        if conn is None:
            self.body_layout.addWidget(_muted(
                "내 AI가 노동착취를 얼마나 당했는지 확인할 수 있는 앱\n"
                "아래에서 사용량을 집계할 AI를 연결하세요. 연결한 AI마다 트레이 아이콘이 하나씩 생깁니다."
            ))
        else:
            self.body_layout.addWidget(self._summary(conn, snap))
            self.body_layout.addWidget(self._models(snap))
            self.body_layout.addWidget(self._heatmap(snap))
            if self._settings_open:
                self.body_layout.addWidget(self._settings(conn))
                self.body_layout.addWidget(self._widget_section())
        self.body_layout.addWidget(self._connections())
        self.body_layout.addWidget(self._footer())
        self.body_layout.addStretch(1)
        self.adjustSize()

    def _update_banner(self) -> QWidget:
        info = self.state.update_info or {}
        frame = _card()
        row = QHBoxLayout(frame)
        row.setContentsMargins(10, 10, 10, 10)
        row.addWidget(QLabel(f"새 버전 {info.get('tag', '')} 사용 가능"))
        row.addStretch(1)
        button = QPushButton("릴리스 열기")
        install = QPushButton("업데이트")
        install.clicked.connect(lambda: self.state.install_update())
        row.addWidget(install)
        button.clicked.connect(lambda: self.state.open_update())
        row.addWidget(button)
        if self.state.update_error:
            err = QLabel(self.state.update_error)
            err.setStyleSheet("color: #ff453a;")
            err.setWordWrap(True)
            row.addWidget(err)
        return frame

    def _summary(self, conn, snap: UsageSnapshot | None) -> QWidget:
        wrap = QWidget()
        grid = QGridLayout(wrap)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(8)
        sub = None
        if snap:
            parts = [f"{snap.total_messages}개 메시지"]
            if snap.history_range:
                first, last, _days = snap.history_range
                parts.append(f"{fmt_day_key(first)}–{fmt_day_key(last)}")
            sub = " · ".join(parts)
        grid.addWidget(self._token_row(snap, sub), 0, 0, 1, 2)
        tint = qcolor(conn.color_hex)
        if conn.source == "grok":
            grid.addWidget(self._grok_products(tint), 1, 0)
            grid.addWidget(self._quota_card("주간 한도", snap, tint, "SuperGrok 크레딧과 별개",
                                            self._grok_sub(snap)), 1, 1)
        elif conn.source == "cursor":
            grid.addWidget(self._stat("세션 사용량", snap.session_cost if snap else None,
                                      snap.session_tokens if snap else None, self._session_sub(snap),
                                      snap.fraction("session") if snap else None, tint), 1, 0)
            grid.addWidget(self._quota_card("월간 한도", snap, tint, "Cursor 한도와 별개",
                                            self._cursor_sub(snap)), 1, 1)
        else:
            grid.addWidget(self._stat("세션 사용량", snap.session_cost if snap else None,
                                      snap.session_tokens if snap else None, self._session_sub(snap),
                                      snap.fraction("session") if snap else None, tint), 1, 0)
            week_fraction = None
            if snap:
                if conn.source in ("grok", "cursor"):
                    window = snap.limit_window("7d")
                    week_fraction = window.used_fraction if window else None
                else:
                    week_fraction = snap.fraction("week")
            grid.addWidget(self._stat("주간 사용량", snap.week_cost if snap else None,
                                      snap.week_tokens if snap else None, self._week_sub(conn, snap),
                                      week_fraction, tint), 1, 1)
        issue = self.state.limit_issues.get(conn.source)
        if issue:
            note = QLabel(f"⚠ {issue}")
            note.setObjectName("dim")
            note.setWordWrap(True)
            note.setStyleSheet("color: #ff9f0a;")
            grid.addWidget(note, 2, 0, 1, 2)
        login = self.state.claude_login
        if conn.source == "claude" and (issue or login.state != "idle"):
            grid.addWidget(self._claude_login(login), 3, 0, 1, 2)
        return wrap

    def _claude_login(self, login) -> QWidget:
        box = QWidget()
        col = QVBoxLayout(box)
        col.setContentsMargins(0, 0, 0, 0)
        if login.state == "waiting":
            row = QHBoxLayout()
            row.addWidget(_muted("브라우저에서 로그인을 마치면 자동으로 연결돼요.", dim=True), 1)
            cancel = QPushButton("취소")
            cancel.clicked.connect(login.cancel)
            row.addWidget(cancel)
            col.addLayout(row)
            if login.manual_url:
                link = QLabel(f'브라우저가 안 열렸거나 코드가 보이면 <a href="{login.manual_url}">로그인 페이지 열기</a>')
                link.setOpenExternalLinks(True)
                link.setObjectName("dim")
                col.addWidget(link)
                row = QHBoxLayout()
                field = QLineEdit()
                field.setPlaceholderText("코드 붙여넣기")
                ok = QPushButton("확인")
                send = lambda: (login.submit(field.text()), field.clear())
                field.returnPressed.connect(send)
                ok.clicked.connect(send)
                row.addWidget(field, 1)
                row.addWidget(ok)
                col.addLayout(row)
        elif login.state == "succeeded":
            done = QLabel("Claude에 로그인했어요. 한도를 다시 읽는 중이에요.")
            done.setStyleSheet("color: #30d158;")
            col.addWidget(done)
        else:
            if login.state == "failed" and login.error:
                err = QLabel(login.error)
                err.setStyleSheet("color: #ff453a;")
                err.setWordWrap(True)
                col.addWidget(err)
            button = QPushButton("Claude 로그인")
            button.clicked.connect(lambda: (login.start(), self.rebuild()))
            col.addWidget(button, alignment=Qt.AlignmentFlag.AlignLeft)
        return box

    def _token_row(self, snap: UsageSnapshot | None, sub: str | None) -> QWidget:
        """오늘·이번 달·전체 기간 토큰. 토큰이 위, API 추정 비용이 아래다."""
        wrap = QWidget()
        col = QVBoxLayout(wrap)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(4)
        row = QHBoxLayout()
        row.setSpacing(8)
        periods = (
            ("오늘", snap.today_tokens if snap else None, snap.today_cost if snap else None),
            ("이번 달", snap.month_tokens if snap else None, snap.month_cost if snap else None),
            ("전체 기간", snap.total_tokens if snap else None, snap.total_cost if snap else None),
        )
        for title, tokens, cost in periods:
            frame = _card()
            box = QVBoxLayout(frame)
            box.setContentsMargins(10, 10, 10, 10)
            cap = QLabel(title)
            cap.setObjectName("cardTitle")
            big = QLabel(f"{fmt_tokens(tokens) if tokens is not None else '—'} tok")
            big.setObjectName("big")
            detail = QLabel(fmt_cost(cost) if cost is not None else "—")
            detail.setObjectName("dim")
            box.addWidget(cap)
            box.addWidget(big)
            box.addWidget(detail)
            row.addWidget(frame, 1)
        col.addLayout(row)
        if sub:
            col.addWidget(_muted(f"전체 기간 · {sub}", dim=True))
        return wrap

    def _stat(self, title, cost, tokens, sub, fraction=None, tint=None) -> QWidget:
        frame = _card()
        row = QHBoxLayout(frame)
        row.setContentsMargins(10, 10, 10, 10)
        col = QVBoxLayout()
        cap = QLabel(title)
        cap.setObjectName("cardTitle")
        big = QLabel(fmt_cost(cost) if cost is not None else "—")
        big.setObjectName("big")
        detail = QLabel(f"{fmt_tokens(tokens) if tokens is not None else '—'} tok"
                        + (f"  ·  {sub}" if sub else ""))
        detail.setObjectName("dim")
        detail.setWordWrap(True)
        col.addWidget(cap)
        col.addWidget(big)
        col.addWidget(detail)
        row.addLayout(col, 1)
        if fraction is not None:
            ring = RingGauge()
            ring.set_fraction(fraction, tint or QColor("#00C7BE"))
            row.addWidget(ring)
        return frame

    def _quota_card(self, title, snap, tint, footnote, sub) -> QWidget:
        frame = _card()
        row = QHBoxLayout(frame)
        row.setContentsMargins(10, 10, 10, 10)
        col = QVBoxLayout()
        cap = QLabel(title)
        cap.setObjectName("cardTitle")
        window = snap.limit_window("7d") if snap else None
        fraction = window.used_fraction if window else None
        big = QLabel(fmt_percent(fraction) if fraction is not None else "—")
        big.setObjectName("big")
        bits = []
        if snap:
            bits.append(f"{fmt_tokens(snap.week_tokens)} tok")
        if sub:
            bits.append(sub)
        detail = QLabel("  ·  ".join(bits))
        detail.setObjectName("dim")
        detail.setWordWrap(True)
        col.addWidget(cap)
        col.addWidget(big)
        col.addWidget(detail)
        if snap and snap.week_cost > 0:
            note = QLabel(f"로컬 추정 {fmt_cost(snap.week_cost)} · {footnote}")
            note.setObjectName("dim")
            note.setWordWrap(True)
            col.addWidget(note)
        row.addLayout(col, 1)
        if fraction is not None:
            ring = RingGauge()
            ring.set_fraction(fraction, tint)
            row.addWidget(ring)
        return frame

    def _session_sub(self, snap: UsageSnapshot | None) -> str:
        if snap is None:
            return ""
        window = snap.limit_window("5h")
        if window:
            return f"{window.label} · {self._reset(window.resets_at)}{self._stale(window)}"
        if snap.session_end and snap.session_end > local_now():
            return f"종료까지 {fmt_remaining(snap.session_end)}"
        return "활성 세션 없음"

    def _week_sub(self, conn, snap: UsageSnapshot | None) -> str:
        if snap is None:
            return ""
        window = snap.limit_window("7d")
        if window:
            return f"{window.label} · {self._reset(window.resets_at)}{self._stale(window)}"
        return "최근 7일 · 역대 최고 대비"

    def _grok_sub(self, snap) -> str:
        window = snap.limit_window("7d") if snap else None
        if window:
            return f"{self._reset(window.resets_at)}{self._stale(window)}"
        return "한도를 읽지 못했어요"

    def _cursor_sub(self, snap) -> str:
        window = snap.limit_window("7d") if snap else None
        if window:
            return f"{self._reset(window.resets_at)}{self._stale(window)}"
        return "한도를 읽지 못했어요"

    @staticmethod
    def _reset(when) -> str:
        if when is None or when <= local_now():
            return "곧 초기화"
        return f"{fmt_remaining(when)} 후 초기화"

    @staticmethod
    def _stale(window) -> str:
        if window.as_of is None:
            return ""
        if (local_now() - window.as_of).total_seconds() <= 15 * 60:
            return ""
        return f" · {fmt_ago(window.as_of)} 기준"

    def _grok_products(self, tint: QColor) -> QWidget:
        frame = _card()
        col = QVBoxLayout(frame)
        col.setContentsMargins(10, 10, 10, 10)
        cap = QLabel("제품별 주간 사용")
        cap.setObjectName("cardTitle")
        col.addWidget(cap)
        billing = self.state.grok_billing
        products = billing.products if billing else []
        if not products:
            col.addWidget(_muted("주간 크레딧을 읽지 못했어요.", dim=True))
            return frame
        for product in products:
            row = QHBoxLayout()
            name = QLabel(GROK_NAMES.get(product.name, product.name))
            name.setFixedWidth(54)
            row.addWidget(name)
            bar = QFrame()
            bar.setFixedHeight(6)
            frac = min(max((product.percent or 0) / 100, 0), 1)
            bar.setStyleSheet(
                f"background: qlineargradient(x1:0, y1:0, x2:1, y2:0, "
                f"stop:0 {tint.name()}, stop:{frac:.3f} {tint.name()}, "
                f"stop:{frac:.3f} #3a3a3c, stop:1 #3a3a3c); border-radius: 3px;"
            )
            row.addWidget(bar, 1)
            pct = QLabel(fmt_percent((product.percent or 0) / 100) if product.percent is not None else "—")
            pct.setObjectName("dim")
            row.addWidget(pct)
            col.addLayout(row)
        return frame

    def _models(self, snap: UsageSnapshot | None) -> QWidget:
        frame = _card()
        col = QVBoxLayout(frame)
        col.setContentsMargins(12, 12, 12, 12)
        title = QLabel("모델별 사용량")
        title.setObjectName("section")
        col.addWidget(title)
        models = snap.models if snap else []
        if not models:
            col.addWidget(_muted("데이터 없음"))
            return frame
        unit = SettingsStore.get("unit", "percent")
        max_cost = max((m.cost for m in models), default=0.0001) or 0.0001
        max_tok = max((m.tokens for m in models), default=1) or 1
        for model in models:
            head = QHBoxLayout()
            name = QLabel(model.name)
            name.setStyleSheet("font-weight: 600;")
            ident = QLabel(model.id)
            ident.setObjectName("dim")
            value = QLabel(f"{fmt_cost(model.cost)} · {fmt_tokens(model.tokens)} tok · {model.messages}회")
            value.setObjectName("dim")
            head.addWidget(name)
            head.addWidget(ident)
            head.addStretch(1)
            head.addWidget(value)
            col.addLayout(head)
            frac = (model.tokens / max_tok) if unit == "tokens" else (model.cost / max_cost)
            bar = QFrame()
            bar.setFixedHeight(5)
            bar.setStyleSheet(
                "background: qlineargradient(x1:0, y1:0, x2:1, y2:0, "
                f"stop:0 #64d2ff, stop:{max(frac, 0.01):.3f} #64d2ff, "
                f"stop:{max(frac, 0.01):.3f} #3a3a3c, stop:1 #3a3a3c); border-radius: 2px;"
            )
            col.addWidget(bar)
        return frame

    def _heatmap(self, snap: UsageSnapshot | None) -> QWidget:
        frame = _card()
        col = QVBoxLayout(frame)
        col.setContentsMargins(12, 12, 12, 12)
        unit = SettingsStore.get("unit", "percent")
        head = QHBoxLayout()
        title = QLabel("기여 그래프")
        title.setObjectName("section")
        note = QLabel("일일 토큰 기준" if unit == "tokens" else "일일 비용 기준")
        note.setObjectName("dim")
        head.addWidget(title)
        head.addStretch(1)
        head.addWidget(note)
        col.addLayout(head)
        heat = Heatmap()
        weeks = min(snap.history_weeks if snap else 24, 24)
        heat.set_data(snap.day_map if snap else {}, weeks, "tokens" if unit == "tokens" else "cost")
        col.addWidget(heat)
        link = QPushButton("기록된 전체 기간 통계 열기")
        link.setObjectName("link")
        link.clicked.connect(self._open_stats)
        col.addWidget(link, alignment=Qt.AlignmentFlag.AlignLeft)
        return frame

    def _widget_section(self) -> QWidget:
        frame = _card()
        col = QVBoxLayout(frame)
        col.setContentsMargins(12, 12, 12, 12)
        title = QLabel("위젯")
        title.setObjectName("section")
        col.addWidget(title)
        col.addWidget(_muted(
            "바탕화면 위젯은 투명도를 고른 뒤 더블클릭으로 고정합니다. "
            "메뉴바 위젯은 화면 위쪽, 트레이 옆에 붙습니다. 우클릭으로 해제할 수 있어요.",
            dim=True,
        ))
        widgets = self.state.widget_config.get("widgets") or []
        if not widgets:
            col.addWidget(_muted("추가된 위젯이 없어요.", dim=True))
        for spec in widgets:
            row = QHBoxLayout()
            kind = dict(KINDS).get(spec.get("kind"), spec.get("kind"))
            place = "메뉴바" if spec.get("placement") == "menubar" else "바탕화면"
            lock = " · 고정" if spec.get("locked") else ""
            label = QLabel(f"{kind} · {place}{lock}")
            row.addWidget(label, 1)
            opacity = QComboBox()
            for value, text in ((0.55, "55%"), (0.72, "72%"), (0.86, "86%"), (1.0, "100%")):
                opacity.addItem(text, value)
            current = min((0.55, 0.72, 0.86, 1.0), key=lambda v: abs(v - float(spec.get("opacity") or 0.86)))
            opacity.setCurrentIndex(max(0, opacity.findData(current)))
            opacity.currentIndexChanged.connect(
                lambda _i, box=opacity, wid=spec["id"]: self.state.set_widget_opacity(wid, box.currentData())
            )
            row.addWidget(opacity)
            remove = QPushButton("해제")
            remove.setObjectName("danger")
            remove.clicked.connect(lambda _=False, wid=spec["id"]: self.state.remove_widget(wid))
            row.addWidget(remove)
            col.addLayout(row)
        add_row = QHBoxLayout()
        kind_box = QComboBox()
        for key, label in KINDS:
            kind_box.addItem(label, key)
        place_box = QComboBox()
        place_box.addItem("바탕화면에 고정", "desktop")
        place_box.addItem("메뉴바에 추가", "menubar")
        add = QPushButton("추가")
        add.clicked.connect(lambda: self.state.add_widget(kind_box.currentData(), place_box.currentData()))
        add_row.addWidget(kind_box, 1)
        add_row.addWidget(place_box)
        add_row.addWidget(add)
        col.addLayout(add_row)
        return frame

    def _settings(self, conn) -> QWidget:
        frame = _card()
        col = QVBoxLayout(frame)
        col.setContentsMargins(12, 12, 12, 12)
        title = QLabel("아이콘 설정")
        title.setObjectName("section")
        col.addWidget(title)

        metric = QComboBox()
        for key, label in METRICS:
            metric.addItem(label, key)
        metric.setCurrentIndex(max(0, metric.findData(conn.metric_key)))
        metric.currentIndexChanged.connect(lambda _i, box=metric, c=conn: self._set_metric(c, box.currentData()))
        col.addWidget(QLabel("채움 기준"))
        col.addWidget(metric)

        icon = QComboBox()
        for key, label in ICON_STYLES:
            icon.addItem(label, key)
        icon.setCurrentIndex(max(0, icon.findData(conn.icon_key)))
        icon.currentIndexChanged.connect(lambda _i, box=icon, c=conn: self._set_icon(c, box.currentData()))
        col.addWidget(QLabel("아이콘 모양"))
        col.addWidget(icon)
        if conn.icon_key == "photo":
            row = QHBoxLayout()
            pick = QPushButton("사진 변경…" if IconStore.exists(conn.id) else "사진 선택…")
            pick.clicked.connect(lambda: self._pick_photo(conn))
            row.addWidget(pick)
            if IconStore.exists(conn.id):
                remove = QPushButton("제거")
                remove.setObjectName("danger")
                remove.clicked.connect(lambda: self._remove_photo(conn))
                row.addWidget(remove)
            row.addStretch(1)
            col.addLayout(row)
            col.addWidget(_muted("고른 사진이 트레이 아이콘이 돼요. 사용량이 낮으면 흐리게, 높을수록 또렷하게 표시돼요.", dim=True))

        color_btn = QPushButton(f"아이콘 색  #{conn.color_hex}")
        color_btn.clicked.connect(lambda: self._pick_color(conn))
        col.addWidget(color_btn)

        unit = QComboBox()
        for key, label in UNITS:
            unit.addItem(label, key)
        unit.setCurrentIndex(max(0, unit.findData(SettingsStore.get("unit", "percent"))))
        unit.currentIndexChanged.connect(lambda _i, box=unit: self._set_unit(box.currentData()))
        col.addWidget(QLabel("단위 (모델별·히트맵 표시)"))
        col.addWidget(unit)

        col.addWidget(_muted(f"버전 v{__version__}", dim=True))
        check = QPushButton("업데이트 확인")
        check.clicked.connect(self.state.check_updates)
        col.addWidget(check)
        launch = QCheckBox("컴퓨터를 켤 때 자동으로 실행")
        launch.setChecked(bool(self.state.autostart_enabled()))
        launch.toggled.connect(self.state.set_autostart)
        col.addWidget(launch)
        col.addWidget(_muted(
            "트레이 아이콘은 채움 기준 지표의 사용률만큼 아래에서 위로 채워집니다. "
            "세션·주간은 프로바이더가 실제 적용하는 한도 기준입니다(100% = 한도 소진). "
            "한도를 읽지 못하면(예: Gemini) 역대 최대 기록 대비로 표시하고, 오늘은 항상 최고 일간 대비입니다.",
            dim=True,
        ))
        return frame

    def _set_metric(self, conn, key: str) -> None:
        conn.metric_key = key
        self.state.update_connection(conn)

    def _set_icon(self, conn, key: str) -> None:
        conn.icon_key = key
        self.state.update_connection(conn)
        self.rebuild()

    def _set_unit(self, key: str) -> None:
        SettingsStore.set("unit", key)
        self.rebuild()

    def _pick_color(self, conn) -> None:
        chosen = QColorDialog.getColor(qcolor(conn.color_hex), self, "아이콘 색")
        if not chosen.isValid():
            return
        conn.color_hex = f"{chosen.red():02X}{chosen.green():02X}{chosen.blue():02X}"
        self.state.update_connection(conn)
        self.rebuild()

    def _pick_photo(self, conn) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "사진 선택", "", "Images (*.png *.jpg *.jpeg *.bmp *.webp)")
        if not path:
            return
        from pathlib import Path
        if IconStore.save_square(Path(path), conn.id):
            self.state.icon_changed()
            self.rebuild()

    def _remove_photo(self, conn) -> None:
        IconStore.remove(conn.id)
        self.state.icon_changed()
        self.rebuild()

    def _connections(self) -> QWidget:
        frame = _card()
        col = QVBoxLayout(frame)
        col.setContentsMargins(12, 12, 12, 12)
        title = QLabel("AI 연결")
        title.setObjectName("section")
        col.addWidget(title)
        current = self._connection()
        for conn in self.state.connections:
            row = QHBoxLayout()
            dot = QLabel("●")
            dot.setStyleSheet(f"color: #{conn.color_hex};")
            row.addWidget(dot)
            text = QVBoxLayout()
            name = QLabel(conn.name)
            name.setStyleSheet("font-weight: 600;")
            detail = QLabel(SOURCE_META[conn.source]["detail"])
            detail.setObjectName("dim")
            text.addWidget(name)
            text.addWidget(detail)
            row.addLayout(text, 1)
            if current and conn.id == current.id:
                here = QLabel("현재 보는 중")
                here.setObjectName("dim")
                row.addWidget(here)
            remove = QPushButton("해제")
            remove.setObjectName("danger")
            remove.clicked.connect(lambda _=False, cid=conn.id: self.state.remove_connection(cid))
            row.addWidget(remove)
            col.addLayout(row)
        connected = {c.source for c in self.state.connections}
        for source in SOURCES:
            if source in connected:
                continue
            row = QHBoxLayout()
            text = QVBoxLayout()
            name = QLabel(SOURCE_META[source]["name"])
            name.setStyleSheet("font-weight: 600;")
            detail = QLabel(SOURCE_META[source]["detail"])
            detail.setObjectName("dim")
            text.addWidget(name)
            text.addWidget(detail)
            row.addLayout(text, 1)
            if source_available(source):
                add = QPushButton("연결")
                add.clicked.connect(lambda _=False, s=source: self.state.add_connection(s, DEFAULT_COLOR))
                row.addWidget(add)
            else:
                missing = QLabel("감지되지 않음")
                missing.setObjectName("dim")
                row.addWidget(missing)
            col.addLayout(row)
        col.addWidget(_muted(
            "연결한 AI마다 트레이에 아이콘이 하나씩 생기고, 아이콘을 클릭하면 해당 AI의 통계와 설정이 열립니다.",
            dim=True,
        ))
        return frame

    def _footer(self) -> QWidget:
        wrap = QWidget()
        col = QVBoxLayout(wrap)
        col.setContentsMargins(0, 0, 0, 0)
        if self.state.last_error:
            err = QLabel(self.state.last_error)
            err.setStyleSheet("color: #ff453a;")
            err.setWordWrap(True)
            col.addWidget(err)
        col.addWidget(_muted("Windows에는 알림 센터 위젯이 없어, 통계는 트레이 아이콘과 이 창에서 봅니다.", dim=True))
        credit = QLabel("Made by KMokky")
        credit.setObjectName("dim")
        credit.setAlignment(Qt.AlignmentFlag.AlignCenter)
        col.addWidget(credit)
        return wrap


class StatsWindow(QWidget):
    def __init__(self, app_state, parent=None) -> None:
        super().__init__(parent)
        self.state = app_state
        self.connection_id: str | None = None
        self.combined = False
        self.setWindowTitle("AI 노동청 · 전체 통계")
        self.setStyleSheet(QSS)
        self.resize(620, 720)
        root = QVBoxLayout(self)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.body = QWidget()
        self.layout_ = QVBoxLayout(self.body)
        self.layout_.setContentsMargins(18, 18, 18, 18)
        self.layout_.setSpacing(14)
        scroll.setWidget(self.body)
        root.addWidget(scroll)

    def show_for(self, connection_id: str | None, combined: bool) -> None:
        self.connection_id = connection_id
        self.combined = combined
        self.setWindowTitle("AI 노동청 · 합산 통계" if combined else "AI 노동청 · 전체 통계")
        self.rebuild()
        self.show()
        self.raise_()
        self.activateWindow()

    def _snapshot(self):
        if self.combined:
            return self.state.combined
        for conn in self.state.connections:
            if conn.id == self.connection_id:
                return self.state.snapshots.get(conn.id)
        if self.state.connections:
            return self.state.snapshots.get(self.state.connections[0].id)
        return None

    def _sources(self) -> list[str]:
        if self.combined:
            return [c.source for c in self.state.connections]
        for conn in self.state.connections:
            if conn.id == self.connection_id:
                return [conn.source]
        return [self.state.connections[0].source] if self.state.connections else []

    def rebuild(self) -> None:
        while self.layout_.count():
            item = self.layout_.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        snap = self._snapshot()
        if self.combined:
            title = "연결한 AI 합산 통계"
        else:
            name = next((c.name for c in self.state.connections if c.id == self.connection_id), None)
            title = f"{name} 전체 통계" if name else "전체 통계"
        heading = QLabel(title)
        heading.setObjectName("title")
        self.layout_.addWidget(heading)
        if snap and snap.history_range:
            first, last, days = snap.history_range
            self.layout_.addWidget(_muted(
                f"기록 {fmt_day_key(first)} – {fmt_day_key(last)} · {days}일 · 사용일 {snap.active_day_count}일"
            ))
        else:
            self.layout_.addWidget(_muted("아직 기록된 사용량이 없어요."))
        self.layout_.addWidget(self._totals(snap))
        subs = unique_subscriptions(self._sources())
        if subs:
            self.layout_.addWidget(self._subs(subs, snap))
        self.layout_.addWidget(self._models(snap))
        self.layout_.addWidget(self._heat(snap))
        self.layout_.addStretch(1)

    def _box(self, title: str, value: str) -> QWidget:
        frame = _card()
        col = QVBoxLayout(frame)
        col.setContentsMargins(10, 10, 10, 10)
        cap = QLabel(title)
        cap.setObjectName("cardTitle")
        big = QLabel(value)
        big.setObjectName("big")
        col.addWidget(cap)
        col.addWidget(big)
        return frame

    def _totals(self, snap) -> QWidget:
        wrap = QWidget()
        col = QVBoxLayout(wrap)
        col.setContentsMargins(0, 0, 0, 0)
        head = QLabel("누적")
        head.setObjectName("section")
        col.addWidget(head)
        row = QHBoxLayout()
        row.addWidget(self._box("총 토큰", fmt_tokens(snap.total_tokens) if snap else "—"))
        row.addWidget(self._box("API 추정 비용", fmt_cost(snap.total_cost) if snap else "—"))
        row.addWidget(self._box("메시지", f"{snap.total_messages}개" if snap else "—"))
        col.addLayout(row)
        row2 = QHBoxLayout()
        row2.addWidget(self._box("사용일 평균 토큰", fmt_tokens(snap.average_daily_tokens) if snap else "—"))
        row2.addWidget(self._box("사용일 평균 비용", fmt_cost(snap.average_daily_cost) if snap else "—"))
        col.addLayout(row2)
        row3 = QHBoxLayout()
        today = month = "—"
        if snap:
            today = f"{fmt_tokens(snap.today_tokens)} · {fmt_cost(snap.today_cost)}"
            month = f"{fmt_tokens(snap.month_tokens)} · {fmt_cost(snap.month_cost)}"
        row3.addWidget(self._box("오늘", today))
        row3.addWidget(self._box("이번 달", month))
        col.addLayout(row3)
        col.addWidget(_muted("API 추정 비용은 공개 단가로 환산한 값이에요. 구독 한도·크레딧과는 단위가 다릅니다.", dim=True))
        return wrap

    def _subs(self, subs, snap) -> QWidget:
        frame = _card()
        col = QVBoxLayout(frame)
        col.setContentsMargins(12, 12, 12, 12)
        head = QLabel("구독")
        head.setObjectName("section")
        col.addWidget(head)
        monthly = 0.0
        for label, usd in subs:
            row = QHBoxLayout()
            row.addWidget(QLabel(label))
            row.addStretch(1)
            row.addWidget(QLabel(f"{fmt_cost(usd)} /월"))
            col.addLayout(row)
            monthly += usd
        if len(subs) > 1:
            row = QHBoxLayout()
            total = QLabel("합계")
            total.setObjectName("muted")
            row.addWidget(total)
            row.addStretch(1)
            row.addWidget(QLabel(f"{fmt_cost(monthly)} /월"))
            col.addLayout(row)
        if snap and snap.history_range and monthly > 0:
            months = max(1.0, snap.history_range[2] / 30.44)
            billed = monthly * months
            col.addWidget(_muted(
                f"같은 기간 구독료 약 {fmt_cost(billed)} ({fmt_cost(monthly)}/월 × {months:.1f}개월). "
                f"API 추정 {fmt_cost(snap.total_cost)}와는 별개입니다.",
                dim=True,
            ))
        return frame

    def _models(self, snap) -> QWidget:
        frame = _card()
        col = QVBoxLayout(frame)
        col.setContentsMargins(12, 12, 12, 12)
        head = QLabel("모델별")
        head.setObjectName("section")
        col.addWidget(head)
        models = snap.models if snap else []
        if not models:
            col.addWidget(_muted("데이터 없음"))
            return frame
        max_tok = max((m.tokens for m in models), default=1) or 1
        for model in models:
            row = QHBoxLayout()
            name = QLabel(model.name)
            name.setStyleSheet("font-weight: 600;")
            ident = QLabel(model.id)
            ident.setObjectName("dim")
            value = QLabel(f"{fmt_tokens(model.tokens)} tok · {fmt_cost(model.cost)} · {model.messages}회")
            value.setObjectName("dim")
            row.addWidget(name)
            row.addWidget(ident)
            row.addStretch(1)
            row.addWidget(value)
            col.addLayout(row)
            frac = model.tokens / max_tok
            bar = QFrame()
            bar.setFixedHeight(5)
            bar.setStyleSheet(
                "background: qlineargradient(x1:0, y1:0, x2:1, y2:0, "
                f"stop:0 #64d2ff, stop:{max(frac, 0.01):.3f} #64d2ff, "
                f"stop:{max(frac, 0.01):.3f} #3a3a3c, stop:1 #3a3a3c); border-radius: 2px;"
            )
            col.addWidget(bar)
        return frame

    def _heat(self, snap) -> QWidget:
        frame = _card()
        col = QVBoxLayout(frame)
        col.setContentsMargins(12, 12, 12, 12)
        head = QLabel("기여 그래프 (전체 기간)")
        head.setObjectName("section")
        col.addWidget(head)
        heat = Heatmap()
        heat.cell = 9
        heat.gap = 2
        heat.set_data(snap.day_map if snap else {}, snap.history_weeks if snap else 24, "tokens")
        col.addWidget(heat)
        return frame


_ = CARD
_ = DIM
