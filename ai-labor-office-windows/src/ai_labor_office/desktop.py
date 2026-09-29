"""바탕화면 위젯과 메뉴바 위젯 띠.

Windows에는 WidgetKit이 없다. 항상 위, 프레임 없는 창으로 대체한다.
바탕화면 위젯은 고정하면 클릭이 통과하고, 더블클릭이나 우클릭으로 고정을 푼다.
메뉴바 위젯은 화면 위에 붙고 일반 창보다 위에 있다.
위치와 투명도는 widget-config.json에 있다.
"""

from __future__ import annotations

import uuid

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QVBoxLayout,
    QWidget,
)

from .connections import SOURCE_META
from .models import UsageSnapshot, fmt_cost, fmt_percent, fmt_remaining, fmt_tokens, local_now
from .widgets_ui import Heatmap, RingGauge

KINDS = (
    ("contribution", "기여 그래프"),
    ("summary", "요약"),
    ("models", "모델별"),
    ("session", "세션"),
)

PLACEMENTS = (
    ("desktop", "바탕화면"),
    ("menubar", "메뉴바"),
)

DEFAULT_OPACITY = 0.86


def default_widget(kind: str = "summary", placement: str = "desktop") -> dict:
    return {
        "id": str(uuid.uuid4()),
        "kind": kind if kind in dict(KINDS) else "summary",
        "placement": placement if placement in dict(PLACEMENTS) else "desktop",
        "source": "all",
        "unit": "cost",
        "opacity": DEFAULT_OPACITY,
        "locked": False,
        "x": 80,
        "y": 80,
    }


def normalize_config(raw: dict | None) -> dict:
    """Keep the macOS per-kind keys and add a Windows widget list."""
    data = dict(raw or {})
    widgets = data.get("widgets")
    if not isinstance(widgets, list):
        widgets = []
    clean = []
    for item in widgets:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        clean.append({
            "id": str(item["id"]),
            "kind": item.get("kind") if item.get("kind") in dict(KINDS) else "summary",
            "placement": item.get("placement") if item.get("placement") in dict(PLACEMENTS) else "desktop",
            "source": str(item.get("source") or "all"),
            "unit": "tokens" if item.get("unit") == "tokens" else "cost",
            "opacity": _opacity(item.get("opacity")),
            "locked": bool(item.get("locked")),
            "x": int(item.get("x") or 80),
            "y": int(item.get("y") or 80),
        })
    data["widgets"] = clean
    return data


def _opacity(value) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return DEFAULT_OPACITY
    return min(max(number, 0.35), 1.0)


def primary(cost: float, tokens: int, unit: str) -> str:
    return fmt_tokens(tokens) if unit == "tokens" else fmt_cost(cost)


def secondary(cost: float, tokens: int, unit: str) -> str:
    return fmt_cost(cost) if unit == "tokens" else f"{fmt_tokens(tokens)} tok"


