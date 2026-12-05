"""로컬 사용량 로더.

각 `load_*`는 Mac UsageStore의 같은 이름 로더와 짝이다.
경로는 paths.py가 고른다. Windows면 %APPDATA%/%USERPROFILE%, 그 외에는 Unix 경로다.
반환은 UsageEvent 목록이다. Codex만 세션 기록에 남은 한도 창을 같이 돌려준다.
토큰을 글자 수로 추정하지 않는다. 형식이 다른 파일은 이벤트를 내지 않는다.
같은 메시지 id는 마지막 기록만 남긴다. 스트리밍이 같은 id를 여러 번 다시 쓰기 때문이다.
"""

from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from . import paths
from .jsonutil import as_float, as_int, iter_jsonl, parse_epoch_ms, parse_iso, parse_json
from .models import LimitWindow
from .pricing import estimate_cost
from .sqliteutil import SQLiteError, with_sqlite_copy

__all__ = [
    "UsageEvent",
    "CodexData",
    "SQLiteError",
    "load_claude",
    "claude_busy",
    "load_gjc",
    "load_codex",
    "load_gemini",
    "load_cursor",
    "load_grok",
]


@dataclass
class UsageEvent:
    ts: datetime
    model: str
    tokens: int
    cost: float
    provider: str


@dataclass
class CodexData:
    events: list[UsageEvent]
    limits: list[LimitWindow]


# Codex rollout cache: append-only files, keyed by size. Process-local, same
# as the macOS static cache.
_codex_cache: dict[str, tuple[int, list[UsageEvent], tuple[datetime, list[LimitWindow]] | None]] = {}


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def _walk_files(root: Path, suffix: str):
    if not root.is_dir():
        return
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in ("node_modules", ".git", "vm_bundles", "resident-cache")]
        for name in filenames:
            if name.endswith(suffix):
                yield Path(dirpath) / name


# --- Claude Code -----------------------------------------------------------


# Claude Code CLI의 ~/.claude/projects/**/*.jsonl과, Claude 앱이 데이터 폴더에 남기는
# 같은 형식의 세션 transcript에서 assistant 메시지만 센다.
# 같은 message id는 스트리밍 재기록이라 마지막 것만 남긴다. 비용이 없으면 pricing.py로 추정한다.
def claude_roots() -> list[Path]:
    roots = [paths.claude_projects()]
    for app in paths.claude_desktop_roots():
        roots += [app / "local-agent-mode-sessions", app / "claude-code-sessions"]
    return roots


def _jsonl_files(roots: list[Path]) -> list[tuple[Path, int, float]]:
    files: list[tuple[Path, int, float]] = []
    for root in roots:
        for path in _walk_files(root, ".jsonl") or ():
            try:
                st = path.stat()
            except OSError:
                continue
            files.append((path, st.st_size, st.st_mtime))
    return files


def _claude_files() -> list[tuple[Path, int, float]]:
    return _jsonl_files(claude_roots())


def claude_busy(window: float) -> bool:
    """Claude Code(CLI 또는 Claude 앱의 Code 세션)가 `window`초 안에 transcript를 썼거나,
    마지막 응답이 Anthropic인 GJC 세션이 그동안 쓰였는지. 웹 claude.ai는 로컬 기록이 없어 알 수 없다."""
    cutoff = time.time() - window
    if any(mtime > cutoff for _, _, mtime in _claude_files()):
        return True
    return any(mtime > cutoff and _gjc_last_provider(path) == "anthropic"
               for path, _, mtime in _jsonl_files([paths.gjc_sessions()]))


# 파일별 파싱 결과. 크기와 mtime이 같으면 다시 읽지 않는다.
# Claude Code를 쓰는 동안 5초마다 갱신해도 바뀐 파일만 읽는다.
_claude_cache: dict[Path, tuple[int, float, list[tuple[str | None, UsageEvent]]]] = {}


