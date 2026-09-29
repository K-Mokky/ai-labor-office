"""데이터가 있는 경로.

Mac 앱은 `~/Library/Application Support`와 `~/.도구`를 읽는다.
Windows에서는 같은 제품이 `%APPDATA%`, `%LOCALAPPDATA%`, `%USERPROFILE%`에 있다.
이 파일을 macOS/Linux에서 실행하면 Unix 경로를 써서 로더를 검증할 수 있다.
앱이 직접 쓰는 파일(연결, 스냅샷, oauth)은 `support_dir()` 한곳에만 둔다.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path


def home() -> Path:
    return Path.home()


def is_windows() -> bool:
    return sys.platform == "win32"


def appdata() -> Path:
    if is_windows():
        raw = os.environ.get("APPDATA")
        if raw:
            return Path(raw)
        return home() / "AppData" / "Roaming"
    return home() / "Library" / "Application Support"


def localappdata() -> Path:
    if is_windows():
        raw = os.environ.get("LOCALAPPDATA")
        if raw:
            return Path(raw)
        return home() / "AppData" / "Local"
    return home() / "Library" / "Application Support"


def support_dir() -> Path:
    """App-owned storage: connections, snapshots, oauth tokens, custom icons."""
    return appdata() / "AI Labor Office"


def _first_existing(candidates: list[Path]) -> Path | None:
    for path in candidates:
        if path.exists():
            return path
    return None


def claude_projects() -> Path:
    return home() / ".claude" / "projects"


def claude_credentials() -> Path:
    return home() / ".claude" / ".credentials.json"


def gjc_stats_db() -> Path:
    return home() / ".gjc" / "stats.db"


def gjc_sessions() -> Path:
    return home() / ".gjc" / "agent" / "sessions"


def gjc_agent_db() -> Path:
    return home() / ".gjc" / "agent" / "agent.db"


def codex_sessions() -> Path:
    return home() / ".codex" / "sessions"


def gemini_tmp() -> Path:
    return home() / ".gemini" / "tmp"


def grok_root() -> Path:
    return home() / ".grok"


def cursor_projects() -> Path:
    return home() / ".cursor" / "projects"


def cursor_tracking_db() -> Path:
    return home() / ".cursor" / "ai-tracking" / "ai-code-tracking.db"


def cursor_state_db() -> Path | None:
    """Cursor IDE global state. Windows keeps this under %APPDATA%\\Cursor."""
    candidates = [
        appdata() / "Cursor" / "User" / "globalStorage" / "state.vscdb",
        localappdata() / "Cursor" / "User" / "globalStorage" / "state.vscdb",
        home() / "Library" / "Application Support" / "Cursor" / "User" / "globalStorage" / "state.vscdb",
        home() / ".config" / "Cursor" / "User" / "globalStorage" / "state.vscdb",
    ]
    found = _first_existing(candidates)
    return found if found is not None else candidates[0]
