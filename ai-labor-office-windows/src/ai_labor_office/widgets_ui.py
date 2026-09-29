"""링 게이지와 기여 그래프.

색 단계는 Mac HeatmapView와 같다. 0, 12%, 30%, 60%에서 한 단계씩 올라간다.
히트맵 열은 주, 행은 일요일 시작이다.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import QWidget

from .models import DayUsage, fmt_cost, fmt_tokens, pretty_day
from .theme import HEAT_DARK


def heat_level(value: float, maximum: float) -> int:
    if value <= 0 or maximum <= 0:
        return 0
    ratio = value / maximum
    if ratio > 0.6:
        return 4
    if ratio > 0.3:
        return 3
    if ratio > 0.12:
        return 2
    return 1


class RingGauge(QWidget):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.fraction: float | None = None
        self.tint = QColor("#00C7BE")
        self.setFixedSize(40, 40)

    def set_fraction(self, fraction: float | None, tint: QColor) -> None:
        self.fraction = fraction
        self.tint = tint
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(3, 3, self.width() - 6, self.height() - 6)
        track = QColor(self.tint)
        track.setAlpha(56)
        painter.setPen(QPen(track, 3.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.drawEllipse(rect)
        if self.fraction is not None and self.fraction > 0:
            painter.setPen(QPen(self.tint, 3.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            span = -int(min(max(self.fraction, 0.004), 1) * 360 * 16)
            painter.drawArc(rect, 90 * 16, span)
        label = "—" if self.fraction is None else f"{self.fraction * 100:.0f}"
        painter.setPen(QColor("#f2f2f7"))
        font = QFont()
        font.setPixelSize(10)
        font.setBold(True)
        painter.setFont(font)
        painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, label)
        painter.end()


class Heatmap(QWidget):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.day_map: dict[str, DayUsage] = {}
        self.weeks = 20
        self.cell = 11
        self.gap = 3
        self.unit = "cost"
        self._hover: DayUsage | None = None
        self._hover_key = ""
        self.setMouseTracking(True)
        self._relayout()

    def set_data(self, day_map: dict[str, DayUsage], weeks: int, unit: str) -> None:
        self.day_map = day_map
        self.weeks = max(8, weeks)
        self.unit = "tokens" if unit == "tokens" else "cost"
        self._hover = None
        self._relayout()

    def _grid_start(self) -> datetime:
        today = datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0)
        # Sunday-first, matching Calendar.firstWeekday = 1.
        weekday = (today.weekday() + 1) % 7  # Sunday = 0
        this_sunday = today - timedelta(days=weekday)
        return this_sunday - timedelta(days=7 * (self.weeks - 1))

    def _relayout(self) -> None:
        width = 18 + self.weeks * (self.cell + self.gap)
        height = 14 + 7 * (self.cell + self.gap) + 18
        self.setMinimumSize(width, height)
        self.setFixedHeight(height)
        self.update()

    def _cell_at(self, x: int, y: int):
        col = int((x - 18) / (self.cell + self.gap))
        row = int((y - 14) / (self.cell + self.gap))
        if col < 0 or col >= self.weeks or row < 0 or row >= 7:
            return None
        day = self._grid_start() + timedelta(days=col * 7 + row)
        today = datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0)
        if day > today:
            return None
        return day

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        day = self._cell_at(int(event.position().x()), int(event.position().y()))
        if day is None:
            self._hover = None
            self._hover_key = ""
        else:
            key = day.strftime("%Y-%m-%d")
            self._hover_key = key
            self._hover = self.day_map.get(key) or DayUsage(key)
        self.update()

    def leaveEvent(self, _event) -> None:  # noqa: N802
        self._hover = None
        self._hover_key = ""
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        start = self._grid_start()
        today = datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0)
        maximum = 0.0
        for day in self.day_map.values():
            value = day.cost if self.unit == "cost" else float(day.tokens)
            maximum = max(maximum, value)
        font = QFont()
        font.setPixelSize(9)
        painter.setFont(font)
        painter.setPen(QColor("#98989d"))
        last_month = -1
        for week in range(self.weeks):
            day = start + timedelta(days=week * 7)
            if day.month != last_month:
                painter.drawText(18 + week * (self.cell + self.gap), 10, f"{day.month}월")
                last_month = day.month
        for row, label in ((1, "월"), (3, "수"), (5, "금")):
            y = 14 + row * (self.cell + self.gap) + self.cell - 2
            painter.drawText(0, y, label)
        for week in range(self.weeks):
            for row in range(7):
                day = start + timedelta(days=week * 7 + row)
                if day > today:
                    continue
                key = day.strftime("%Y-%m-%d")
                usage = self.day_map.get(key)
                value = (usage.cost if usage else 0) if self.unit == "cost" else float(usage.tokens if usage else 0)
                color = QColor(HEAT_DARK[heat_level(value, maximum)])
                if key == self._hover_key:
                    color.setAlpha(180)
                rect = QRectF(
                    18 + week * (self.cell + self.gap),
                    14 + row * (self.cell + self.gap),
                    self.cell,
                    self.cell,
                )
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(color)
                painter.drawRoundedRect(rect, 2, 2)
        painter.setPen(QColor("#98989d"))
        font.setPixelSize(10)
        painter.setFont(font)
        if self._hover is not None:
            text = (
                f"{pretty_day(self._hover.date)}  ·  {fmt_cost(self._hover.cost)}"
                f"  ·  {fmt_tokens(self._hover.tokens)} tok  ·  {self._hover.messages}회"
            )
        else:
            text = "적음  ·····  많음"
        painter.drawText(18, self.height() - 4, text)
        painter.end()
        _ = QPointF
