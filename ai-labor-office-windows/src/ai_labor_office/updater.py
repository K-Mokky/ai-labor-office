"""설치 페이지 버전 확인과 exe 교체.

기준은 https://ai-labor-office.mokky.store/latest.json 이다.
받은 exe는 지금 실행 중인 파일 옆으로 받고, 종료 뒤에 헬퍼가 교체한다.
연결·oauth·스냅샷은 %APPDATA%\\AI Labor Office 에 있으므로 교체해도 남지 않는다.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import urllib.request
import webbrowser
from pathlib import Path
from urllib.parse import urljoin

PAGE = "https://ai-labor-office.mokky.store/latest.json"


def parse_version(raw: str) -> list[int] | None:
    stripped = raw.strip()
    if stripped[:1] in ("v", "V"):
        stripped = stripped[1:]
    parts = stripped.split(".")
    ints: list[int] = []
    for part in parts:
        if not part.isdigit():
            return None
        ints.append(int(part))
    return ints or None


def is_newer(a: list[int], b: list[int]) -> bool:
    for i in range(max(len(a), len(b))):
        x = a[i] if i < len(a) else 0
        y = b[i] if i < len(b) else 0
        if x != y:
            return x > y
    return False


# 네트워크 실패는 업데이트 없음으로 본다. 트레이를 멈추지 않기 위해서다.
def check(current: str) -> dict | None:
    """페이지 버전이 더 크면 {'tag', 'version', 'url'}을 돌려준다."""
    req = urllib.request.Request(
        PAGE, headers={"Accept": "application/json", "User-Agent": "ai-labor-office"}
    )
    try:
        with urllib.request.urlopen(req, timeout=12) as resp:
            payload = json.loads(resp.read())
    except (OSError, json.JSONDecodeError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    version = str(payload.get("version") or payload.get("tag") or "")
    latest = parse_version(version)
    mine = parse_version(current)
    if not latest or not mine or not is_newer(latest, mine):
        return None
    tag = str(payload.get("tag") or f"v{version}")
    windows = payload.get("windows")
    url = urljoin(PAGE, windows) if isinstance(windows, str) and windows else None
    return {"tag": tag, "version": version, "url": url}


def install(info: dict) -> str | None:
    """exe를 내려받아 종료 후 교체한다. 계정 파일은 건드리지 않는다.

    frozen이 아니면 설치 페이지를 연다. 반환값은 실패 메시지다.
    """
    if not getattr(sys, "frozen", False):
        open_release(info)
        return None
    url = info.get("url")
    if not isinstance(url, str) or not url:
        return "설치 페이지에 Windows 파일이 없습니다"
    try:
        with urllib.request.urlopen(url, timeout=120) as resp:
            blob = resp.read()
    except OSError as exc:
        return f"다운로드 실패: {exc}"
    if len(blob) < 100_000:
        return "받은 파일이 너무 작습니다"
    current = Path(sys.executable)
    dest = current.with_name(current.stem + ".new.exe")
    helper = Path(tempfile.gettempdir()) / "ai-labor-office-update.cmd"
    try:
        dest.write_bytes(blob)
        helper.write_text(
            "@echo off\r\n"
            "ping -n 3 127.0.0.1 >nul\r\n"
            f'move /Y "{dest}" "{current}"\r\n'
            f'start "" "{current}"\r\n'
            'del "%~f0"\r\n',
            encoding="utf-8",
        )
    except OSError as exc:
        return f"업데이트 파일을 쓰지 못했습니다: {exc}"
    subprocess.Popen(
        ["cmd", "/c", str(helper)],
        cwd=str(current.parent),
        creationflags=getattr(subprocess, "DETACHED_PROCESS", 0)
        | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
        close_fds=True,
    )
    os._exit(0)


def open_release(info: dict) -> None:
    url = info.get("url") or PAGE
    if isinstance(url, str) and url:
        webbrowser.open(url)