def load_claude() -> list[UsageEvent]:
    by_id: dict[str, UsageEvent] = {}
    anonymous: list[UsageEvent] = []
    files = _claude_files()
    live = {path for path, _, _ in files}
    for gone in [path for path in _claude_cache if path not in live]:
        del _claude_cache[gone]
    for path, size, mtime in files:
        hit = _claude_cache.get(path)
        if hit and hit[0] == size and hit[1] == mtime:
            parsed = hit[2]
        else:
            parsed = _parse_claude_transcript(path)
            _claude_cache[path] = (size, mtime, parsed)
        for msg_id, event in parsed:
            if msg_id is None:
                anonymous.append(event)
            else:
                by_id[msg_id] = event
    return list(by_id.values()) + anonymous


def _parse_claude_transcript(path: Path) -> list[tuple[str | None, UsageEvent]]:
    parsed: list[tuple[str | None, UsageEvent]] = []
    text = _read_text(path)
    if text:
        for obj in iter_jsonl(text):
            if obj.get("type") != "assistant":
                continue
            msg = obj.get("message")
            if not isinstance(msg, dict):
                continue
            model = msg.get("model")
            usage = msg.get("usage")
            if not isinstance(model, str) or model == "<synthetic>" or not isinstance(usage, dict):
                continue
            ts = parse_iso(obj.get("timestamp"))
            if ts is None:
                continue
            inp = as_int(usage.get("input_tokens"))
            out = as_int(usage.get("output_tokens"))
            cache_read = as_int(usage.get("cache_read_input_tokens"))
            cache_write = as_int(usage.get("cache_creation_input_tokens"))
            tokens = inp + out + cache_read + cache_write
            if tokens <= 0:
                continue
            recorded = as_float(obj.get("costUSD"))
            cost = recorded if recorded is not None else estimate_cost(
                model, inp, out, cache_read, cache_write
            )
            msg_id = msg.get("id")
            parsed.append((msg_id if isinstance(msg_id, str) else None,
                           UsageEvent(ts, model, tokens, cost, "anthropic")))
    return parsed


# --- GJC (Gajae Code) -------------------------------------------------------


# ~/.gjc/agent/sessions/**/*.jsonl의 assistant 메시지. 메시지마다 provider가 있어
# 그 provider의 AI 연결로만 보낸다. 모르는 provider(게이트웨이 등)는 어느 AI에도 넣지 않는다.
# 같은 응답이 세션 분기로 두 파일에 남아도 responseId로 한 번만 센다.
GJC_SOURCES = {
    "anthropic": "claude",
    "openai-codex": "gpt",
    "google-gemini-cli": "gemini",
    "google-antigravity": "gemini",
    "xai": "grok",
    "grok-build": "grok",
    "cursor": "cursor",
}
_GJC_EVENT_PROVIDER = {"claude": "anthropic", "gpt": "openai", "gemini": "google", "grok": "xai", "cursor": "cursor"}

_gjc_cache: dict[Path, tuple[int, float, list[tuple[str, str, UsageEvent]]]] = {}
# 갈래는 병렬이고 각자 자기 provider를 묻는다. 처음 온 갈래가 파싱하고 나머지는 캐시를 읽는다.
_gjc_lock = threading.Lock()


def load_gjc(source: str) -> list[UsageEvent]:
    with _gjc_lock:
        files = _jsonl_files([paths.gjc_sessions()])
        live = {path for path, _, _ in files}
        for gone in [path for path in _gjc_cache if path not in live]:
            del _gjc_cache[gone]
        seen: set[str] = set()
        out: list[UsageEvent] = []
        for path, size, mtime in files:
            hit = _gjc_cache.get(path)
            if hit and hit[0] == size and hit[1] == mtime:
                parsed = hit[2]
            else:
                parsed = _parse_gjc_session(path)
                _gjc_cache[path] = (size, mtime, parsed)
            for event_id, event_source, event in parsed:
                if event_source == source and event_id not in seen:
                    seen.add(event_id)
                    out.append(event)
        return out


def _gjc_assistant(obj) -> dict | None:
    if not isinstance(obj, dict) or obj.get("type") != "message":
        return None
    msg = obj.get("message")
    if not isinstance(msg, dict) or msg.get("role") != "assistant":
        return None
    return msg


