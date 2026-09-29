"""공개 API 단가 추정. Mac `UsageStore.estimateCost`와 같은 표다.

단위는 100만 토큰당 달러 (input, output, cache read, cache write)다.
구독 한도·크레딧과는 다른 미터라, 화면에 같이 보여도 합산하지 않는다.
모델 문자열이 안 맞으면 Sonnet 단가(3 / 15 / 0.3 / 3.75)를 기본값으로 쓴다.
"""

from __future__ import annotations


# (input, output, cache_read, cache_write) USD / 1M tokens.
# 표는 UsageStore.estimateCost와 같게 유지한다. 한쪽만 바꾸면 두 앱의 금액이 갈라진다.
def estimate_cost(model: str, input_tokens: int, output: int, cache_read: int, cache_write: int) -> float:
    m = (model or "").lower()
    if (
        "gpt" in m
        or "codex" in m
        or m.startswith("o1")
        or m.startswith("o3")
        or m.startswith("o4")
    ):
        i, o, cr, cw = 1.25, 10, 0.125, 0
    elif "gemini" in m:
        i, o, cr, cw = (0.3, 2.5, 0.03, 0) if "flash" in m else (1.25, 10, 0.125, 0)
    elif "grok" in m:
        if "mini" in m:
            i, o, cr, cw = 0.3, 0.5, 0.03, 0
        elif "4.6" in m or "4.5" in m:
            i, o, cr, cw = 2, 6, 0.5, 0
        elif "4.20" in m or "4.3" in m:
            i, o, cr, cw = 1.25, 2.5, 0.2, 0
        elif "build" in m:
            i, o, cr, cw = 1, 2, 0.2, 0
        else:
            i, o, cr, cw = 2, 6, 0.5, 0
    elif "composer" in m or "cursor" in m:
        i, o, cr, cw = 1.25, 10, 0.125, 0
    elif "opus" in m:
        i, o, cr, cw = 15, 75, 1.5, 18.75
    elif "haiku" in m:
        i, o, cr, cw = 0.8, 4, 0.08, 1
    else:
        i, o, cr, cw = 3, 15, 0.3, 3.75
    return (
        input_tokens * i + output * o + cache_read * cr + cache_write * cw
    ) / 1_000_000


def detect_provider(provider: str | None, model: str | None) -> str:
    p = (provider or "").lower()
    m = (model or "").lower()
    if "copilot" in p:
        return "copilot"
    if "cursor" in p or "composer" in m or "cursor" in m:
        return "cursor"
    if "xai" in p or "x-ai" in p or "grok" in p or "grok" in m:
        return "grok"
    if "anthropic" in p or "claude" in p or "claude" in m:
        return "claude"
    if "google" in p or "gemini" in p or "gemini" in m:
        return "gemini"
    if (
        "openai" in p
        or "gpt" in p
        or "codex" in p
        or m.startswith("gpt")
        or m.startswith("o1")
        or m.startswith("o3")
        or m.startswith("o4")
        or "codex" in m
    ):
        return "gpt"
    return "generic"


def dominant_provider(events: list) -> str:
    if not events:
        return "generic"
    cost: dict[str, float] = {}
    count: dict[str, int] = {}
    for event in events:
        kind = detect_provider(event.provider, event.model)
        cost[kind] = cost.get(kind, 0) + max(event.cost, 0)
        count[kind] = count.get(kind, 0) + 1
    best = max(cost.items(), key=lambda item: item[1], default=None)
    if best and best[1] > 0:
        return best[0]
    best_count = max(count.items(), key=lambda item: item[1], default=None)
    return best_count[0] if best_count else "generic"
