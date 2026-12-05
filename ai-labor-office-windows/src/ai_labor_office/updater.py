"""설치 페이지 버전 확인과 exe 교체.

기준은 https://ai-labor-office.mokky.store/latest.json 이다.
받은 exe는 ML-DSA-65(FIPS 204) 서명을 내장 공개키로 검증한 뒤에만
지금 실행 중인 파일 옆으로 쓰고, 종료 뒤에 헬퍼가 교체한다.
서명 형식은 tools/release_sign.py와 같아야 한다.
연결·스냅샷은 %APPDATA%\\AI Labor Office 에 있으므로 교체해도 남지 않는다.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import urllib.request
import webbrowser
from pathlib import Path
from urllib.parse import urljoin

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric import mldsa

PAGE = "https://ai-labor-office.mokky.store/latest.json"

# 업데이트 서명 공개키(ML-DSA-65). 개인키는 릴리스 담당자만 오프라인으로 가진다.
UPDATE_PUBLIC_KEY = base64.b64decode(
    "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"
)
UPDATE_CONTEXT = b"ai-labor-office/update/v1"


def signed_message(platform: str, version: str, blob: bytes) -> bytes:
    return f"{platform}\n{version}\n{hashlib.sha512(blob).hexdigest()}\n".encode()


def verify_update(blob: bytes, version: str, signature: str, public_key: bytes = UPDATE_PUBLIC_KEY) -> bool:
    """latest.json의 windows 서명이 이 파일·버전에 대한 것인지 확인한다."""
    try:
        sig = base64.b64decode(signature, validate=True)
        key = mldsa.MLDSA65PublicKey.from_public_bytes(public_key)
        key.verify(sig, signed_message("windows", version, blob), context=UPDATE_CONTEXT)
    except (InvalidSignature, binascii.Error, ValueError):
        return False
    return True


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
    """페이지 버전이 더 크면 {'tag', 'version', 'url', 'signature'}를 돌려준다."""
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
    signatures = payload.get("signatures")
    signature = signatures.get("windows") if isinstance(signatures, dict) else None
    return {
        "tag": tag,
        "version": ".".join(map(str, latest)),
        "url": url,
        "signature": signature if isinstance(signature, str) else None,
    }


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
    signature = info.get("signature")
    if not isinstance(signature, str) or not signature:
        return "설치 페이지에 업데이트 서명이 없어 설치하지 않았습니다"
    if not verify_update(blob, str(info.get("version") or ""), signature):
        return "업데이트 서명이 맞지 않아 설치하지 않았습니다"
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
