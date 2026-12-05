"""스냅샷 모델, 표시 문자열, 디스크 저장.

Mac Sources/Shared/Models.swift와 같은 필드 이름을 JSON에 쓴다.
날짜는 로컬 타임존 datetime이다. day key는 DateFormatter.current와 같이 기기 시계를 따른다.
snapshot.json은 위젯·다음 실행이 읽는 캐시다. 원본 로그는 여기에 넣지 않는다.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from . import paths

ISO = "%Y-%m-%dT%H:%M:%S"


def local_now() -> datetime:
    return datetime.now().astimezone()


def day_key(dt: datetime) -> str:
    return dt.astimezone().strftime("%Y-%m-%d")


def parse_day_key(key: str) -> datetime | None:
    try:
        naive = datetime.strptime(key, "%Y-%m-%d")
    except ValueError:
        return None
    return naive.replace(tzinfo=local_now().tzinfo)


def to_iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    return dt.astimezone().isoformat(timespec="seconds")


def from_iso(raw: str | None) -> datetime | None:
    if not raw:
        return None
    text = raw.replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=local_now().tzinfo)
    return dt


@dataclass
class DayUsage:
    date: str
    cost: float = 0.0
    tokens: int = 0
    messages: int = 0


@dataclass
class ModelUsage:
    id: str
    name: str
    cost: float = 0.0
    tokens: int = 0
    messages: int = 0


@dataclass
class LimitWindow:
    id: str
    label: str
    used_fraction: float
    resets_at: datetime | None = None
    as_of: datetime | None = None

    def to_json(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "usedFraction": self.used_fraction,
            "resetsAt": to_iso(self.resets_at),
            "asOf": to_iso(self.as_of),
        }

    @classmethod
    def from_json(cls, raw: dict[str, Any]) -> LimitWindow:
        return cls(
            id=str(raw.get("id") or ""),
            label=str(raw.get("label") or ""),
            used_fraction=float(raw.get("usedFraction") or 0),
            resets_at=from_iso(raw.get("resetsAt")),
            as_of=from_iso(raw.get("asOf")),
        )


@dataclass
class UsageSnapshot:
    generated_at: datetime
    total_cost: float = 0.0
    total_tokens: int = 0
    total_messages: int = 0
    today_cost: float = 0.0
    today_tokens: int = 0
    month_cost: float = 0.0
    month_tokens: int = 0
    week_cost: float = 0.0
    week_tokens: int = 0
    session_cost: float = 0.0
    session_tokens: int = 0
    session_start: datetime | None = None
    session_end: datetime | None = None
    session_max_cost: float | None = None
    session_max_tokens: int | None = None
    provider: str | None = None
    limits: list[LimitWindow] | None = None
    models: list[ModelUsage] = field(default_factory=list)
    days: list[DayUsage] = field(default_factory=list)

    @property
    def day_map(self) -> dict[str, DayUsage]:
        return {d.date: d for d in self.days}

    @property
    def provider_kind(self) -> str:
        return self.provider or "generic"

    @property
    def max_day_cost(self) -> float:
        return max((d.cost for d in self.days), default=0.0)

    @property
    def max_week_cost(self) -> float:
        pts: list[tuple[datetime, float]] = []
        for d in self.days:
            parsed = parse_day_key(d.date)
            if parsed is not None:
                pts.append((parsed, d.cost))
        pts.sort(key=lambda item: item[0])
        best = 0.0
        total = 0.0
        j = 0
        for i, (when, cost) in enumerate(pts):
            total += cost
            while (when - pts[j][0]).total_seconds() > 6.5 * 86400:
                total -= pts[j][1]
                j += 1
            best = max(best, total)
        return best

    def limit_window(self, window_id: str) -> LimitWindow | None:
        if not self.limits:
            return None
        for window in self.limits:
            if window.id == window_id:
                return window
        return None

    # 세션·주간은 프로바이더 한도가 있으면 그 값을 쓴다.
    # Cursor 세션 채움은 5시간 창이 없어서 월간("7d") 한도를 재사용한다.
    # 한도가 없으면 역대 최대 대비다. 오늘은 항상 최고 일간 대비다.
    def fraction(self, metric: str) -> float | None:
        if metric == "session":
            window = self.limit_window("5h")
            if window is not None:
                return window.used_fraction
            if self.provider_kind == "cursor":
                monthly = self.limit_window("7d")
                if monthly is not None:
                    return monthly.used_fraction
            base = self.session_max_cost or 0
            if base <= 0:
                return None
            return self.session_cost / base
        if metric == "today":
            base = self.max_day_cost
            return self.today_cost / base if base > 0 else None
        if metric == "week":
            window = self.limit_window("7d")
            if window is not None:
                return window.used_fraction
            base = self.max_week_cost
            return self.week_cost / base if base > 0 else None
        if metric.startswith("model:"):
            model_id = metric[6:]
            if self.total_cost <= 0:
                return None
            for model in self.models:
                if model.id == model_id:
                    return model.cost / self.total_cost
            return None
        return None

    @property
    def history_range(self) -> tuple[str, str, int] | None:
        keys = sorted(
            d.date for d in self.days if d.tokens > 0 or d.cost > 0 or d.messages > 0
        )
        if not keys:
            return None
        first, last = keys[0], keys[-1]
        a, b = parse_day_key(first), parse_day_key(last)
        if a is None or b is None:
            return None
        span = (b.date() - a.date()).days
        return first, last, span + 1

    @property
    def history_weeks(self) -> int:
        rng = self.history_range
        if rng is None:
            return 24
        first = parse_day_key(rng[0])
        if first is None:
            return 24
        today = local_now().date()
        days = max(1, (today - first.date()).days)
        return min(max(int((days + 7 + 6) // 7), 12), 78)

    @property
    def active_day_count(self) -> int:
        return sum(1 for d in self.days if d.tokens > 0 or d.cost > 0 or d.messages > 0)

    @property
    def average_daily_cost(self) -> float:
        n = self.active_day_count
        return self.total_cost / n if n else 0.0

    @property
    def average_daily_tokens(self) -> int:
        n = self.active_day_count
        return self.total_tokens // n if n else 0


def fmt_cost(value: float) -> str:
    if value >= 10_000:
        return f"${value / 1000:.1f}k"
    if value >= 1000:
        return f"${value / 1000:.2f}k"
    if value >= 100:
        return f"${value:.0f}"
    if value >= 10:
        return f"${value:.1f}"
    return f"${value:.2f}"


def fmt_tokens(n: int) -> str:
    value = float(n)
    if value >= 1_000_000_000:
        return f"{value / 1_000_000_000:.2f}B"
    if value >= 1_000_000:
        return f"{value / 1_000_000:.1f}M"
    if value >= 1_000:
        return f"{value / 1_000:.1f}K"
    return str(n)


def fmt_percent(fraction: float) -> str:
    return f"{fraction * 100:.0f}%"


_WEEKDAYS = "월화수목금토일"


def fmt_day_key(key: str) -> str:
    parsed = parse_day_key(key)
    if parsed is None:
        return key
    return f"{parsed.year}. {parsed.month}. {parsed.day}"


def pretty_day(key: str) -> str:
    parsed = parse_day_key(key)
    if parsed is None:
        return key
    weekday = _WEEKDAYS[parsed.weekday()]
    return f"{parsed.month}월 {parsed.day}일 ({weekday})"


def fmt_remaining(when: datetime) -> str:
    mins = max(0, int((when - local_now()).total_seconds() // 60))
    if mins >= 1440:
        return f"{mins // 1440}일 {(mins % 1440) // 60}시간"
    if mins >= 60:
        return f"{mins // 60}시간 {mins % 60}분"
    return f"{mins}분"


def fmt_ago(when: datetime) -> str:
    mins = max(0, int((local_now() - when).total_seconds() // 60))
    if mins < 1:
        return "방금"
    if mins < 60:
        return f"{mins}분 전"
    if mins < 1440:
        return f"{mins // 60}시간 전"
    return f"{mins // 1440}일 전"


def pretty_model_name(model_id: str) -> str:
    parts = model_id.split("-")
    if not parts or parts == [""]:
        return model_id
    if parts[0].lower() == "claude":
        rest = parts[1:]
        if not rest:
            return model_id
        family = rest[0][:1].upper() + rest[0][1:]
        nums = [p for p in rest[1:] if p.isdigit()]
        if not nums:
            return family
        return f"{family} {'.'.join(nums)}"
    noise = {"preview", "latest", "exp", "001", "002"}
    kept = [p for p in parts if p.lower() not in noise]
    words = []
    for part in kept or parts:
        if part.lower() == "gpt":
            words.append("GPT")
        elif part[:1].isdigit():
            words.append(part)
        else:
            words.append(part[:1].upper() + part[1:])
    return " ".join(words)


def metric_title(metric: str, snapshot: UsageSnapshot | None) -> str:
    titles = {
        "total": "전체 사용량",
        "today": "오늘 사용량",
        "week": "주간 사용량",
        "session": "세션 사용량",
    }
    if metric in titles:
        return titles[metric]
    if metric.startswith("model:"):
        model_id = metric[6:]
        name = model_id
        if snapshot:
            for model in snapshot.models:
                if model.id == model_id:
                    name = model.name
                    break
        return f"{name} 사용량"
    return "세션 사용량"


# --- persistence -----------------------------------------------------------


def _snapshot_to_json(snap: UsageSnapshot) -> dict[str, Any]:
    return {
        "generatedAt": to_iso(snap.generated_at),
        "totalCost": snap.total_cost,
        "totalTokens": snap.total_tokens,
        "totalMessages": snap.total_messages,
        "todayCost": snap.today_cost,
        "todayTokens": snap.today_tokens,
        "monthCost": snap.month_cost,
        "monthTokens": snap.month_tokens,
        "weekCost": snap.week_cost,
        "weekTokens": snap.week_tokens,
        "sessionCost": snap.session_cost,
        "sessionTokens": snap.session_tokens,
        "sessionStart": to_iso(snap.session_start),
        "sessionEnd": to_iso(snap.session_end),
        "sessionMaxCost": snap.session_max_cost,
        "sessionMaxTokens": snap.session_max_tokens,
        "provider": snap.provider,
        "limits": None if snap.limits is None else [w.to_json() for w in snap.limits],
        "models": [asdict(m) for m in snap.models],
        "days": [asdict(d) for d in snap.days],
    }


def _snapshot_from_json(raw: dict[str, Any]) -> UsageSnapshot:
    limits = raw.get("limits")
    return UsageSnapshot(
        generated_at=from_iso(raw.get("generatedAt")) or local_now(),
        total_cost=float(raw.get("totalCost") or 0),
        total_tokens=int(raw.get("totalTokens") or 0),
        total_messages=int(raw.get("totalMessages") or 0),
        today_cost=float(raw.get("todayCost") or 0),
        today_tokens=int(raw.get("todayTokens") or 0),
        month_cost=float(raw.get("monthCost") or 0),
        month_tokens=int(raw.get("monthTokens") or 0),
        week_cost=float(raw.get("weekCost") or 0),
        week_tokens=int(raw.get("weekTokens") or 0),
        session_cost=float(raw.get("sessionCost") or 0),
        session_tokens=int(raw.get("sessionTokens") or 0),
        session_start=from_iso(raw.get("sessionStart")),
        session_end=from_iso(raw.get("sessionEnd")),
        session_max_cost=raw.get("sessionMaxCost"),
        session_max_tokens=raw.get("sessionMaxTokens"),
        provider=raw.get("provider"),
        limits=None if limits is None else [LimitWindow.from_json(w) for w in limits],
        models=[
            ModelUsage(
                id=m.get("id", ""),
                name=m.get("name", ""),
                cost=float(m.get("cost") or 0),
                tokens=int(m.get("tokens") or 0),
                messages=int(m.get("messages") or 0),
            )
            for m in raw.get("models") or []
        ],
        days=[
            DayUsage(
                date=d.get("date", ""),
                cost=float(d.get("cost") or 0),
                tokens=int(d.get("tokens") or 0),
                messages=int(d.get("messages") or 0),
            )
            for d in raw.get("days") or []
        ],
    )


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _read_json(path: Path) -> Any | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


class SnapshotIO:
    @staticmethod
    def directory() -> Path:
        return paths.support_dir()

    @staticmethod
    def save(snapshot: UsageSnapshot) -> None:
        _write_json(SnapshotIO.directory() / "snapshot.json", _snapshot_to_json(snapshot))

    @staticmethod
    def load() -> UsageSnapshot | None:
        raw = _read_json(SnapshotIO.directory() / "snapshot.json")
        if not isinstance(raw, dict):
            return None
        return _snapshot_from_json(raw)

    @staticmethod
    def save_payload(payload: dict[str, Any]) -> None:
        _write_json(SnapshotIO.directory() / "widget-data.json", payload)

    @staticmethod
    def save_widget_configs(configs: dict[str, Any]) -> None:
        _write_json(SnapshotIO.directory() / "widget-config.json", configs)

    @staticmethod
    def load_widget_configs() -> dict[str, Any]:
        raw = _read_json(SnapshotIO.directory() / "widget-config.json")
        return raw if isinstance(raw, dict) else {}