def _parse_gjc_session(path: Path) -> list[tuple[str, str, UsageEvent]]:
    parsed: list[tuple[str, str, UsageEvent]] = []
    text = _read_text(path)
    if not text:
        return parsed
    for line in text.splitlines():
        if '"usage"' not in line:
            continue
        obj = parse_json(line)
        msg = _gjc_assistant(obj)
        if msg is None:
            continue
        source = GJC_SOURCES.get(msg.get("provider"))
        model = msg.get("model")
        usage = msg.get("usage")
        ms = as_float(msg.get("timestamp"))
        if source is None or not isinstance(model, str) or not isinstance(usage, dict) or ms is None:
            continue
        inp = as_int(usage.get("input"))
        out = as_int(usage.get("output"))
        cache_read = as_int(usage.get("cacheRead"))
        cache_write = as_int(usage.get("cacheWrite"))
        tokens = inp + out + cache_read + cache_write
        if tokens <= 0:
            continue
        cost_obj = usage.get("cost")
        recorded = as_float(cost_obj.get("total")) if isinstance(cost_obj, dict) else None
        cost = recorded if recorded else estimate_cost(model, inp, out, cache_read, cache_write)
        response_id = msg.get("responseId")
        event_id = response_id if isinstance(response_id, str) else f"{path}#{obj.get('id', len(parsed))}"
        ts = datetime.fromtimestamp(ms / 1000).astimezone()
        parsed.append((event_id, source, UsageEvent(ts, model, tokens, cost, _GJC_EVENT_PROVIDER[source])))
    return parsed


