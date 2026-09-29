"""Behavior shared with the macOS app: pricing, percents, parsers, aggregation."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ai_labor_office.aggregate import aggregate
from ai_labor_office.desktop import default_widget, normalize_config
from ai_labor_office.jsonutil import parse_iso
from ai_labor_office.loaders import (
    LimitWindowLite,
    UsageEvent,
    _codex_windows,
    _grok_build_tokens,
    _parse_codex_rollout,
)
from ai_labor_office.models import UsageSnapshot, fmt_cost, fmt_percent, fmt_tokens, pretty_model_name
from ai_labor_office.pricing import detect_provider, estimate_cost
from ai_labor_office.updater import is_newer, parse_version
from ai_labor_office.agent_apps import load_copilot


def _now() -> datetime:
    return datetime(2026, 9, 29, 14, 0, tzinfo=timezone(timedelta(hours=9)))


class FormatTests(unittest.TestCase):
    def test_cost_and_tokens(self) -> None:
        self.assertEqual(fmt_cost(3.42), "$3.42")
        self.assertEqual(fmt_cost(12.34), "$12.3")
        self.assertEqual(fmt_cost(188), "$188")
        self.assertEqual(fmt_cost(1500), "$1.50k")
        self.assertEqual(fmt_tokens(840_000), "840.0K")
        self.assertEqual(fmt_tokens(8_400_000), "8.4M")
        self.assertEqual(fmt_percent(0.96), "96%")

    def test_pretty_model(self) -> None:
        self.assertEqual(pretty_model_name("claude-opus-4-8"), "Opus 4.8")
        self.assertEqual(pretty_model_name("claude-fable-5"), "Fable 5")
        self.assertEqual(pretty_model_name("gpt-5.2-codex"), "GPT 5.2 Codex")

    def test_version(self) -> None:
        self.assertEqual(parse_version("v0.0.1"), [0, 0, 1])
        self.assertTrue(is_newer([0, 0, 2], [0, 0, 1]))
        self.assertFalse(is_newer([0, 0, 1], [2, 9]))
        self.assertEqual(parse_version("v2.9"), [2, 9])
        self.assertIsNone(parse_version("v2.9-beta"))
        self.assertTrue(is_newer([2, 10], [2, 9]))
        self.assertFalse(is_newer([2, 9], [2, 9, 1]))


class PricingTests(unittest.TestCase):
    def test_opus_cache(self) -> None:
        cost = estimate_cost("claude-opus-4-8", 1_000_000, 0, 1_000_000, 0)
        self.assertAlmostEqual(cost, 15 + 1.5)

    def test_detect_cursor_wins_over_model(self) -> None:
        self.assertEqual(detect_provider("cursor", "claude-opus-4-8"), "cursor")
        self.assertEqual(detect_provider("anthropic", "claude-sonnet-5"), "claude")
        self.assertEqual(detect_provider("", "grok-4"), "grok")


class AggregateTests(unittest.TestCase):
    def test_session_block_and_provider_quota(self) -> None:
        now = _now()
        events = [
            UsageEvent(now - timedelta(hours=1), "claude-opus-4-8", 1000, 2.0, "anthropic"),
            UsageEvent(now - timedelta(hours=10), "claude-opus-4-8", 500, 9.0, "anthropic"),
        ]
        limits = [
            LimitWindowLite("5h", "Claude 5 Hour", 0.42, now + timedelta(hours=3), now),
        ]
        snap = aggregate(events, now, gpt_limits=limits, preferred_provider="claude")
        self.assertEqual(snap.session_cost, 2.0)
        self.assertIsNone(snap.limits)  # GPT windows must not attach to a Claude snapshot
        snap = aggregate(events, now, claude_limits=[], preferred_provider="claude")
        # local fallback: live block excluded from the max baseline
        self.assertAlmostEqual(snap.session_max_cost or 0, 9.0)
        self.assertAlmostEqual(snap.fraction("session") or 0, 2.0 / 9.0)

    def test_week_uses_provider_window(self) -> None:
        now = _now()
        events = [UsageEvent(now, "gpt-5.2", 10, 1.0, "openai")]
        window = LimitWindowLite("7d", "GPT Weekly", 0.2, now + timedelta(days=2), now)
        snap = aggregate(events, now, gpt_limits=[window], preferred_provider="gpt")
        self.assertAlmostEqual(snap.fraction("week") or 0, 0.2)
        self.assertEqual(snap.limits[0].label, "GPT Weekly")

    def test_today_is_historical_max(self) -> None:
        now = _now()
        events = [
            UsageEvent(now, "gemini-flash", 10, 4.0, "google"),
            UsageEvent(now - timedelta(days=3), "gemini-flash", 10, 8.0, "google"),
        ]
        snap = aggregate(events, now, preferred_provider="gemini")
        self.assertAlmostEqual(snap.fraction("today") or 0, 0.5)


class CodexParseTests(unittest.TestCase):
    def test_windows_and_rollout(self) -> None:
        as_of = _now()
        windows = _codex_windows(
            {
                "primary": {"used_percent": 40, "window_minutes": 300, "resets_in_seconds": 600},
                "secondary": {"used_percent": 10, "window_minutes": 10080, "resets_at": 1_800_000_000},
                "extra": {"used_percent": 1, "window_minutes": 43200},
            },
            as_of,
        )
        self.assertEqual([w.id for w in windows], ["5h", "7d"])
        self.assertAlmostEqual(windows[0].used_fraction, 0.4)

        line = {
            "timestamp": "2026-09-29T04:00:00Z",
            "type": "event_msg",
            "payload": {
                "type": "token_count",
                "info": {"last_token_usage": {
                    "input_tokens": 1000, "cached_input_tokens": 200,
                    "output_tokens": 100, "total_tokens": 1100,
                }},
                "rate_limits": {"primary": {"used_percent": 12, "window_minutes": 300}},
            },
        }
        ctx = {"timestamp": "2026-09-29T03:00:00Z", "type": "turn_context", "payload": {"model": "gpt-5.2"}}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "rollout.jsonl"
            path.write_text(json.dumps(ctx) + "\n" + json.dumps(line) + "\n", encoding="utf-8")
            events, limits = _parse_codex_rollout(path)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].model, "gpt-5.2")
        self.assertEqual(events[0].tokens, 1100)
        self.assertAlmostEqual(events[0].cost, estimate_cost("gpt-5.2", 800, 100, 200, 0))
        self.assertIsNotNone(limits)
        self.assertEqual(limits[1][0].id, "5h")


class GrokCurveTests(unittest.TestCase):
    def test_compaction_split(self) -> None:
        lines = []
        for prompt, total in (("a", 100), ("a", 140), ("b", 40), ("b", 70)):
            lines.append(json.dumps({
                "params": {"_meta": {"totalTokens": total, "promptId": prompt}},
            }))
        fresh, cache, output = _grok_build_tokens("\n".join(lines))
        # segment peaks 140 then 70; firsts 100+40, growth 40+30
        self.assertEqual((fresh, cache, output), (210, 0, 70))


class IsoTests(unittest.TestCase):
    def test_long_fraction(self) -> None:
        parsed = parse_iso("2026-08-23T16:23:48.614414+00:00")
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed.astimezone(timezone.utc).hour, 16)


class SnapshotRoundTrip(unittest.TestCase):
    def test_fraction_cursor_session_uses_monthly(self) -> None:
        now = _now()
        snap = UsageSnapshot(
            generated_at=now,
            provider="cursor",
            limits=[],
            session_cost=1,
            session_max_cost=4,
        )
        from ai_labor_office.models import LimitWindow

        snap.limits = [LimitWindow("7d", "Cursor Monthly", 0.33, None, now)]
        self.assertAlmostEqual(snap.fraction("session") or 0, 0.33)
class WidgetConfigTests(unittest.TestCase):
    def test_normalize_keeps_valid_widgets(self) -> None:
        raw = normalize_config({
            "contribution": {"source": "all", "unit": "cost"},
            "widgets": [
                {"id": "a", "kind": "session", "placement": "menubar", "opacity": 0.5, "locked": True},
                {"kind": "summary"},
                "nope",
            ],
        })
        self.assertEqual(raw["contribution"]["source"], "all")
        self.assertEqual(len(raw["widgets"]), 1)
        self.assertEqual(raw["widgets"][0]["placement"], "menubar")
        self.assertEqual(raw["widgets"][0]["opacity"], 0.5)
        made = default_widget("nope", "desktop")
        self.assertEqual(made["kind"], "summary")
        self.assertTrue(made["id"])


class AgentAppTests(unittest.TestCase):
    def test_copilot_shutdown_delta_is_not_double_counted_here(self) -> None:
        # 로더는 세션의 마지막 shutdown만 남긴다. 중간 스냅샷을 더하지 않는다.
        from ai_labor_office import agent_apps

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "session-state" / "s1"
            root.mkdir(parents=True)
            (root / "events.jsonl").write_text(
                json.dumps({
                    "type": "session.shutdown",
                    "timestamp": "2026-09-29T05:00:00Z",
                    "data": {"modelMetrics": {"gpt-5": {"usage": {
                        "inputTokens": 100, "outputTokens": 20,
                        "cacheReadTokens": 10, "cacheWriteTokens": 0,
                    }}}},
                }) + "\n",
                encoding="utf-8",
            )
            old = agent_apps.copilot_root
            agent_apps.copilot_root = lambda: Path(tmp)
            try:
                events = load_copilot()
            finally:
                agent_apps.copilot_root = old
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].tokens, 120)
        self.assertEqual(events[0].provider, "copilot")
if __name__ == "__main__":
    unittest.main()
