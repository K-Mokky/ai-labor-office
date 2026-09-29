"""Windows AI 에이전트 앱이 남긴 로컬 사용량.

CLI 로그(~/.claude, ~/.codex)와 별개로, 데스크톱 앱이 AppData에 남기는
세션 파일을 읽는다. 자격 증명 파일은 열지 않는다. 토큰이 없으면 글자 수로 추정한다.
"""

from __future__ import annotations

import os
from pathlib import Path

from . import paths
from .jsonutil import as_int, iter_jsonl, parse_iso, parse_json
from .loaders import UsageEvent
from .pricing import estimate_cost


def _chars_to_tokens(text: str) -> int:
    return max(1, len(text) // 4) if text else 0


def _event(ts, model: str, tokens: int, provider: str) -> UsageEvent | None:
    if ts is None or tokens <= 0:
        return None
    return UsageEvent(ts, model or provider, tokens, estimate_cost(model, tokens, 0, 0, 0), provider)


def _walk(root: Path, suffix: str):
    if not root.is_dir():
        return
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [name for name in dirnames if name not in ("node_modules", ".git", "vm_bundles")]
        for name in filenames:
            if name.endswith(suffix):
                yield Path(dirpath) / name


def claude_desktop_roots() -> list[Path]:
    """표준 설치, LocalAppData, MSIX 가상화, 3P 모드."""
    roots = [
        paths.appdata() / "Claude",
        paths.localappdata() / "Claude",
        paths.localappdata() / "Claude-3p",
    ]
    packages = paths.localappdata() / "Packages"
    if packages.is_dir():
        for package in packages.iterdir():
            if package.name.lower().startswith("claude"):
                roots.append(package / "LocalCache" / "Roaming" / "Claude")
    return [root for root in roots if root.is_dir()]


def load_claude_desktop() -> list[UsageEvent]:
    events: list[UsageEvent] = []
    seen: set[str] = set()
    for root in claude_desktop_roots():
        for folder in ("local-agent-mode-sessions", "claude-code-sessions"):
            base = root / folder
            if not base.is_dir():
                continue
            for path in _walk(base, ".json") or ():
                events.extend(_claude_session(path, seen))
            for path in _walk(base, ".jsonl") or ():
                events.extend(_jsonl_usage(path, "claude", seen))
    return events


def _claude_session(path: Path, seen: set[str]) -> list[UsageEvent]:
    key = str(path)
    if key in seen or path.name in ("cowork_account_settings.json",):
        return []
    obj = parse_json(path.read_bytes()) if path.is_file() else None
    if not isinstance(obj, dict):
        return []
    seen.add(key)
    ts = parse_iso(
        obj.get("updatedAt")
        or obj.get("updated_at")
        or obj.get("createdAt")
        or obj.get("created_at")
    )
    model = obj.get("model") if isinstance(obj.get("model"), str) else "claude"
    tokens = as_int(obj.get("totalTokens") or obj.get("total_tokens"))
    if tokens <= 0:
        title = obj.get("title") if isinstance(obj.get("title"), str) else ""
        summary = obj.get("summary") if isinstance(obj.get("summary"), str) else ""
        tokens = _chars_to_tokens(title + summary)
        if tokens <= 1 and not title and not summary:
            return []
    event = _event(ts, model, tokens, "anthropic")
    return [event] if event else []


def _jsonl_usage(path: Path, provider: str, seen: set[str]) -> list[UsageEvent]:
    key = str(path)
    if key in seen:
        return []
    seen.add(key)
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    events: list[UsageEvent] = []
    for obj in iter_jsonl(text):
        usage = obj.get("usage") if isinstance(obj.get("usage"), dict) else None
        model = obj.get("model") if isinstance(obj.get("model"), str) else provider
        ts = parse_iso(obj.get("timestamp") or obj.get("time") or obj.get("createdAt"))
        tokens = 0
        if usage:
            tokens = as_int(usage.get("totalTokens") or usage.get("total_tokens"))
            if tokens <= 0:
                tokens = as_int(usage.get("input")) + as_int(usage.get("output"))
        if tokens <= 0:
            content = obj.get("content") or obj.get("text") or ""
            if isinstance(content, str):
                tokens = _chars_to_tokens(content)
            elif isinstance(content, list):
                tokens = _chars_to_tokens("".join(str(part) for part in content))
        event = _event(ts, model, tokens, provider)
        if event:
            events.append(event)
    return events


def copilot_root() -> Path:
    override = os.environ.get("COPILOT_HOME")
    return Path(override) if override else paths.home() / ".copilot"


def load_copilot() -> list[UsageEvent]:
    """GitHub Copilot CLI session-state. shutdown 스냅샷의 모델별 누적 사용량만 센다."""
    root = copilot_root() / "session-state"
    events: list[UsageEvent] = []
    for path in _walk(root, "events.jsonl") or ():
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        latest: dict[str, tuple] = {}
        for obj in iter_jsonl(text):
            if obj.get("type") != "session.shutdown":
                continue
            data = obj.get("data") if isinstance(obj.get("data"), dict) else {}
            metrics = data.get("modelMetrics") if isinstance(data.get("modelMetrics"), dict) else {}
            ts = parse_iso(obj.get("timestamp") or data.get("timestamp"))
            for model, metric in metrics.items():
                if not isinstance(metric, dict):
                    continue
                usage = metric.get("usage") if isinstance(metric.get("usage"), dict) else {}
                inp = as_int(usage.get("inputTokens"))
                out = as_int(usage.get("outputTokens"))
                cache_read = as_int(usage.get("cacheReadTokens"))
                cache_write = as_int(usage.get("cacheWriteTokens"))
                fresh = max(0, inp - cache_read - cache_write)
                tokens = fresh + out + cache_read + cache_write
                if tokens <= 0 or ts is None:
                    continue
                latest[str(model)] = (ts, fresh, out, cache_read, cache_write)
        for model, (ts, fresh, out, cache_read, cache_write) in latest.items():
            tokens = fresh + out + cache_read + cache_write
            events.append(
                UsageEvent(
                    ts,
                    model,
                    tokens,
                    estimate_cost(model, fresh, out, cache_read, cache_write),
                    "copilot",
                )
            )
    return events


def agent_app_available() -> bool:
    if claude_desktop_roots():
        return True
    return (copilot_root() / "session-state").is_dir()


def load_agent_apps() -> list[UsageEvent]:
    return load_claude_desktop() + load_copilot()