def _gjc_last_provider(path: Path) -> str | None:
    """세션의 마지막 assistant 응답 provider. 파일이 커서 끝 256KB만 읽는다."""
    try:
        with path.open("rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - 262_144))
            tail = f.read().decode("utf-8", errors="replace")
    except OSError:
        return None
    for line in reversed(tail.splitlines()):
        if '"usage"' not in line:
            continue
        msg = _gjc_assistant(parse_json(line))
        if msg is not None:
            provider = msg.get("provider")
            return provider if isinstance(provider, str) else None
    return None


# --- Codex -----------------------------------------------------------------


# ~/.codex/sessions/**/*.jsonl. 롤아웃은 append-only라 파일 크기가 같으면 캐시를 쓴다.
# 가장 최근 rate_limits는 codex app-server를 못 읽을 때 쓰는 대체 한도다.
def load_codex() -> CodexData:
    root = paths.codex_sessions()
    events: list[UsageEvent] = []
    newest: tuple[datetime, list[LimitWindow]] | None = None

    def offer(candidate):
        nonlocal newest
        if candidate and (newest is None or candidate[0] > newest[0]):
            newest = candidate

    for path in _walk_files(root, ".jsonl") or ():
        try:
            size = path.stat().st_size
        except OSError:
            continue
        key = str(path)
        cached = _codex_cache.get(key)
        if cached and cached[0] == size and size > 0:
            events.extend(cached[1])
            offer(cached[2])
            continue
        parsed_events, parsed_limits = _parse_codex_rollout(path)
        _codex_cache[key] = (size, parsed_events, parsed_limits)
        events.extend(parsed_events)
        offer(parsed_limits)
    # 지난 창은 probes.fetch_gpt_limits가 대체값으로 쓸 때 걸러낸다.
    return CodexData(events, newest[1] if newest else [])


def _parse_codex_rollout(path: Path):
    text = _read_text(path)
    if not text:
        return [], None
    events: list[UsageEvent] = []
    newest: tuple[datetime, list[LimitWindow]] | None = None
    model = "gpt"
    for line in text.splitlines():
        if '"token_count"' not in line and '"turn_context"' not in line:
            continue
        obj = parse_json(line)
        if not isinstance(obj, dict):
            continue
        payload = obj.get("payload")
        if not isinstance(payload, dict):
            continue
        if obj.get("type") == "turn_context":
            if isinstance(payload.get("model"), str):
                model = payload["model"]
            continue
        if payload.get("type") != "token_count":
            continue
        ts = parse_iso(obj.get("timestamp"))
        if ts is None:
            continue
        info = payload.get("info")
        if isinstance(info, dict) and isinstance(info.get("last_token_usage"), dict):
            last = info["last_token_usage"]
            inp = as_int(last.get("input_tokens"))
            cached = as_int(last.get("cached_input_tokens"))
            out = as_int(last.get("output_tokens"))
            tokens = as_int(last.get("total_tokens"), inp + out)
            if tokens > 0:
                cost = estimate_cost(model, max(0, inp - cached), out, cached, 0)
                events.append(UsageEvent(ts, model, tokens, cost, "openai"))
        rate_limits = payload.get("rate_limits")
        if isinstance(rate_limits, dict) and (newest is None or ts > newest[0]):
            windows = _codex_windows(rate_limits, ts)
            if windows:
                newest = (ts, windows)
    return events, newest


def _codex_windows(rate_limits: dict, as_of: datetime) -> list[LimitWindow]:
    def window(key: str) -> LimitWindow | None:
        raw = rate_limits.get(key)
        if not isinstance(raw, dict):
            return None
        used = as_float(raw.get("used_percent"))
        minutes = as_int(raw.get("window_minutes"), -1)
        if used is None or minutes < 0 or "window_minutes" not in raw:
            return None
        if minutes <= 360:
            wid, label = "5h", "5시간 한도"
        elif minutes == 10080:
            wid, label = "7d", "주간 한도"
        else:
            return None
        resets = None
        if raw.get("resets_at") is not None:
            resets = parse_epoch_ms(raw.get("resets_at"))
            # Codex stores resets_at as unix seconds, not millis.
            stamp = as_float(raw.get("resets_at"))
            if stamp and stamp < 1_000_000_000_000:
                resets = datetime.fromtimestamp(stamp).astimezone()
        elif raw.get("resets_in_seconds") is not None:
            from datetime import timedelta

            resets = as_of + timedelta(seconds=as_float(raw.get("resets_in_seconds")) or 0)
        return LimitWindow(wid, label, used / 100, resets, as_of)

    out: list[LimitWindow] = []
    primary = window("primary")
    if primary:
        out.append(primary)
    secondary = window("secondary")
    if secondary and all(item.id != secondary.id for item in out):
        out.append(secondary)
    return out


# --- Gemini ----------------------------------------------------------------

# ~/.gemini/tmp/<project>/chats/session-*.json 만 읽는다.
# chats 아래 체크포인트 폴더는 같은 메시지의 복사본이라 제외한다.

def load_gemini() -> list[UsageEvent]:
    root = paths.gemini_tmp()
    by_id: dict[str, UsageEvent] = {}
    anonymous: list[UsageEvent] = []
    for path in _walk_files(root, ".json") or ():
        parts = path.parts
        if len(parts) < 2 or parts[-2] != "chats":
            continue
        name = path.name
        if not name.startswith("session-") or not name.endswith(".json"):
            continue
        obj = parse_json(path.read_bytes()) if path.is_file() else None
        if not isinstance(obj, dict):
            continue
        messages = obj.get("messages")
        if not isinstance(messages, list):
            continue
        for message in messages:
            if not isinstance(message, dict) or message.get("type") != "gemini":
                continue
            tok = message.get("tokens")
            if not isinstance(tok, dict):
                continue
            ts = parse_iso(message.get("timestamp") if isinstance(message.get("timestamp"), str) else None)
            if ts is None:
                continue
            inp = as_int(tok.get("input"))
            cached = as_int(tok.get("cached"))
            out = as_int(tok.get("output"))
            thoughts = as_int(tok.get("thoughts"))
            tool = as_int(tok.get("tool"))
            tokens = as_int(tok.get("total"), inp + out + thoughts + tool)
            if tokens <= 0:
                continue
            model = message.get("model") if isinstance(message.get("model"), str) else "gemini"
            cost = estimate_cost(model, max(0, inp - cached), out + thoughts, cached, 0)
            event = UsageEvent(ts, model, tokens, cost, "google")
            msg_id = message.get("id")
            if isinstance(msg_id, str):
                by_id[msg_id] = event
            else:
                anonymous.append(event)
    return list(by_id.values()) + anonymous


# --- Cursor ----------------------------------------------------------------


@dataclass
class _CursorTurn:
    input_chars: int = 0
    output_chars: int = 0
    input_tokens: int | None = None
    output_tokens: int | None = None
    model: str | None = None
    ts: datetime | None = None


# IDE composer DB와 agent-transcripts를 합친다.
# 토큰이 없으면 글자 수/4로 추정한다. composer에 이미 있는 대화는 트랜스크립트에서 다시 세지 않는다.
def load_cursor() -> list[UsageEvent]:
    composer_events, composer_ids = _load_cursor_composer()
    seen = set(composer_ids)
    return composer_events + _load_cursor_transcripts(seen)


def _load_cursor_composer() -> tuple[list[UsageEvent], list[str]]:
    src = paths.cursor_state_db()
    if src is None or not src.is_file():
        return [], []
    try:
        return with_sqlite_copy(src, "cursor-composer", _read_cursor_composer)
    except SQLiteError:
        return [], []


def _cursor_model(obj: dict) -> str | None:
    model = obj.get("modelType")
    if isinstance(model, str) and model:
        return model
    info = obj.get("modelInfo")
    if isinstance(info, dict):
        name = info.get("modelName")
        if isinstance(name, str) and name:
            return name
    cfg = obj.get("modelConfig")
    if isinstance(cfg, dict):
        name = cfg.get("modelName")
        if isinstance(name, str) and name and name != "default":
            return name
        selected = cfg.get("selectedModels")
        if isinstance(selected, list) and selected and isinstance(selected[0], dict):
            mid = selected[0].get("modelId")
            if isinstance(mid, str) and mid:
                return mid
    name = obj.get("modelName")
    if isinstance(name, str) and name and name != "default":
        return name
    return None


def _cursor_chars(obj: dict) -> int:
    text = obj.get("text")
    count = len(text) if isinstance(text, str) else 0
    thinking = obj.get("thinking")
    if isinstance(thinking, str):
        count += len(thinking)
    elif isinstance(thinking, dict) and isinstance(thinking.get("text"), str):
        count += len(thinking["text"])
    return count


def _cursor_turn(obj: dict) -> _CursorTurn | None:
    kind = as_int(obj.get("type"))
    text = _cursor_chars(obj)
    tokens = obj.get("tokenCount") if isinstance(obj.get("tokenCount"), dict) else None
    input_tok = as_int(tokens.get("inputTokens")) if tokens else None
    output_tok = as_int(tokens.get("outputTokens")) if tokens else None
    created = obj.get("createdAt")
    ts = parse_iso(created) if isinstance(created, str) else parse_epoch_ms(created)
    turn = _CursorTurn(model=_cursor_model(obj), ts=ts)
    if kind == 1:
        turn.input_chars = text
        if input_tok and input_tok > 0:
            turn.input_tokens = input_tok
    else:
        turn.output_chars = text
        if output_tok and output_tok > 0:
            turn.output_tokens = output_tok
        if input_tok and input_tok > 0:
            turn.input_tokens = input_tok
    if turn.input_chars + turn.output_chars <= 0 and (turn.input_tokens or 0) + (turn.output_tokens or 0) <= 0:
        return None
    return turn


def _read_cursor_composer(conn) -> tuple[list[UsageEvent], list[str]]:
    headers: dict[str, tuple[str | None, datetime | None]] = {}
    try:
        rows = conn.execute("SELECT composerId, createdAt, lastUpdatedAt, value FROM composerHeaders")
    except Exception:
        rows = []
    for row in rows:
        cid = row[0]
        if not cid:
            continue
        model = None
        raw = row[3]
        if isinstance(raw, str):
            obj = parse_json(raw)
            if isinstance(obj, dict):
                model = _cursor_model(obj)
        ms = int(row[2] or 0) or int(row[1] or 0)
        headers[str(cid)] = (model, parse_epoch_ms(ms) if ms > 0 else None)

    bubbles: dict[str, list[_CursorTurn]] = {}
    try:
        kv = conn.execute("SELECT key, value FROM cursorDiskKV WHERE key LIKE 'bubbleId:%'")
    except Exception:
        kv = []
    for key, value in kv:
        if not key or not value:
            continue
        parts = str(key).split(":", 2)
        if len(parts) < 3 or parts[0] != "bubbleId":
            continue
        obj = parse_json(value if isinstance(value, str) else str(value))
        if not isinstance(obj, dict):
            continue
        turn = _cursor_turn(obj)
        if turn is None:
            continue
        bubbles.setdefault(parts[1], []).append(turn)

    events: list[UsageEvent] = []
    ids: list[str] = []
    now = datetime.now().astimezone()
    for cid, turns in bubbles.items():
        ids.append(cid)
        header = headers.get(cid, (None, None))
        ordered = sorted(turns, key=lambda t: t.ts or datetime.min.replace(tzinfo=now.tzinfo))
        events.extend(_cursor_events(ordered, header[0] or "cursor-auto", header[1] or now))
    return events, ids


def _cursor_events(turns: list[_CursorTurn], fallback_model: str, fallback_ts: datetime) -> list[UsageEvent]:
    pending_input = 0
    pending_tok: int | None = None
    out: list[UsageEvent] = []

    def emit(turn: _CursorTurn) -> None:
        nonlocal pending_input, pending_tok
        input_tok = turn.input_tokens if turn.input_tokens is not None else pending_tok
        output_tok = turn.output_tokens
        inp = input_tok if input_tok is not None else turn.input_chars // 4
        output = output_tok if output_tok is not None else turn.output_chars // 4
        pending_input = 0
        pending_tok = None
        if inp + output <= 0:
            return
        model = turn.model or fallback_model
        ts = turn.ts or fallback_ts
        cost = estimate_cost(model, inp, output, 0, 0)
        out.append(UsageEvent(ts, model, inp + output, cost, "cursor"))

    for turn in turns:
        if turn.output_chars == 0 and turn.output_tokens is None:
            pending_input += turn.input_chars
            if turn.input_tokens:
                pending_tok = (pending_tok or 0) + turn.input_tokens
            continue
        merged = _CursorTurn(
            input_chars=turn.input_chars + pending_input,
            output_chars=turn.output_chars,
            input_tokens=turn.input_tokens if turn.input_tokens is not None else pending_tok,
            output_tokens=turn.output_tokens,
            model=turn.model,
            ts=turn.ts,
        )
        emit(merged)
    return out


def _load_cursor_summaries() -> dict[str, tuple[str | None, datetime | None]]:
    src = paths.cursor_tracking_db()
    if not src.is_file():
        return {}
    try:
        return with_sqlite_copy(src, "cursor", _read_cursor_summaries)
    except SQLiteError:
        return {}


def _read_cursor_summaries(conn) -> dict[str, tuple[str | None, datetime | None]]:
    out: dict[str, tuple[str | None, datetime | None]] = {}
    try:
        rows = conn.execute("SELECT conversationId, model, updatedAt FROM conversation_summaries")
    except Exception:
        return out
    for cid, model, updated in rows:
        if not cid:
            continue
        ms = int(updated or 0)
        out[str(cid)] = (
            str(model) if model else None,
            datetime.fromtimestamp(ms / 1000).astimezone() if ms > 0 else None,
        )
    return out


def _jsonl_turns(text: str) -> list[_CursorTurn]:
    turns: list[_CursorTurn] = []
    pending = 0
    for obj in iter_jsonl(text):
        role = obj.get("role")
        msg = obj.get("message")
        if not isinstance(role, str) or not isinstance(msg, dict):
            continue
        content = msg.get("content")
        chars = 0
        if isinstance(content, list):
            for block in content:
                if isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str):
                    chars += len(block["text"])
        if role == "user":
            pending += chars
        elif role == "assistant":
            turns.append(_CursorTurn(input_chars=pending, output_chars=chars))
            pending = 0
    return turns


