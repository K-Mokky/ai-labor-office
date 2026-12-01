"""설치 페이지 버전 확인과 exe 교체.

기준은 https://ai-labor-office.mokky.store/latest.json 이다.
받은 exe는 지금 실행 중인 파일 옆으로 받고, 종료 뒤에 헬퍼가 교체한다.
연결·스냅샷은 %APPDATA%\\AI Labor Office 에 있으므로 교체해도 남지 않는다.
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
    dest = installer_path(current, str(info.get("version") or "new"))
    helper = Path(tempfile.gettempdir()) / "ai-labor-office-update.cmd"
    try:
        dest.write_bytes(blob)
        helper.write_text(helper_script(dest, current), encoding="utf-8")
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


def installer_path(current: Path, version: str) -> Path:
    """업데이트에 쓸 exe. 버전마다 이름이 달라서 그 버전 파일만 다룬다."""
    return current.with_name(f"{current.stem}-{version}.update.exe")


def helper_script(dest: Path, current: Path) -> str:
    """앱 종료를 기다려 설치 파일을 실행 파일 자리로 옮긴다.

    move는 설치 파일을 소비하므로, 교체가 끝나면 이 버전의 설치 파일만 사라진다.
    이전 exe가 아직 잠겨 있으면 최대 약 30초 동안 다시 시도한다. 끝내 실패하면
    업데이트가 끝난 게 아니므로 설치 파일을 두고 기존 앱을 다시 띄운다.
    """
    return (
        "@echo off\r\n"
        "set tries=0\r\n"
        ":retry\r\n"
        "ping -n 3 127.0.0.1 >nul\r\n"
        f'move /Y "{dest}" "{current}" >nul 2>&1 && goto launch\r\n'
        "set /a tries+=1\r\n"
        "if %tries% lss 15 goto retry\r\n"
        ":launch\r\n"
        f'start "" "{current}"\r\n'
        'del "%~f0"\r\n'
    )


def open_release(info: dict) -> None:
    url = info.get("url") or PAGE
    if isinstance(url, str) and url:
        webbrowser.open(url)
