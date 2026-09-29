"""GitHub Releases 최신 태그 확인.

Windows는 실행 중인 exe를 덮어쓰지 않는다. 더 새 릴리스가 있으면 페이지 URL만 연다.
asset_url은 zip/exe/msi 중 노동청 이름 또는 exe를 고르고, 없으면 html_url을 쓴다.
"""

from __future__ import annotations

import json
import urllib.request
import webbrowser

REPO = "K-Mokky/ai-labor-office"
RELEASES = f"https://api.github.com/repos/{REPO}/releases/latest"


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
    """Return {'tag', 'url', 'html'} when a newer release exists, else None."""
    req = urllib.request.Request(RELEASES, headers={"Accept": "application/vnd.github+json", "User-Agent": "ai-labor-office"})
    try:
        with urllib.request.urlopen(req, timeout=12) as resp:
            payload = json.loads(resp.read())
    except (OSError, json.JSONDecodeError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    tag = str(payload.get("tag_name") or "")
    latest = parse_version(tag)
    mine = parse_version(current)
    if not latest or not mine or not is_newer(latest, mine):
        return None
    asset_url = None
    for asset in payload.get("assets") or []:
        if not isinstance(asset, dict):
            continue
        name = str(asset.get("name") or "").lower()
        if name.endswith((".zip", ".exe", ".msi")) and "labor" in name or name.endswith(".exe"):
            asset_url = asset.get("browser_download_url")
            break
    return {
        "tag": tag,
        "url": asset_url or payload.get("html_url"),
        "html": payload.get("html_url"),
    }


def open_release(info: dict) -> None:
    url = info.get("html") or info.get("url")
    if isinstance(url, str) and url:
        webbrowser.open(url)