def _text_turns(text: str) -> list[_CursorTurn]:
    turns: list[_CursorTurn] = []
    pending = 0
    chars = 0
    mode = 0

    def flush() -> None:
        nonlocal pending, chars, mode
        if mode == 1:
            pending += chars
        elif mode == 2:
            turns.append(_CursorTurn(input_chars=pending, output_chars=chars))
            pending = 0
        chars = 0

    for raw in text.splitlines():
        line = raw.strip()
        lower = line.lower()
        if lower.startswith("user:"):
            flush()
            mode = 1
            chars = max(0, len(line) - 5)
        elif line.startswith("A:"):
            flush()
            mode = 2
            chars = max(0, len(line) - 2)
        elif mode == 2 and (line.startswith("[Tool call]") or line.startswith("[Tool result]")):
            continue
        elif mode != 0:
            chars += len(line)
    flush()
    return turns


def _load_cursor_transcripts(seen: set[str]) -> list[UsageEvent]:
    root = paths.cursor_projects()
    if not root.is_dir():
        return []
    summaries = _load_cursor_summaries()
    events: list[UsageEvent] = []
    now = datetime.now().astimezone()
    try:
        projects = list(root.iterdir())
    except OSError:
        return []
    for project in projects:
        transcript_root = project / "agent-transcripts"
        if not transcript_root.is_dir():
            continue
        files = list(_walk_files(transcript_root, ".jsonl") or ())
        files += list(_walk_files(transcript_root, ".txt") or ())
        jsonl_stems = {p.with_suffix("").as_posix() for p in files if p.suffix == ".jsonl"}
        # stem comparison must match the Swift dropLast on the relative path.
        jsonl_rel_stems = set()
        rels: list[Path] = []
        for path in files:
            rel = path.relative_to(transcript_root).as_posix()
            rels.append(path)
            if rel.endswith(".jsonl"):
                jsonl_rel_stems.add(rel[:-6])
        for path in rels:
            rel = path.relative_to(transcript_root).as_posix()
            if rel.endswith(".txt") and rel[:-4] in jsonl_rel_stems:
                continue
            stem = path.stem
            if stem in seen:
                continue
            seen.add(stem)
            text = _read_text(path)
            if text is None:
                continue
            summary = summaries.get(stem, (None, None))
            model = summary[0] or "cursor-auto"
            try:
                mtime = datetime.fromtimestamp(path.stat().st_mtime).astimezone()
            except OSError:
                mtime = now
            ts = summary[1] or mtime
            turns = _jsonl_turns(text) if rel.endswith(".jsonl") else _text_turns(text)
            events.extend(_cursor_events(turns, model, ts))
        _ = jsonl_stems
    return events

