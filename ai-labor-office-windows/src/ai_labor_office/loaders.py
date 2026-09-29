"""로컬 사용량 로더.

각 `load_*`는 Mac UsageStore의 같은 이름 로더와 짝이다.
경로는 paths.py가 고른다. Windows면 %APPDATA%/%USERPROFILE%, 그 외에는 Unix 경로다.
반환은 UsageEvent 목록이다. Codex만 한도 창을 같이 돌려준다.
같은 메시지 id는 마지막 기록만 남긴다. 스트리밍이 같은 id를 여러 번 다시 쓰기 때문이다.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from . import paths
from .jsonutil import as_float, as_int, iter_jsonl, parse_epoch_ms, parse_iso, parse_json
from .pricing import estimate_cost
from .sqliteutil import SQLiteError, with_sqlite_copy

__all__ = [
    "UsageEvent",
    "CodexData",
    "LimitWindowLite",
    "SQLiteError",
    "load_gjc",
    "load_claude",
    "load_codex",
    "load_gemini",
    "load_cursor",
    "load_grok",
    "load_agent_apps",
]


@dataclass
class UsageEvent:
    ts: datetime
    model: str
    tokens: int
    cost: float
    provider: str


@dataclass
class LimitWindowLite:
    id: str
    label: str
    used_fraction: float
    resets_at: datetime | None
    as_of: datetime | None


@dataclass
class CodexData:
    events: list[UsageEvent]
    limits: list[LimitWindowLite]


# Codex rollout cache: append-only files, keyed by size. Process-local, same
# as the macOS static cache.
_codex_cache: dict[str, tuple[int, list[UsageEvent], tuple[datetime, list[LimitWindowLite]] | None]] = {}


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def _walk_files(root: Path, suffix: str):
    if not root.is_dir():
        return
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in ("node_modules", ".git")]
        for name in filenames:
            if name.endswith(suffix):
                yield Path(dirpath) / name


# --- GJC -------------------------------------------------------------------


# stats.db가 없으면 세션 jsonl만 읽는다. 있으면 DB 이벤트에, 기록된 오프셋 이후 로그만 더한다.
def load_gjc() -> list[UsageEvent]:
    src = paths.gjc_stats_db()
    sessions = paths.gjc_sessions()
    if not src.is_file():
        return _load_gjc_sessions(sessions, {})
    events, offsets = with_sqlite_copy(src, "gjc", _read_gjc_db)
    return events + _load_gjc_sessions(sessions, offsets)


def _read_gjc_db(conn) -> tuple[list[UsageEvent], dict[str, int]]:
    events: list[UsageEvent] = []
    has_provider = True
    try:
        rows = conn.execute(
            "SELECT timestamp, model, total_tokens, cost_total, provider FROM messages"
        )
    except Exception:
        has_provider = False
        rows = conn.execute("SELECT timestamp, model, total_tokens, cost_total FROM messages")
    for row in rows:
        model = row[1]
        if not model:
            continue
        provider = (row[4] or "") if has_provider else ""
        events.append(
            UsageEvent(
                ts=datetime.fromtimestamp(int(row[0]) / 1000).astimezone(),
                model=str(model),
                tokens=int(row[2] or 0),
                cost=float(row[3] or 0),
                provider=str(provider),
            )
        )
    offsets: dict[str, int] = {}
    try:
        for path, offset in conn.execute("SELECT session_file, offset FROM file_offsets"):
            if path:
                offsets[str(path)] = int(offset or 0)
    except Exception:
        pass
    return events, offsets


def _load_gjc_sessions(root: Path, offsets: dict[str, int]) -> list[UsageEvent]:
    by_id: dict[str, UsageEvent] = {}
    anonymous: list[UsageEvent] = []
    for path in _walk_files(root, ".jsonl") or ():
        start = offsets.get(str(path), 0)
        try:
            size = path.stat().st_size
        except OSError:
            continue
        if size <= start:
            continue
        try:
            with path.open("rb") as handle:
                handle.seek(start)
                text = handle.read().decode("utf-8", errors="replace")
        except OSError:
            continue
        for obj in iter_jsonl(text):
            if obj.get("type") != "message":
                continue
            msg = obj.get("message")
            if not isinstance(msg, dict) or msg.get("role") != "assistant":
                continue
            model = msg.get("model")
            usage = msg.get("usage")
            if not isinstance(model, str) or not isinstance(usage, dict):
                continue
            ts = parse_iso(obj.get("timestamp") or msg.get("timestamp"))
            if ts is None:
                continue
            inp = as_int(usage.get("input"))
            out = as_int(usage.get("output"))
            cache_read = as_int(usage.get("cacheRead"))
            cache_write = as_int(usage.get("cacheWrite"))
            tokens = as_int(usage.get("totalTokens"), inp + out + cache_read + cache_write)
            if tokens <= 0:
                continue
            cost_obj = usage.get("cost")
            recorded = as_float(cost_obj.get("total")) if isinstance(cost_obj, dict) else None
            cost = recorded if recorded is not None else estimate_cost(
                model, inp, out, cache_read, cache_write
            )
            event = UsageEvent(ts, model, tokens, cost, str(msg.get("provider") or ""))
            msg_id = obj.get("id")
            if isinstance(msg_id, str):
                by_id[msg_id] = event
            else:
                anonymous.append(event)
    return list(by_id.values()) + anonymous


# --- Claude Code -----------------------------------------------------------


# ~/.claude/projects/**/*.jsonl 의 assistant 메시지만 센다.
# 같은 message id는 스트리밍 재기록이라 마지막 것만 남긴다. 비용이 없으면 pricing.py로 추정한다.
def load_claude() -> list[UsageEvent]:
    by_id: dict[str, UsageEvent] = {}
    anonymous: list[UsageEvent] = []
    for path in _walk_files(paths.claude_projects(), ".jsonl") or ():
        text = _read_text(path)
        if not text:
            continue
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
            event = UsageEvent(ts, model, tokens, cost, "anthropic")
            msg_id = msg.get("id")
            if isinstance(msg_id, str):
                by_id[msg_id] = event
            else:
                anonymous.append(event)
    return list(by_id.values()) + anonymous


# --- Codex -----------------------------------------------------------------


# ~/.codex/sessions/**/*.jsonl. 롤아웃은 append-only라 파일 크기가 같으면 캐시를 쓴다.
# 가장 최근 rate_limits가 GPT 5시간·주간 창이 된다.
def load_codex() -> CodexData:
    root = paths.codex_sessions()
    events: list[UsageEvent] = []
    newest: tuple[datetime, list[LimitWindowLite]] | None = None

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
    now = datetime.now().astimezone()
    live = [
        window
        for window in (newest[1] if newest else [])
        if (window.resets_at or datetime.max.replace(tzinfo=now.tzinfo)) > now
    ]
    return CodexData(events, live)


def _parse_codex_rollout(path: Path):
    text = _read_text(path)
    if not text:
        return [], None
    events: list[UsageEvent] = []
    newest: tuple[datetime, list[LimitWindowLite]] | None = None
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


def _codex_windows(rate_limits: dict, as_of: datetime) -> list[LimitWindowLite]:
    def window(key: str) -> LimitWindowLite | None:
        raw = rate_limits.get(key)
        if not isinstance(raw, dict):
            return None
        used = as_float(raw.get("used_percent"))
        minutes = as_int(raw.get("window_minutes"), -1)
        if used is None or minutes < 0 or "window_minutes" not in raw:
            return None
        if minutes <= 360:
            wid, label = "5h", "GPT 5 Hour"
        elif minutes == 10080:
            wid, label = "7d", "GPT Weekly"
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
        return LimitWindowLite(wid, label, used / 100, resets, as_of)

    out: list[LimitWindowLite] = []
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
