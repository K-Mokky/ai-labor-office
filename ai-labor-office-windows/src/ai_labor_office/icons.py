"""트레이 글리프.

색칠된 실루엣을 사용률만큼 아래에서 위로 채운다.
앱 마크는 icon.png와 같은 8방향 별이다. 프로바이더 마크는 ProviderIcon.swift를 18px에서도 알아볼 수 있게 옮긴 것이다.
채움 높이는 잉크가 있는 행의 누적 비율로 맞춘다. 빈 여백을 사용률로 세지 않기 위해서다.
"""

from __future__ import annotations

import math
from functools import lru_cache

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QPen, QPixmap


def qcolor(hex_rgb: str) -> QColor:
    text = (hex_rgb or "00C7BE").lstrip("#")
    if len(text) != 6:
        text = "00C7BE"
    return QColor(int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16))


def _pen(color: QColor, width: float) -> QPen:
    pen = QPen(color, width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    return pen


def _splat(p: QPainter, color: QColor, side: float) -> None:
    center = side / 2
    lengths = (1.0, 0.62, 0.88, 0.60, 0.97, 0.64, 1.0, 0.62, 0.90, 0.60, 0.95, 0.64)
    p.setPen(_pen(color, max(1.2, side * 0.11)))
    for i, scale in enumerate(lengths):
        angle = i / 12 * 2 * math.pi - math.pi / 2 + 0.13
        inner = side * 0.08
        outer = side * 0.46 * scale
        p.drawLine(
            QPointF(center + math.cos(angle) * inner, center + math.sin(angle) * inner),
            QPointF(center + math.cos(angle) * outer, center + math.sin(angle) * outer),
        )


def _hexagram(p: QPainter, color: QColor, side: float) -> None:
    center = side / 2
    radius = side * 0.40
    p.setPen(_pen(color, max(1.2, side * 0.10)))

    def vertex(i: int) -> QPointF:
        angle = i / 6 * 2 * math.pi - math.pi / 2
        return QPointF(center + math.cos(angle) * radius, center + math.sin(angle) * radius)

    for i in range(6):
        p.drawLine(vertex(i), vertex((i + 2) % 6))


def _cube(p: QPainter, color: QColor, side: float) -> None:
    center = side / 2
    radius = side * 0.40
    pen = _pen(color, max(1.2, side * 0.09))
    p.setPen(pen)

    def vertex(i: int) -> QPointF:
        angle = i / 6 * 2 * math.pi - math.pi / 2
        return QPointF(center + math.cos(angle) * radius, center + math.sin(angle) * radius)

    path = QPainterPath()
    path.moveTo(vertex(0))
    for i in range(1, 6):
        path.lineTo(vertex(i))
    path.closeSubpath()
    p.drawPath(path)
    for i in range(0, 6, 2):
        p.drawLine(QPointF(center, center), vertex(i))


def _grok(p: QPainter, color: QColor, side: float) -> None:
    p.setPen(_pen(color, max(1.4, side * 0.12)))
    p.drawLine(QPointF(side * 0.16, side * 0.84), QPointF(side * 0.84, side * 0.16))
    p.drawLine(QPointF(side * 0.16, side * 0.16), QPointF(side * 0.38, side * 0.38))
    p.drawLine(QPointF(side * 0.62, side * 0.62), QPointF(side * 0.84, side * 0.84))


def _gemini(p: QPainter, color: QColor, side: float) -> None:
    c = side / 2
    r = side * 0.46
    pinch = r * 0.18
    path = QPainterPath()
    path.moveTo(c, c - r)
    path.quadTo(c + pinch, c - pinch, c + r, c)
    path.quadTo(c + pinch, c + pinch, c, c + r)
    path.quadTo(c - pinch, c + pinch, c - r, c)
    path.quadTo(c - pinch, c - pinch, c, c - r)
    path.closeSubpath()
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(color)
    p.drawPath(path)


def _chart(p: QPainter, color: QColor, side: float) -> None:
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(color)
    bars = (0.38, 0.62, 0.48, 0.78)
    gap = side * 0.08
    width = (side * 0.72 - gap * 3) / 4
    x = side * 0.14
    for height in bars:
        h = side * height
        p.drawRoundedRect(QRectF(x, side * 0.88 - h, width, h), 1.2, 1.2)
        x += width + gap


def paint_glyph(painter: QPainter, style: str, provider: str, color: QColor, side: float) -> None:
    kind = style
    if style == "auto":
        kind = provider if provider in ("claude", "gpt", "gemini", "cursor", "grok") else "chart"
    if kind == "claude":
        _splat(painter, color, side)
    elif kind == "gpt":
        _hexagram(painter, color, side)
    elif kind == "gemini":
        _gemini(painter, color, side)
    elif kind == "cursor":
        _cube(painter, color, side)
    elif kind == "grok":
        _grok(painter, color, side)
    elif kind == "chart":
        _chart(painter, color, side)
    else:
        _splat(painter, color, side)


def render_glyph(style: str, provider: str, color: QColor, side: int) -> QImage:
    image = QImage(side, side, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    paint_glyph(painter, style, provider, color, float(side))
    painter.end()
    return image


def _ink_profile(image: QImage) -> list[float]:
    """Cumulative ink from the bottom row upward. Matches GlyphInkProfile."""
    rows = image.height()
    ink = [0.0] * rows
    for y in range(rows):
        total = 0.0
        for x in range(image.width()):
            total += image.pixelColor(x, y).alpha()
        ink[rows - 1 - y] = total
    cumulative = []
    running = 0.0
    for value in ink:
        running += value
        cumulative.append(running)
    return cumulative


@lru_cache(maxsize=64)
def _cached_profile(style: str, provider: str) -> tuple[float, ...]:
    image = render_glyph(style, provider, QColor("black"), 96)
    return tuple(_ink_profile(image))


def mask_height(style: str, provider: str, fraction: float) -> float:
    fraction = min(max(fraction, 0.0), 1.0)
    if fraction <= 0:
        return 0.0
    if fraction >= 1:
        return 1.0
    cumulative = _cached_profile(style if style != "photo" else "app", provider)
    total = cumulative[-1] if cumulative else 0
    if total <= 0:
        return fraction
    target = fraction * total
    row = next((i for i, value in enumerate(cumulative) if value >= target), None)
    if row is None:
        return fraction
    below = 0 if row == 0 else cumulative[row - 1]
    span = cumulative[row] - below
    within = (target - below) / span if span > 0 else 0
    return (row + within) / len(cumulative)


def tray_icon(style: str, provider: str, hex_rgb: str, fraction: float | None,
              photo: str | None = None, side: int = 64) -> QPixmap:
    if style == "photo" and photo:
        image = QImage(photo)
        if not image.isNull():
            image = image.scaled(side, side, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                                 Qt.TransformationMode.SmoothTransformation)
            x = max(0, (image.width() - side) // 2)
            y = max(0, (image.height() - side) // 2)
            cropped = image.copy(x, y, side, side)
            amount = 0.15 + 0.85 * min(max(fraction or 0, 0), 1)
            painter = QPainter(cropped)
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
            painter.fillRect(cropped.rect(), QColor(0, 0, 0, int(255 * amount)))
            painter.end()
            return QPixmap.fromImage(cropped)

    effective = "app" if style == "photo" else style
    color = qcolor(hex_rgb)
    dim = QColor(color)
    dim.setAlpha(72)
    base = render_glyph(effective, provider, dim, side)
    if fraction and fraction > 0:
        height = mask_height(effective, provider, fraction)
        lit = render_glyph(effective, provider, color, side)
        painter = QPainter(base)
        painter.setClipRect(0, int(side * (1 - height)), side, side)
        painter.drawImage(0, 0, lit)
        painter.end()
    return QPixmap.fromImage(base)
