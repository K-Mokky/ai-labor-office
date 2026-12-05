"""데이터가 있는 경로.

Mac 앱은 `~/Library/Application Support`와 `~/.도구`를 읽는다.
Windows에서는 같은 제품이 `%APPDATA%`, `%LOCALAPPDATA%`, `%USERPROFILE%`에 있다.
이 파일을 macOS/Linux에서 실행하면 Unix 경로를 써서 로더를 검증할 수 있다.
앱이 직접 쓰는 파일(연결, 스냅샷, 아이콘)은 `support_dir()` 한곳에만 둔다.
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
    """App-owned storage: connections, snapshots, custom icons."""
    return appdata() / "AI Labor Office"


def _first_existing(candidates: list[Path]) -> Path | None:
    for path in candidates:
        if path.exists():
            return path
    return None


def claude_projects() -> Path:
    return home() / ".claude" / "projects"


def gjc_sessions() -> Path:
    """GJC(Gajae Code) 세션 기록. 모든 OS에서 홈 아래 같은 위치다."""
    return home() / ".gjc" / "agent" / "sessions"


def claude_credentials() -> Path:
    return home() / ".claude" / ".credentials.json"


def claude_desktop_roots() -> list[Path]:
    """Claude 앱 데이터 폴더. 표준 설치, LocalAppData, MSIX 가상화, 3P 모드."""
    roots = [appdata() / "Claude", localappdata() / "Claude", localappdata() / "Claude-3p"]
    packages = localappdata() / "Packages"
    if packages.is_dir():
        for package in packages.iterdir():
            if package.name.lower().startswith("claude"):
                roots.append(package / "LocalCache" / "Roaming" / "Claude")
    return [root for root in dict.fromkeys(roots) if root.is_dir()]


def gemini_root() -> Path:
    return home() / ".gemini"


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