# grok.db의 usage_events, logs/unified.jsonl, 그다음 세션 곡선의 순이다.
# 공식 로그에 있는 세션은 곡선 추정에서 뺀다.
# --- Grok ------------------------------------------------------------------


def load_grok() -> list[UsageEvent]:
    events: list[UsageEvent] = []
    db = paths.grok_root() / "grok.db"
    if db.is_file():
        events = with_sqlite_copy(db, "grok", _read_grok_db)
    official, sessions = _load_grok_official_logs()
    events.extend(official)
    events.extend(_load_grok_build_sessions(sessions))
    return events


def _read_grok_db(conn) -> list[UsageEvent]:
    events: list[UsageEvent] = []
    rows = conn.execute(
        "SELECT created_at, model, input_tokens, output_tokens, total_tokens, cost_micros FROM usage_events"
    )
    for row in rows:
        ts = parse_iso(str(row[0]) if row[0] is not None else None)
        if ts is None:
            continue
        model = str(row[1] or "grok")
        inp = int(row[2] or 0)
        out = int(row[3] or 0)
        tokens = max(int(row[4] or 0), inp + out)
        if tokens <= 0:
            continue
        micros = float(row[5] or 0)
        cost = micros / 1_000_000 if micros > 0 else estimate_cost(model, inp, out, 0, 0)
        events.append(UsageEvent(ts, model, tokens, cost, "xai"))
    return events


