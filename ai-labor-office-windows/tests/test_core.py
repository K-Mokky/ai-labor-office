"""Behavior shared with the macOS app: pricing, percents, parsers, aggregation."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path, PureWindowsPath

from ai_labor_office.aggregate import aggregate
from ai_labor_office.desktop import default_widget, normalize_config
from ai_labor_office.jsonutil import parse_iso
from ai_labor_office import probes
from ai_labor_office.connections import ConnectionStore, SOURCES, unique_subscriptions
from ai_labor_office.loaders import (
    UsageEvent,
    _codex_windows,
    _grok_build_tokens,
    _parse_codex_rollout,
)
from ai_labor_office.models import LimitWindow, UsageSnapshot, fmt_cost, fmt_percent, fmt_tokens, pretty_model_name
from ai_labor_office.pricing import detect_provider, estimate_cost
from ai_labor_office import updater
from ai_labor_office.updater import helper_script, installer_path, is_newer, parse_version, verify_update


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

    def test_update_helper_moves_only_that_versions_installer(self) -> None:
        current = PureWindowsPath(r"C:\Apps\AILaborOffice.exe")
        dest = installer_path(current, "5.7")
        self.assertEqual(dest, current.with_name("AILaborOffice-5.7.update.exe"))
        script = helper_script(dest, current)
        # 교체는 move라서 성공하면 5.7 설치 파일이 사라진다. 다른 파일 삭제는 없다.
        self.assertIn(f'move /Y "{dest}" "{current}" >nul 2>&1 && goto launch', script)
        self.assertNotIn("*", script)
        deletes = [line for line in script.split("\r\n") if line.startswith("del ")]
        self.assertEqual(deletes, ['del "%~f0"'])
        self.assertIn("if %tries% lss 15 goto retry", script)


class UpdateSignatureTests(unittest.TestCase):
    def setUp(self) -> None:
        import base64
        from cryptography.hazmat.primitives.asymmetric import mldsa

        self.key = mldsa.MLDSA65PrivateKey.generate()
        self.public = self.key.public_key().public_bytes_raw()
        self.blob = b"MZ" + b"\x00" * 4096
        self.b64 = base64.b64encode

    def _sign(self, platform: str, version: str, blob: bytes, context: bytes = updater.UPDATE_CONTEXT) -> str:
        sig = self.key.sign(updater.signed_message(platform, version, blob), context=context)
        return self.b64(sig).decode()

    def test_accepts_matching_signature(self) -> None:
        sig = self._sign("windows", "3.4", self.blob)
        self.assertTrue(verify_update(self.blob, "3.4", sig, self.public))

    def test_rejects_tampered_file_version_platform_context(self) -> None:
        sig = self._sign("windows", "3.4", self.blob)
        self.assertFalse(verify_update(self.blob + b"!", "3.4", sig, self.public))
        # 서명된 옛 파일에 더 높은 버전을 붙이는 다운그레이드를 막는다.
        self.assertFalse(verify_update(self.blob, "9.9", sig, self.public))
        self.assertFalse(verify_update(self.blob, "3.4", self._sign("mac", "3.4", self.blob), self.public))
        self.assertFalse(verify_update(self.blob, "3.4", self._sign("windows", "3.4", self.blob, b"x"), self.public))

    def test_rejects_other_key_and_garbage(self) -> None:
        sig = self._sign("windows", "3.4", self.blob)
        self.assertFalse(verify_update(self.blob, "3.4", sig))  # 내장 배포키와 다른 키
        self.assertFalse(verify_update(self.blob, "3.4", "not base64!!", self.public))
        self.assertFalse(verify_update(self.blob, "3.4", "", self.public))

    def test_embedded_key_is_mldsa65_and_matches_mac(self) -> None:
        import base64
        import re

        self.assertEqual(len(updater.UPDATE_PUBLIC_KEY), 1952)
        swift = (Path(__file__).resolve().parents[2] / "ai-labor-office-mac" / "Sources" / "App" / "Updater.swift").read_text(encoding="utf-8")
        mac_key = re.search(r'updatePublicKey = Data\(base64Encoded:\s*"([^"]+)"\)', swift).group(1)
        self.assertEqual(base64.b64decode(mac_key), updater.UPDATE_PUBLIC_KEY)
        self.assertIn(f'"{updater.UPDATE_CONTEXT.decode()}"', swift)

    def test_install_refuses_unsigned_or_bad_signature(self) -> None:
        from unittest import mock

        class Resp:
            def __init__(self, data: bytes) -> None:
                self.data = data

            def __enter__(self):
                return self

            def __exit__(self, *exc) -> None:
                return None

            def read(self) -> bytes:
                return self.data

        info = {"version": "3.4", "url": "https://example.invalid/a.exe"}
        with mock.patch.object(updater.sys, "frozen", True, create=True), \
                mock.patch.object(updater.urllib.request, "urlopen", return_value=Resp(self.blob)), \
                mock.patch.object(updater.Path, "write_bytes") as write, \
                mock.patch.object(updater.subprocess, "Popen") as popen:
            self.assertIn("서명이 없어", updater.install(dict(info, signature=None)))
            bad = self._sign("windows", "3.4", self.blob)  # 내장 키가 아닌 키로 서명
            self.assertIn("맞지 않아", updater.install(dict(info, signature=bad)))
            write.assert_not_called()
            popen.assert_not_called()

    def test_check_reads_windows_signature_and_normalizes_version(self) -> None:
        from unittest import mock

        payload = json.dumps({"version": "v9.03", "windows": "w/a.exe",
                              "signatures": {"mac": "M", "windows": "W"}}).encode()

        class Resp:
            def __enter__(self):
                return self

            def __exit__(self, *exc) -> None:
                return None

            def read(self) -> bytes:
                return payload

        with mock.patch.object(updater.urllib.request, "urlopen", return_value=Resp()):
            info = updater.check("3.3")
        self.assertEqual(info["version"], "9.3")
        self.assertEqual(info["signature"], "W")
        self.assertEqual(info["url"], "https://ai-labor-office.mokky.store/w/a.exe")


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
            LimitWindow("5h", "5시간 한도", 0.42, now + timedelta(hours=3), now),
        ]
        snap = aggregate(events, now, limits={"gpt": limits}, preferred_provider="claude")
        self.assertEqual(snap.session_cost, 2.0)
        self.assertIsNone(snap.limits)  # GPT windows must not attach to a Claude snapshot
        snap = aggregate(events, now, limits={"claude": []}, preferred_provider="claude")
        # local fallback: live block excluded from the max baseline
        self.assertAlmostEqual(snap.session_max_cost or 0, 9.0)
        self.assertAlmostEqual(snap.fraction("session") or 0, 2.0 / 9.0)

    def test_week_uses_provider_window(self) -> None:
        now = _now()
        events = [UsageEvent(now, "gpt-5.2", 10, 1.0, "openai")]
        window = LimitWindow("7d", "주간 한도", 0.2, now + timedelta(days=2), now)
        snap = aggregate(events, now, limits={"gpt": [window]}, preferred_provider="gpt")
        self.assertAlmostEqual(snap.fraction("week") or 0, 0.2)
        self.assertEqual(snap.limits[0].label, "주간 한도")

    def test_today_is_historical_max(self) -> None:
        now = _now()
        events = [
            UsageEvent(now, "gemini-flash", 10, 4.0, "google"),
            UsageEvent(now - timedelta(days=3), "gemini-flash", 10, 8.0, "google"),
        ]
        snap = aggregate(events, now, preferred_provider="gemini")
        self.assertAlmostEqual(snap.fraction("today") or 0, 0.5)

    def test_today_month_and_all_time_tokens(self) -> None:
        now = _now()  # 2026-09-29 14:00 +09:00
        month_start = now.replace(day=1, hour=0, minute=0)
        events = [
            UsageEvent(now - timedelta(hours=1), "claude-opus-4-8", 100, 1.0, "anthropic"),
            UsageEvent(month_start, "claude-opus-4-8", 20, 0.5, "anthropic"),
            UsageEvent(month_start - timedelta(seconds=1), "claude-opus-4-8", 3, 0.25, "anthropic"),
        ]
        snap = aggregate(events, now, preferred_provider="claude")
        self.assertEqual((snap.today_tokens, snap.month_tokens, snap.total_tokens), (100, 120, 123))
        self.assertAlmostEqual(snap.month_cost, 1.5)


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
        snap.limits = [LimitWindow("7d", "월간 한도", 0.33, None, now)]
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


class ConnectionTests(unittest.TestCase):
    def test_only_supported_ais(self) -> None:
        self.assertEqual(SOURCES, ("claude", "gpt", "gemini", "grok", "cursor"))
        subs = unique_subscriptions(["claude", "claude", "gpt"])
        self.assertEqual(subs, [("Claude Max", 200.0), ("ChatGPT Pro", 200.0)])

    def test_store_drops_retired_sources(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "connections.json"
            path.write_text(json.dumps([
                {"id": "a", "source": "claudeCode", "name": "Claude Code"},
                {"id": "b", "source": "gjc", "name": "GJC"},
                {"id": "c", "source": "gpt", "name": "GPT"},
            ]), encoding="utf-8")
            old = ConnectionStore.path
            ConnectionStore.path = staticmethod(lambda: path)
            try:
                conns = ConnectionStore.load()
            finally:
                ConnectionStore.path = old
        self.assertEqual([c.source for c in conns], ["gpt"])


class ProbeParseTests(unittest.TestCase):
    def test_claude_usage(self) -> None:
        windows = probes.parse_claude_usage({
            "five_hour": {"utilization": 29.0, "resets_at": "2026-11-28T21:00:00.537947+00:00"},
            "seven_day": {"utilization": 23.0, "resets_at": None},
            "seven_day_opus": None,
        })
        self.assertEqual([(w.id, w.label) for w in windows], [("5h", "5시간 한도"), ("7d", "7일 한도")])
        self.assertAlmostEqual(windows[0].used_fraction, 0.29)
        self.assertEqual(windows[0].resets_at.astimezone(timezone.utc).hour, 21)
        self.assertIsNone(windows[1].resets_at)

    def test_codex_app_server(self) -> None:
        windows = probes.parse_codex_rate_limits({
            "primary": {"usedPercent": 42, "windowDurationMins": 300, "resetsAt": 1_795_900_000},
            "secondary": {"usedPercent": 7, "windowDurationMins": 10080, "resetsAt": None},
            "planType": "pro",
        })
        self.assertEqual([w.id for w in windows], ["5h", "7d"])
        self.assertAlmostEqual(windows[0].used_fraction, 0.42)
        self.assertEqual(windows[0].resets_at.timestamp(), 1_795_900_000)
        # A monthly free-tier window has no slot.
        self.assertEqual(probes.parse_codex_rate_limits({"primary": {"usedPercent": 5, "windowDurationMins": 43200}}), [])

    def test_gemini_most_constrained_model(self) -> None:
        window = probes.parse_gemini_buckets({"buckets": [
            {"modelId": "gemini-2.5-pro", "remainingFraction": 0.25, "resetTime": "2026-11-29T15:00:00Z"},
            {"modelId": "gemini-2.5-flash", "remainingFraction": 0.9, "resetTime": "2026-11-29T15:00:00Z"},
            {"modelId": "no-fraction"},
        ]})
        self.assertEqual(window.id, "5h")
        self.assertAlmostEqual(window.used_fraction, 0.75)
        self.assertIn("Gemini CLI", window.label)
        self.assertIsNone(probes.parse_gemini_buckets({"buckets": []}))

    def test_antigravity_missing_fraction_is_spent(self) -> None:
        windows = probes.parse_antigravity_status({"userStatus": {"cascadeModelConfigData": {"clientModelConfigs": [
            {"label": "Gemini 3 Pro (High)", "quotaInfo": {"remainingFraction": 0.6, "resetTime": "2026-11-29T05:00:00Z"}},
            {"label": "Claude Sonnet 4.5", "quotaInfo": {"resetTime": "2026-11-29T05:00:00Z"}},
            {"label": "no quota"},
        ]}}})
        self.assertEqual(len(windows), 1)
        self.assertEqual(windows[0].label, "Antigravity · Claude Sonnet 4.5")
        self.assertAlmostEqual(windows[0].used_fraction, 1.0)

    def test_gpt_falls_back_to_unexpired_log_windows(self) -> None:
        now = datetime.now().astimezone()
        old = probes._codex_live
        probes._codex_live = lambda: probes.LimitReport(issue="Codex에 로그인돼 있지 않아요.")
        probes._codex_cache = probes.ProbeCache(0, 0)
        try:
            report = probes.fetch_gpt_limits([
                LimitWindow("5h", "5시간 한도", 0.3, now + timedelta(hours=1), now),
                LimitWindow("7d", "주간 한도", 0.1, now - timedelta(hours=1), now),
            ])
        finally:
            probes._codex_live = old
        self.assertEqual([w.id for w in report.windows], ["5h"])
        self.assertIn("로그인", report.issue)


class ClaudeLoginTests(unittest.TestCase):
    OUTPUT = (
        "Opening browser to sign in\u2026\n"
        "If the browser didn't open, visit: \x1b]8;;https://claude.com/cai/oauth/authorize?code=true&state=s\x1b\\"
        "https://claude.com/cai/oauth/authorize?code=true&state=s\x1b]8;;\x1b\\\n"
        "Paste code here if prompted > Login failed: Request failed with status code 400\n"
    )

    def test_manual_url_and_failure(self) -> None:
        self.assertEqual(probes.manual_login_url(self.OUTPUT), "https://claude.com/cai/oauth/authorize?code=true&state=s")
        message = probes.login_failure(self.OUTPUT)
        self.assertIn("Login failed: Request failed with status code 400", message)
        self.assertIn("코드가 맞는지", message)

    def test_emptied_token_reads_as_expired(self) -> None:
        old_creds, old_find = probes._claude_credentials, probes.find_cli
        probes._claude_credentials = lambda: ("", 0.0)
        probes.find_cli = lambda name: None  # no CLI renewal in tests
        try:
            report = probes._claude_live()
        finally:
            probes._claude_credentials, probes.find_cli = old_creds, old_find
        self.assertIn("만료", report.issue)


class ProbeCacheTests(unittest.TestCase):
    def test_keeps_last_good_windows_stamped(self) -> None:
        now = datetime.now().astimezone()
        cache = probes.ProbeCache(0, 0)
        good = LimitWindow("5h", "5시간 한도", 0.3, now + timedelta(hours=1))
        first = cache.read(lambda: probes.LimitReport([good]))
        self.assertIsNone(first.windows[0].as_of)
        second = cache.read(lambda: probes.LimitReport(issue="429"))
        self.assertEqual(second.issue, "429")
        self.assertEqual(second.windows[0].used_fraction, 0.3)
        self.assertIsNotNone(second.windows[0].as_of)

    def test_expired_good_windows_are_dropped(self) -> None:
        now = datetime.now().astimezone()
        cache = probes.ProbeCache(0, 0)
        cache.read(lambda: probes.LimitReport([LimitWindow("5h", "x", 0.1, now - timedelta(seconds=1))]))
        report = cache.read(lambda: probes.LimitReport(issue="fail"))
        self.assertEqual(report.windows, [])

    def test_waits_between_live_reads(self) -> None:
        cache = probes.ProbeCache(600, 600)
        cache.read(lambda: probes.LimitReport(issue="x"))
        calls = []
        report = cache.read(lambda: calls.append(1) or probes.LimitReport())
        self.assertEqual(calls, [])
        self.assertEqual(report.issue, "x")
        cache.expire()  # after a new login the next read is live
        cache.read(lambda: calls.append(1) or probes.LimitReport())
        self.assertEqual(calls, [1])

    def test_busy_interval_reads_sooner_but_not_after_failure(self) -> None:
        now = datetime.now().astimezone()
        good = LimitWindow("5h", "x", 0.3, now + timedelta(hours=1))
        cache = probes.ProbeCache(600, 600)
        cache.read(lambda: probes.LimitReport([good]))
        calls = []
        cache.read(lambda: calls.append(1) or probes.LimitReport([good]))
        self.assertEqual(calls, [])  # idle: waits the full interval
        cache.read(lambda: calls.append(1) or probes.LimitReport(issue="429"), interval=0)
        self.assertEqual(calls, [1])  # busy: the shorter interval has passed
        cache.read(lambda: calls.append(1) or probes.LimitReport([good]), interval=0)
        self.assertEqual(calls, [1])  # a failure still waits out the backoff


class ClaudeLoaderTests(unittest.TestCase):
    @staticmethod
    def _line(msg_id: str, output: int) -> str:
        return json.dumps({
            "type": "assistant",
            "timestamp": "2026-12-05T00:00:00.000Z",
            "message": {"id": msg_id, "model": "claude-opus-4-8",
                        "usage": {"input_tokens": 10, "output_tokens": output}},
        }) + "\n"

    def test_reparses_only_changed_files_and_reports_busy(self) -> None:
        import os
        from ai_labor_office import loaders

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "p").mkdir()
            live = root / "p" / "live.jsonl"
            old = root / "p" / "old.jsonl"
            live.write_text(self._line("a", 5) + self._line("a", 7), encoding="utf-8")
            old.write_text(self._line("b", 1), encoding="utf-8")
            stale = datetime.now().timestamp() - 3600
            os.utime(old, (stale, stale))
            parsed: list[str] = []
            real_parse = loaders._parse_claude_transcript
            from ai_labor_office import paths
            saved = (loaders.claude_roots, loaders._parse_claude_transcript, dict(loaders._claude_cache),
                     paths.gjc_sessions)
            loaders.claude_roots = lambda: [root]
            paths.gjc_sessions = lambda: root / "no-gjc"  # keep the real GJC sessions out
            loaders._parse_claude_transcript = lambda p: parsed.append(p.name) or real_parse(p)
            loaders._claude_cache.clear()
            try:
                events = loaders.load_claude()
                self.assertEqual(sorted(e.tokens for e in events), [11, 17])  # streamed id kept last
                self.assertEqual(sorted(parsed), ["live.jsonl", "old.jsonl"])
                parsed.clear()
                loaders.load_claude()
                self.assertEqual(parsed, [])  # nothing changed: nothing re-read
                with live.open("a", encoding="utf-8") as f:
                    f.write(self._line("c", 3))
                events = loaders.load_claude()
                self.assertEqual(parsed, ["live.jsonl"])
                self.assertEqual(len(events), 3)
                self.assertTrue(loaders.claude_busy(120))
                os.utime(live, (stale, stale))
                self.assertFalse(loaders.claude_busy(120))
            finally:
                loaders.claude_roots, loaders._parse_claude_transcript = saved[0], saved[1]
                paths.gjc_sessions = saved[3]
                loaders._claude_cache.clear()
                loaders._claude_cache.update(saved[2])


class GJCLoaderTests(unittest.TestCase):
    @staticmethod
    def _reply(provider: str, response_id: str | None, tokens: int, model: str = "m") -> str:
        msg = {"role": "assistant", "provider": provider, "model": model, "timestamp": 1796428329340,
               "usage": {"input": tokens, "output": 0, "cacheRead": 0, "cacheWrite": 0,
                         "cost": {"total": 0.5}}}
        if response_id:
            msg["responseId"] = response_id
        return json.dumps({"type": "message", "id": f"e{tokens}", "message": msg}) + "\n"

    def test_routes_by_provider_and_counts_each_reply_once(self) -> None:
        import os
        from ai_labor_office import loaders, paths

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "proj" / "resident-cache").mkdir(parents=True)
            (root / "proj" / "a.jsonl").write_text(
                self._reply("anthropic", "r1", 10) + self._reply("xai", "r2", 20)
                + self._reply("opengateway", "r3", 40) + self._reply("anthropic", None, 80),
                encoding="utf-8")
            # a forked session repeats r1; the resident cache is not a session
            (root / "proj" / "fork.jsonl").write_text(self._reply("anthropic", "r1", 10), encoding="utf-8")
            (root / "proj" / "resident-cache" / "x.jsonl").write_text(
                self._reply("anthropic", "r9", 1000), encoding="utf-8")
            saved_root, saved_claude = paths.gjc_sessions, loaders.claude_roots
            paths.gjc_sessions = lambda: root
            loaders.claude_roots = lambda: []
            loaders._gjc_cache.clear()
            try:
                claude = loaders.load_gjc("claude")
                self.assertEqual(sorted(e.tokens for e in claude), [10, 80])
                self.assertTrue(all(e.provider == "anthropic" and e.cost == 0.5 for e in claude))
                self.assertEqual([e.tokens for e in loaders.load_gjc("grok")], [20])
                self.assertEqual(loaders.load_gjc("gpt"), [])  # unknown gateways go nowhere
                self.assertTrue(loaders.claude_busy(120))  # fresh sessions whose last reply is Anthropic
                stale = datetime.now().timestamp() - 3600
                for name in ("a.jsonl", "fork.jsonl"):
                    os.utime(root / "proj" / name, (stale, stale))
                self.assertFalse(loaders.claude_busy(120))
                (root / "proj" / "b.jsonl").write_text(self._reply("xai", "r5", 5), encoding="utf-8")
                self.assertFalse(loaders.claude_busy(120))  # a live Grok session is not Claude
            finally:
                paths.gjc_sessions, loaders.claude_roots = saved_root, saved_claude
                loaders._gjc_cache.clear()


if __name__ == "__main__":
    unittest.main()