class DesktopWidget(QWidget):
    """One pinned panel. The host owns persistence."""

    def __init__(self, spec: dict, host, parent=None) -> None:
        super().__init__(parent)
        self.spec = spec
        self.host = host
        self._drag: QPoint | None = None
        self._origin = QPoint()
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.card = QFrame(self)
        self.card.setObjectName("desk")
        self.layout = QVBoxLayout(self.card)
        self.layout.setContentsMargins(12, 10, 12, 10)
        self.layout.setSpacing(6)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(self.card)
        self._apply_chrome()
        self._apply_pass_through()
        self.move(int(spec.get("x") or 80), int(spec.get("y") or 80))

    def _apply_chrome(self) -> None:
        opacity = _opacity(self.spec.get("opacity"))
        locked = bool(self.spec.get("locked"))
        alpha = opacity if locked else min(1.0, opacity + 0.08)
        self.setWindowOpacity(alpha)
        border = "#3a3a3c" if locked else "#00C7BE"
        self.card.setStyleSheet(
            "QFrame#desk {"
            f"background: rgba(28, 28, 30, {int(230 * opacity)});"
            f"border: 1px solid {border};"
            "border-radius: 12px;"
            "}"
            "QLabel { background: transparent; color: #f2f2f7; }"
            "QLabel#dim { color: #98989d; font-size: 11px; }"
            "QLabel#title { font-weight: 600; }"
        )
        self.setCursor(Qt.CursorShape.ArrowCursor if locked else Qt.CursorShape.OpenHandCursor)

    def set_spec(self, spec: dict) -> None:
        self.spec = spec
        self._apply_chrome()
        self._apply_pass_through()

    def _apply_pass_through(self) -> None:
        # Locked desktop panels let clicks fall through to the wallpaper.
        # The menubar strip stays clickable so it can be removed.
        transparent = bool(self.spec.get("locked")) and self.spec.get("placement") != "menubar"
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, transparent)
        self.setWindowFlag(Qt.WindowType.WindowTransparentForInput, transparent)

    def render(self, snapshot: UsageSnapshot | None, title: str) -> None:
        self._clear()
        kind = self.spec.get("kind")
        if kind == "contribution":
            self._contribution(snapshot, title)
        elif kind == "models":
            self._models(snapshot, title)
        elif kind == "session":
            self._session(snapshot, title)
        else:
            self._summary(snapshot, title)
        self.adjustSize()
        if self.spec.get("placement") == "menubar":
            self._pin_menubar()
        self._apply_pass_through()

    def _clear(self) -> None:
        while self.layout.count():
            item = self.layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
            elif item.layout() is not None:
                self._clear_layout(item.layout())

    def _clear_layout(self, layout) -> None:
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

    def _heading(self, text: str) -> None:
        row = QHBoxLayout()
        label = QLabel(text)
        label.setObjectName("title")
        row.addWidget(label)
        row.addStretch(1)
        if self.spec.get("placement") != "menubar":
            lock = QLabel("고정" if self.spec.get("locked") else "이동")
            lock.setObjectName("dim")
            row.addWidget(lock)
        self.layout.addLayout(row)

    def _summary(self, snap: UsageSnapshot | None, title: str) -> None:
        self._heading(title or "AI 사용량")
        if snap is None:
            self.layout.addWidget(self._empty())
            self.setMinimumWidth(220)
            return
        unit = self.spec.get("unit") or "cost"
        row = QHBoxLayout()
        for caption, cost, tokens in (
            ("전체", snap.total_cost, snap.total_tokens),
            ("오늘", snap.today_cost, snap.today_tokens),
            ("세션", snap.session_cost, snap.session_tokens),
        ):
            col = QVBoxLayout()
            cap = QLabel(caption)
            cap.setObjectName("dim")
            big = QLabel(primary(cost, tokens, unit))
            font = QFont()
            font.setBold(True)
            font.setPixelSize(15)
            big.setFont(font)
            sub = QLabel(secondary(cost, tokens, unit))
            sub.setObjectName("dim")
            col.addWidget(cap)
            col.addWidget(big)
            col.addWidget(sub)
            row.addLayout(col)
            row.addStretch(1)
        self.layout.addLayout(row)
        self.setMinimumWidth(280)

    def _models(self, snap: UsageSnapshot | None, title: str) -> None:
        self._heading(title or "모델별 사용량")
        models = snap.models if snap else []
        if not models:
            self.layout.addWidget(self._empty())
            return
        unit = self.spec.get("unit") or "cost"
        by_tokens = unit == "tokens"
        max_cost = max((m.cost for m in models), default=0.0001) or 0.0001
        max_tok = max((m.tokens for m in models), default=1) or 1
        for model in models[:4]:
            row = QHBoxLayout()
            name = QLabel(model.name)
            name.setStyleSheet("font-weight: 600;")
            value = QLabel(fmt_tokens(model.tokens) if by_tokens else fmt_cost(model.cost))
            value.setObjectName("dim")
            row.addWidget(name)
            row.addStretch(1)
            row.addWidget(value)
            self.layout.addLayout(row)
            frac = (model.tokens / max_tok) if by_tokens else (model.cost / max_cost)
            bar = QFrame()
            bar.setFixedHeight(4)
            stop = max(frac, 0.02)
            bar.setStyleSheet(
                "background: qlineargradient(x1:0, y1:0, x2:1, y2:0, "
                f"stop:0 #30d158, stop:{stop:.3f} #30d158, "
                f"stop:{stop:.3f} #3a3a3c, stop:1 #3a3a3c); border-radius: 2px;"
            )
            self.layout.addWidget(bar)
        self.setMinimumWidth(240)

    def _session(self, snap: UsageSnapshot | None, title: str) -> None:
        self._heading(title or "세션 사용량")
        row = QHBoxLayout()
        ring = RingGauge()
        fraction = snap.fraction("session") if snap else None
        ring.set_fraction(fraction, QColor("#30d158"))
        row.addWidget(ring)
        col = QVBoxLayout()
        unit = self.spec.get("unit") or "cost"
        if snap is None:
            col.addWidget(self._empty())
        else:
            big = QLabel(primary(snap.session_cost, snap.session_tokens, unit))
            font = QFont()
            font.setBold(True)
            font.setPixelSize(16)
            big.setFont(font)
            col.addWidget(big)
            col.addWidget(QLabel(secondary(snap.session_cost, snap.session_tokens, unit)))
            if snap.session_end and snap.session_end > local_now():
                remain = QLabel(f"종료까지 {fmt_remaining(snap.session_end)}")
            else:
                window = snap.limit_window("5h") or snap.limit_window("7d")
                if window and window.resets_at and window.resets_at > local_now():
                    remain = QLabel(f"{fmt_percent(window.used_fraction)} · {fmt_remaining(window.resets_at)} 후 초기화")
                else:
                    remain = QLabel("활성 세션 없음")
            remain.setObjectName("dim")
            col.addWidget(remain)
        row.addLayout(col)
        self.layout.addLayout(row)
        self.setMinimumWidth(220)

    def _contribution(self, snap: UsageSnapshot | None, title: str) -> None:
        self._heading(title or "AI 기여 그래프")
        if snap is None:
            self.layout.addWidget(self._empty())
            return
        unit = "tokens" if self.spec.get("unit") == "tokens" else "cost"
        heat = Heatmap()
        heat.cell = 8
        heat.gap = 2
        heat.set_data(snap.day_map, 18, unit)
        self.layout.addWidget(heat)
        today = QLabel(f"오늘 {primary(snap.today_cost, snap.today_tokens, unit)}")
        today.setObjectName("dim")
        self.layout.addWidget(today)
        self.setMinimumWidth(heat.minimumWidth())

    def _empty(self) -> QLabel:
        label = QLabel("데이터 없음")
        label.setObjectName("dim")
        return label

    def _pin_menubar(self) -> None:
        screen = self.screen() or self.host.qt.primaryScreen()
        if screen is None:
            return
        geo = screen.availableGeometry()
        self.adjustSize()
        x = geo.right() - self.width() - 8
        y = geo.top() + 4
        self.move(x, y)
        self.spec["x"] = x
        self.spec["y"] = y

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.RightButton:
            self.host.widget_menu(self.spec, event.globalPosition().toPoint())
            return
        if self.spec.get("locked") or self.spec.get("placement") == "menubar":
            return
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag = event.globalPosition().toPoint()
            self._origin = self.pos()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._drag is None:
            return
        delta = event.globalPosition().toPoint() - self._drag
        self.move(self._origin + delta)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if self._drag is None:
            return
        self._drag = None
        self.spec["x"] = self.x()
        self.spec["y"] = self.y()
        self.host.persist_widget(self.spec)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        if event.button() != Qt.MouseButton.LeftButton:
            return
        if self.spec.get("placement") == "menubar":
            return
        self.spec["locked"] = not bool(self.spec.get("locked"))
        self._apply_chrome()
        self.host.persist_widget(self.spec)
        self.render(*self.host.snapshot_for(self.spec))


def source_title(spec: dict, connections) -> str:
    base = dict(KINDS).get(spec.get("kind"), "AI 사용량")
    source = spec.get("source") or "all"
    if source == "all":
        return base
    for conn in connections:
        if conn.source == source:
            return f"{base} · {conn.name}"
    meta = SOURCE_META.get(source)
    if meta:
        return f"{base} · {meta['name']}"
    return base