def _grok_session_models() -> dict[str, str]:
    root = paths.grok_root() / "sessions"
    models: dict[str, str] = {}
    if not root.is_dir():
        return models
    try:
        cwds = list(root.iterdir())
    except OSError:
        return models
    for cwd in cwds:
        if not cwd.is_dir():
            continue
        try:
            sessions = list(cwd.iterdir())
        except OSError:
            continue
        for session in sessions:
            summary = parse_json((session / "summary.json").read_bytes()) if (session / "summary.json").is_file() else None
            if isinstance(summary, dict) and isinstance(summary.get("current_model_id"), str) and summary["current_model_id"]:
                models[session.name] = summary["current_model_id"]
    return models


def _load_grok_official_logs() -> tuple[list[UsageEvent], set[str]]:
    log_dir = paths.grok_root() / "logs"
    if not log_dir.is_dir():
        return [], set()
    models = _grok_session_models()
    events: list[UsageEvent] = []
    sessions: set[str] = set()
    try:
        names = list(log_dir.iterdir())
    except OSError:
        return [], set()
    for path in names:
        if path.suffix != ".jsonl":
            continue
        text = _read_text(path)
        if not text:
            continue
        for line in text.splitlines():
            if "inference_done" not in line or "prompt_tokens" not in line:
                continue
            obj = parse_json(line)
            if not isinstance(obj, dict) or obj.get("msg") != "shell.turn.inference_done":
                continue
            ctx = obj.get("ctx")
            if not isinstance(ctx, dict):
                continue
            prompt = as_int(ctx.get("prompt_tokens"))
            cached = min(as_int(ctx.get("cached_prompt_tokens")), prompt)
            output = as_int(ctx.get("completion_tokens"))
            tokens = prompt + output
            if tokens <= 0:
                continue
            ts = parse_iso(obj.get("ts") if isinstance(obj.get("ts"), str) else None) or datetime.now().astimezone()
            sid = obj.get("sid") if isinstance(obj.get("sid"), str) else ""
            if sid:
                sessions.add(sid)
            model = models.get(sid, "grok")
            cost = estimate_cost(model, max(0, prompt - cached), output, cached, 0)
            events.append(UsageEvent(ts, model, tokens, cost, "xai"))
    return events, sessions


