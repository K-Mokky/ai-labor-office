"""로그인 시 자동 실행.

Windows Startup 폴더에 `AI Labor Office.lnk`를 만든다.
레지스트리 Run 키는 쓰지 않는다. 바로가기는 shell:startup에서 보이고 지우기 쉽다.
frozen exe면 자기 자신을, 소스 실행이면 `python main.py`를 가리킨다.
win32com이 없으면 PowerShell의 WScript.Shell로 같은 바로가기를 만든다.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path


def _startup_dir() -> Path:
    appdata = os.environ.get("APPDATA")
    base = Path(appdata) if appdata else Path.home() / "AppData" / "Roaming"
    return base / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"


def shortcut_path() -> Path:
    return _startup_dir() / "AI Labor Office.lnk"


def is_enabled() -> bool:
    if sys.platform != "win32":
        return False
    return shortcut_path().is_file()


# frozen이든 소스 실행이든 실행 파일은 sys.executable이다.
# 소스 실행만 main.py를 인자로 붙인다.
def _target() -> str:
    if getattr(sys, "frozen", False):
        return sys.executable
    return sys.executable


def _arguments() -> str:
    if getattr(sys, "frozen", False):
        return ""
    main = Path(__file__).resolve().parents[2] / "main.py"
    return f'"{main}"'


def set_enabled(on: bool) -> bool:
    if sys.platform != "win32":
        return False
    path = shortcut_path()
    if not on:
        try:
            path.unlink()
        except OSError:
            pass
        return not path.exists()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        import win32com.client  # type: ignore
    except Exception:
        return _write_powershell_shortcut(path)
    try:
        shell = win32com.client.Dispatch("WScript.Shell")
        link = shell.CreateShortcut(str(path))
        link.TargetPath = _target()
        link.Arguments = _arguments()
        link.WorkingDirectory = str(Path(_target()).parent)
        link.WindowStyle = 7
        link.Description = "AI 노동청"
        link.Save()
    except Exception:
        return _write_powershell_shortcut(path)
    return path.is_file()


def _write_powershell_shortcut(path: Path) -> bool:
    import subprocess

    target = _target().replace("'", "''")
    args = _arguments().replace("'", "''")
    dest = str(path).replace("'", "''")
    work = str(Path(_target()).parent).replace("'", "''")
    script = (
        "$s = New-Object -ComObject WScript.Shell; "
        f"$l = $s.CreateShortcut('{dest}'); "
        f"$l.TargetPath = '{target}'; "
        f"$l.Arguments = '{args}'; "
        f"$l.WorkingDirectory = '{work}'; "
        "$l.WindowStyle = 7; "
        "$l.Description = 'AI 노동청'; "
        "$l.Save()"
    )
    try:
        subprocess.run(
            ["powershell", "-NoProfile", "-Command", script],
            check=True,
            capture_output=True,
            timeout=20,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return path.is_file()
