"""이벤트 목록을 트레이·창이 그리는 UsageSnapshot으로 만든다.

오늘/주간/세션 합계, 모델별 합, 5시간 세션 블록을 여기서 계산한다.
세션 블록은 이벤트를 시간순으로 묶어, 직전 블록 시작·마지막 이벤트와 5시간 안이면 같은 블록이다.
한도 창은 프로바이더별로 하나만 붙인다. Claude/GPT/Grok/Cursor 외에는 로컬 최댓값 대비다.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from .connections import SOURCE_META
from .loaders import LimitWindowLite, UsageEvent
from .models import DayUsage, LimitWindow, ModelUsage, UsageSnapshot, day_key, pretty_model_name
from .pricing import dominant_provider


def _to_window(lite: LimitWindowLite) -> LimitWindow:
    return LimitWindow(lite.id, lite.label, lite.used_fraction, lite.resets_at, lite.as_of)


# preferred_provider가 있으면 비용이 더 큰 다른 모델을 무시한다.
# 한 연결은 한 프로바이더 한도만 표시하기 때문이다.
def aggregate(
    events: list[UsageEvent],
    now: datetime | None = None,
    *,
    claude_limits: list[LimitWindow] | None = None,
    gpt_limits: list[LimitWindowLite] | None = None,
    grok_limits: list[LimitWindow] | None = None,
    cursor_limits: list[LimitWindow] | None = None,
    preferred_provider: str | None = None,
) -> UsageSnapshot:
    now = now or datetime.now().astimezone()
    today = day_key(now)
    week_start = (now.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=6))

    total_cost = today_cost = week_cost = 0.0
    total_tokens = today_tokens = week_tokens = total_messages = 0
    days: dict[str, DayUsage] = {}
    models: dict[str, ModelUsage] = {}

    for event in events:
        total_cost += event.cost
        total_tokens += event.tokens
        total_messages += 1
        key = day_key(event.ts)
        day = days.get(key) or DayUsage(key)
        day.cost += event.cost
        day.tokens += event.tokens
        day.messages += 1
        days[key] = day
        if key == today:
            today_cost += event.cost
            today_tokens += event.tokens
        if event.ts >= week_start:
            week_cost += event.cost
            week_tokens += event.tokens
        model = models.get(event.model) or ModelUsage(event.model, pretty_model_name(event.model))
        model.cost += event.cost
        model.tokens += event.tokens
        model.messages += 1
        models[event.model] = model

    block_len = 5 * 3600
    sorted_events = sorted(events, key=lambda e: e.ts)
    blocks: list[dict] = []
    for event in sorted_events:
        if blocks:
            last = blocks[-1]
            if (event.ts - last["start"]).total_seconds() < block_len and (
                event.ts - last["last"]
            ).total_seconds() < block_len:
                last["cost"] += event.cost
                last["tokens"] += event.tokens
                last["last"] = event.ts
                continue
        start = event.ts.replace(minute=0, second=0, microsecond=0)
        blocks.append({"start": start, "cost": event.cost, "tokens": event.tokens, "last": event.ts})

    session_cost = 0.0
    session_tokens = 0
    session_start = None
    session_end = None
    active = False
    if blocks:
        last = blocks[-1]
        end = last["start"] + timedelta(seconds=block_len)
        if now < end and (now - last["last"]).total_seconds() < block_len:
            session_cost = last["cost"]
            session_tokens = last["tokens"]
            session_start = last["start"]
            session_end = end
            active = True
    history = blocks[:-1] if active else blocks
    session_max_cost = max((b["cost"] for b in history), default=0.0)
    session_max_tokens = max((b["tokens"] for b in history), default=0)

    provider = preferred_provider or dominant_provider(events)
    quota: list[LimitWindow] = []
    if provider == "claude":
        quota = list(claude_limits or [])
    elif provider == "gpt":
        quota = [_to_window(w) for w in (gpt_limits or [])]
    elif provider == "grok":
        quota = list(grok_limits or [])
    elif provider == "cursor":
        quota = list(cursor_limits or [])

    return UsageSnapshot(
        generated_at=now,
        total_cost=total_cost,
        total_tokens=total_tokens,
        total_messages=total_messages,
        today_cost=today_cost,
        today_tokens=today_tokens,
        week_cost=week_cost,
        week_tokens=week_tokens,
        session_cost=session_cost,
        session_tokens=session_tokens,
        session_start=session_start,
        session_end=session_end,
        session_max_cost=session_max_cost,
        session_max_tokens=session_max_tokens,
        provider=provider,
        limits=quota or None,
        models=sorted(models.values(), key=lambda m: m.cost, reverse=True),
        days=sorted(days.values(), key=lambda d: d.date),
    )


def preferred_for(source: str | None) -> str | None:
    if not source:
        return None
    return SOURCE_META.get(source, {}).get("fallback")