def _grok_build_tokens(text: str) -> tuple[int, int, int]:
    turns: dict[str, tuple[int, int]] = {}
    prev_total = -1
    segment_peak = 0
    input_fresh = 0
    for line in text.splitlines():
        if '"totalTokens"' not in line:
            continue
        obj = parse_json(line)
        if not isinstance(obj, dict):
            continue
        params = obj.get("params")
        if not isinstance(params, dict):
            continue
        meta = params.get("_meta")
        if not isinstance(meta, dict) or not isinstance(meta.get("totalTokens"), int):
            continue
        total = meta["totalTokens"]
        if prev_total >= 0 and total < prev_total / 2:
            input_fresh += segment_peak
            segment_peak = 0
        segment_peak = max(segment_peak, total)
        prev_total = total
        prompt_id = meta.get("promptId")
        if isinstance(prompt_id, str):
            if prompt_id in turns:
                turns[prompt_id] = (turns[prompt_id][0], total)
            else:
                turns[prompt_id] = (total, total)
    input_fresh += segment_peak
    sum_first = 0
    output = 0
    for first, last in turns.values():
        sum_first += first
        output += max(0, last - first)
    return input_fresh, max(0, sum_first - input_fresh), output


def _load_grok_build_sessions(covered: set[str]) -> list[UsageEvent]:
    root = paths.grok_root() / "sessions"
    if not root.is_dir():
        return []
    events: list[UsageEvent] = []
    try:
        cwds = list(root.iterdir())
    except OSError:
        return []
    for cwd in cwds:
        if not cwd.is_dir():
            continue
        try:
            sessions = list(cwd.iterdir())
        except OSError:
            continue
        for session in sessions:
            if session.name in covered or not session.is_dir():
                continue
            summary_path = session / "summary.json"
            updates_path = session / "updates.jsonl"
            if not summary_path.is_file() or not updates_path.is_file():
                continue
            summary = parse_json(summary_path.read_bytes())
            updates = _read_text(updates_path)
            if not isinstance(summary, dict) or updates is None:
                continue
            inp, cache_read, output = _grok_build_tokens(updates)
            if inp + output <= 0:
                continue
            model = summary.get("current_model_id") if isinstance(summary.get("current_model_id"), str) else "grok"
            ts_raw = summary.get("updated_at") or summary.get("last_active_at") or summary.get("created_at")
            ts = parse_iso(ts_raw if isinstance(ts_raw, str) else None)
            if ts is None:
                try:
                    ts = datetime.fromtimestamp(updates_path.stat().st_mtime).astimezone()
                except OSError:
                    ts = datetime.now().astimezone()
            cost = estimate_cost(model, inp, output, cache_read, 0)
            events.append(UsageEvent(ts, model, inp + cache_read + output, cost, "xai"))
    return events
