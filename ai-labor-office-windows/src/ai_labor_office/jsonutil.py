"""로그 파서가 공유하는 JSON·시간 변환.

깨진 줄은 None이다. 한 줄이 반만 써진 jsonl은 그 줄만 건너뛴다.
ISO 시각은 로컬 타임존으로 맞춘다. 타임존이 없으면 지금 머신의 오프셋을 붙인다.
epoch는 1e12보다 크면 밀리초로 본다.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any


def parse_json(raw: str | bytes) -> Any | None:
    try:
        if isinstance(raw, str):
            return json.loads(raw)
        return json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError, TypeError):
        return None


def as_int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str):
        try:
            return int(float(value))
        except ValueError:
            return default
    return default


def as_float(value: Any) -> float | None:
    if isinstance(value, bool):
        return float(value)
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            return None
    return None


# 소수점 아래 6자리만 남긴다. fromisoformat은 그 이상을 거절하는 버전이 있다.
def parse_iso(raw: str | None) -> datetime | None:
    if not raw:
        return None
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    if "." in text:
        head, tail = text.split(".", 1)
        frac = []
        rest = []
        for i, ch in enumerate(tail):
            if ch.isdigit() and not rest:
                frac.append(ch)
            else:
                rest = list(tail[i:])
                break
        frac_s = "".join(frac)[:6]
        text = head + (("." + frac_s) if frac_s else "") + "".join(rest)
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.now().astimezone().tzinfo)
    return dt.astimezone()


def parse_epoch_ms(value: Any) -> datetime | None:
    n = as_float(value)
    if n is None or n <= 0:
        return None
    seconds = n / 1000 if n > 1_000_000_000_000 else n
    return datetime.fromtimestamp(seconds, tz=timezone.utc).astimezone()


def iter_jsonl(text: str):
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        obj = parse_json(line)
        if isinstance(obj, dict):
            yield obj
