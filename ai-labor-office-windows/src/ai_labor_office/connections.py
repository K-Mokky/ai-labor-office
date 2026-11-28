"""연결할 수 있는 AI와 트레이 연결 저장.

Mac `Connections.swift`와 같은 소스 키를 쓴다.
연결 하나가 AI 하나다. 사용량과 한도는 그 AI의 공식 앱·CLI가 남긴 기록과 로그인에서만 읽는다.
저장 위치는 `%APPDATA%/AI Labor Office/connections.json`이다.
Cursor와 Grok은 5시간 창이 없어서 기본 채움 기준이 주간이다.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path

from . import paths
from .models import SnapshotIO

DEFAULT_COLOR = "00C7BE"

SOURCES = (
    "claude",
    "gpt",
    "gemini",
    "grok",
    "cursor",
)

SOURCE_META: dict[str, dict] = {
    "claude": {
        "name": "Claude",
        "detail": "Claude Code CLI · Claude 앱",
        "subscription": 200,
        "subscription_label": "Claude Max",
    },
    "gpt": {
        "name": "GPT",
        "detail": "Codex CLI · Codex 앱",
        "subscription": 200,
        "subscription_label": "ChatGPT Pro",
    },
    "gemini": {
        "name": "Gemini",
        "detail": "Antigravity · Gemini CLI",
        "subscription": 20,
        "subscription_label": "Google AI Pro",
    },
    "grok": {
        "name": "Grok",
        "detail": "Grok CLI",
        "subscription": 300,
        "subscription_label": "SuperGrok Heavy",
    },
    "cursor": {
        "name": "Cursor",
        "detail": "Cursor 앱",
        "subscription": 20,
        "subscription_label": "Cursor Pro",
    },
}

ICON_STYLES = (
    ("app", "앱 아이콘"),
    ("auto", "자동 (프로바이더 감지)"),
    ("claude", "Claude"),
    ("gpt", "GPT"),
    ("gemini", "Gemini"),
    ("cursor", "Cursor"),
    ("grok", "Grok"),
    ("chart", "차트"),
    ("photo", "사진"),
)

METRICS = (
    ("session", "세션 사용량"),
    ("today", "오늘 사용량"),
    ("week", "주간 사용량"),
)

UNITS = (
    ("percent", "사용률(%)"),
    ("cost", "비용($)"),
    ("tokens", "토큰"),
)


# 설치 흔적이 있는 AI만 첫 연결 화면에 올린다. 없으면 연결해도 빈 아이콘만 생긴다.
def source_available(source: str) -> bool:
    if source == "claude":
        return (paths.home() / ".claude").is_dir() or bool(paths.claude_desktop_roots())
    if source == "gpt":
        return (paths.home() / ".codex").is_dir()
    if source == "gemini":
        return paths.gemini_root().is_dir()
    if source == "cursor":
        state = paths.cursor_state_db()
        return paths.cursor_projects().is_dir() or (state is not None and state.is_file())
    if source == "grok":
        return paths.grok_root().is_dir()
    return False


def unique_subscriptions(sources: list[str]) -> list[tuple[str, float]]:
    seen: set[str] = set()
    out: list[tuple[str, float]] = []
    for source in sources:
        meta = SOURCE_META.get(source)
        if not meta or source in seen:
            continue
        seen.add(source)
        out.append((meta["subscription_label"], float(meta["subscription"])))
    return out


@dataclass
class AIConnection:
    id: str
    source: str
    name: str
    color_hex: str = DEFAULT_COLOR
    metric_key: str = "session"
    icon_key: str = "app"

    @classmethod
    def create(cls, source: str, color_hex: str) -> AIConnection:
        metric = "week" if source in ("cursor", "grok") else "session"
        return cls(
            id=str(uuid.uuid4()),
            source=source,
            name=SOURCE_META[source]["name"],
            color_hex=color_hex or DEFAULT_COLOR,
            metric_key=metric,
        )


class ConnectionStore:
    @staticmethod
    def path() -> Path:
        return SnapshotIO.directory() / "connections.json"

    @staticmethod
    def load() -> list[AIConnection]:
        try:
            raw = json.loads(ConnectionStore.path().read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return []
        if not isinstance(raw, list):
            return []
        out: list[AIConnection] = []
        for item in raw:
            if not isinstance(item, dict) or item.get("source") not in SOURCE_META:
                continue
            out.append(
                AIConnection(
                    id=str(item.get("id") or uuid.uuid4()),
                    source=item["source"],
                    name=str(item.get("name") or SOURCE_META[item["source"]]["name"]),
                    color_hex=str(item.get("colorHex") or DEFAULT_COLOR),
                    metric_key=str(item.get("metricKey") or "session"),
                    icon_key=str(item.get("iconKey") or "app"),
                )
            )
        return out

    @staticmethod
    def save(connections: list[AIConnection]) -> None:
        path = ConnectionStore.path()
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = [
            {
                "id": c.id,
                "source": c.source,
                "name": c.name,
                "colorHex": c.color_hex,
                "metricKey": c.metric_key,
                "iconKey": c.icon_key,
            }
            for c in connections
        ]
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)


class SettingsStore:
    """Small key/value bag (unit, autostart preference, auto-update)."""

    @staticmethod
    def path() -> Path:
        return SnapshotIO.directory() / "settings.json"

    @staticmethod
    def load() -> dict:
        try:
            raw = json.loads(SettingsStore.path().read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        return raw if isinstance(raw, dict) else {}

    @staticmethod
    def save(data: dict) -> None:
        path = SettingsStore.path()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)

    @staticmethod
    def get(key: str, default):
        return SettingsStore.load().get(key, default)

    @staticmethod
    def set(key: str, value) -> None:
        data = SettingsStore.load()
        data[key] = value
        SettingsStore.save(data)


class IconStore:
    @staticmethod
    def dir() -> Path:
        return SnapshotIO.directory() / "icons"

    @staticmethod
    def path_for(connection_id: str) -> Path:
        return IconStore.dir() / f"{connection_id}.png"

    @staticmethod
    def exists(connection_id: str) -> bool:
        return bool(connection_id) and IconStore.path_for(connection_id).is_file()

    @staticmethod
    def save_square(source: Path, connection_id: str, side: int = 96) -> bool:
        if not connection_id:
            return False
        try:
            from PySide6.QtCore import Qt
            from PySide6.QtGui import QImage
        except ImportError:
            return False
        image = QImage(str(source))
        if image.isNull():
            return False
        scaled = image.scaled(side, side, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                              Qt.TransformationMode.SmoothTransformation)
        x = max(0, (scaled.width() - side) // 2)
        y = max(0, (scaled.height() - side) // 2)
        cropped = scaled.copy(x, y, side, side)
        IconStore.dir().mkdir(parents=True, exist_ok=True)
        return cropped.save(str(IconStore.path_for(connection_id)), "PNG")

    @staticmethod
    def remove(connection_id: str) -> None:
        try:
            IconStore.path_for(connection_id).unlink()
        except OSError:
            pass


_ = asdict
