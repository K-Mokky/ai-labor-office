"""프로바이더 한도 조회.

Mac 프로브와 같은 엔드포인트와 같은 순서를 쓴다. 한도는 각 AI의 공식 앱·CLI 로그인으로만 읽는다.
- Claude: Claude Code 로그인(~/.claude/.credentials.json). 만료되면 `claude -p /usage`로 CLI가 직접 갱신하게 한다.
- GPT: `codex app-server`의 `account/rateLimits/read`. 실패하면 Codex 세션 기록의 마지막 한도.
- Gemini: 실행 중인 Antigravity 언어 서버, 그다음 Gemini CLI 로그인으로 Code Assist 할당량.
- Grok: Grok CLI OIDC(갱신하면 auth.json에 다시 기록). Cursor: IDE 토큰(갱신은 메모리에만).
못 읽으면 LimitReport.issue에 이유와 해결 방법을 담는다.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from . import paths
from .jsonutil import as_float, parse_epoch_ms, parse_iso
from .models import LimitWindow, pretty_model_name
from .sqliteutil import SQLiteError, with_sqlite_copy

ANTHROPIC_USAGE = "https://api.anthropic.com/api/oauth/usage"
ANTHROPIC_BETA = "oauth-2025-04-20"
CODE_ASSIST = "https://cloudcode-pa.googleapis.com/v1internal"
GOOGLE_TOKEN = "https://oauth2.googleapis.com/token"
GROK_CREDITS = "https://cli-chat-proxy.grok.com/v1/billing?format=credits"
CURSOR_USAGE = "https://api2.cursor.sh/aiserver.v1.DashboardService/GetCurrentPeriodUsage"
CURSOR_TOKEN = "https://api2.cursor.sh/oauth/token"
CURSOR_CLIENT_FALLBACK = "KbZUR41cY7W6zRSdpSUJ7I7mLYBKOCmB"

_TIMEOUT = 8
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _request(url: str, *, method: str = "GET", headers: dict | None = None,
             data: bytes | None = None, timeout: float = _TIMEOUT,
             context: ssl.SSLContext | None = None) -> tuple[int, bytes]:
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=context) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()
    except (urllib.error.URLError, TimeoutError, OSError):
        return 0, b""


def _json_object(status: int, body: bytes) -> dict | None:
    if status != 200 or not body:
        return None
    try:
        obj = json.loads(body)
    except json.JSONDecodeError:
        return None
    return obj if isinstance(obj, dict) else None


def _form(fields: dict[str, str]) -> bytes:
    return urllib.parse.urlencode(fields, quote_via=urllib.parse.quote).encode("utf-8")


# --- report + cache ----------------------------------------------------------


@dataclass
class LimitReport:
    windows: list[LimitWindow] = field(default_factory=list)
    issue: str | None = None


class ProbeCache:
    """Spaces out live reads and keeps the last good windows.

    The Claude usage endpoint answers bursts with 429, and other clients poll
    the same account. After a failure the last good windows stay visible,
    stamped with their fetch time, until their reset time passes.
    """

    def __init__(self, interval: float, backoff: float) -> None:
        self.interval = interval
        self.backoff = backoff
        self._good: tuple[list[LimitWindow], datetime] | None = None
        self._last_live: float | None = None
        self._last_failed = False
        self._issue: str | None = None
        self._lock = threading.Lock()

    def _stamped(self, now: datetime) -> list[LimitWindow]:
        if not self._good:
            return []
        windows, at = self._good
        return [
            LimitWindow(w.id, w.label, w.used_fraction, w.resets_at, at)
            for w in windows
            if w.resets_at is None or w.resets_at > now
        ]

    def read(self, live, interval: float | None = None) -> LimitReport:
        """`interval` overrides the spacing after a good read for this call, so a
        caller can read faster while the account is busy. A failed read always
        waits out `backoff`."""
        with self._lock:
            now = datetime.now().astimezone()
            wait = self.backoff if self._last_failed else (self.interval if interval is None else interval)
            if self._last_live is not None and time.monotonic() < self._last_live + wait:
                return LimitReport(self._stamped(now), self._issue)
            report = live()
            self._last_live = time.monotonic()
            if report.issue is None and report.windows and all(w.as_of is None for w in report.windows):
                self._good = (report.windows, now)
                self._issue = None
                self._last_failed = False
                return report
            self._issue = report.issue
            self._last_failed = True
            kept = self._stamped(now)
            return LimitReport(kept, report.issue) if kept else report

    def expire(self) -> None:
        """Makes the next read go live, e.g. right after the user logs in again."""
        with self._lock:
            self._last_live = None


# --- official CLIs ------------------------------------------------------------


_cli_cache: dict[str, str | None] = {}


def find_cli(name: str) -> str | None:
    """The CLI the user runs: PATH first, then the usual install folders."""
    if name in _cli_cache:
        return _cli_cache[name]
    home = paths.home()
    extra = [
        home / ".local" / "bin",
        home / ".claude" / "local",
        home / ".grok" / "bin",
        home / ".npm-global" / "bin",
        home / ".bun" / "bin",
        paths.appdata() / "npm",
        paths.localappdata() / "Programs" / "claude",
        "/opt/homebrew/bin",
        "/usr/local/bin",
    ]
    search = os.pathsep.join([os.environ.get("PATH", "")] + [str(p) for p in extra])
    found = shutil.which(name, path=search)
    _cli_cache[name] = found
    return found


def run_cli(args: list[str], timeout: float, stdin: bytes | None = None) -> tuple[int, bytes] | None:
    try:
        done = subprocess.run(
            args,
            input=stdin,
            stdin=None if stdin is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            cwd=tempfile.gettempdir(),
            timeout=timeout,
            creationflags=_NO_WINDOW,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.returncode, done.stdout


def converse_cli(args: list[str], requests: list[dict], timeout: float, match) -> dict | None:
    """Writes JSON-lines requests to a server CLI and returns the first reply `match` accepts."""
    try:
        proc = subprocess.Popen(
            args,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            cwd=tempfile.gettempdir(),
            creationflags=_NO_WINDOW,
        )
    except OSError:
        return None
    answer: list[dict] = []

    def reader() -> None:
        assert proc.stdout is not None
        for raw in proc.stdout:
            try:
                obj = json.loads(raw)
            except (json.JSONDecodeError, UnicodeDecodeError):
                continue
            if isinstance(obj, dict) and match(obj):
                answer.append(obj)
                return

    thread = threading.Thread(target=reader, daemon=True)
    thread.start()
    try:
        assert proc.stdin is not None
        for req in requests:
            proc.stdin.write(json.dumps(req).encode("utf-8") + b"\n")
        proc.stdin.flush()  # stdin stays open: closing it makes the server exit first
        thread.join(timeout)
    except OSError:
        pass
    finally:
        proc.kill()
        proc.wait()
    return answer[0] if answer else None


# --- Claude quota ----------------------------------------------------------

_CLAUDE_LOGIN = "아래 로그인 버튼을 누르거나 터미널에서 claude auth login 을 실행하세요."
# 3분에 한 번. Claude Code가 로그를 쓰는 중이면 30초에 한 번. 429면 3분 쉬다.
_claude_cache = ProbeCache(180, 180)
CLAUDE_BUSY_INTERVAL = 30
_claude_last_renewal = 0.0


def _claude_credentials() -> tuple[str, float] | None:
    raws: list[str] = []
    if sys.platform == "darwin":
        out = run_cli(["/usr/bin/security", "find-generic-password", "-s", "Claude Code-credentials", "-w"], 5)
        if out and out[0] == 0:
            raws.append(out[1].decode("utf-8", "replace"))
    try:
        raws.append(paths.claude_credentials().read_text(encoding="utf-8"))
    except OSError:
        pass
    for raw in raws:
        try:
            obj = json.loads(raw)
        except json.JSONDecodeError:
            continue
        oauth = obj.get("claudeAiOauth") if isinstance(obj, dict) else None
        if not isinstance(oauth, dict):
            continue
        token = oauth.get("accessToken")
        expires = as_float(oauth.get("expiresAt"))
        if isinstance(token, str) and expires is not None:  # "" = refresh failed: expired
            return token, expires / 1000
    return None


def _claude_renew_via_cli() -> bool:
    """`claude -p /usage` is a local slash command ($0) that loads and, when
    needed, refreshes the CLI's own login. The refresh token rotates on use, so
    this app never spends it itself."""
    global _claude_last_renewal
    if time.monotonic() - _claude_last_renewal < 15 * 60 and _claude_last_renewal:
        return False
    claude = find_cli("claude")
    if not claude:
        return False
    _claude_last_renewal = time.monotonic()
    args = [claude, "-p", "/usage", "--output-format", "json", "--no-session-persistence", "--strict-mcp-config"]
    return run_cli(args, 60) is not None


def parse_claude_usage(obj: dict) -> list[LimitWindow]:
    windows: list[LimitWindow] = []
    for wid, key, label in (("5h", "five_hour", "5시간 한도"), ("7d", "seven_day", "7일 한도")):
        raw = obj.get(key)
        if not isinstance(raw, dict):
            continue
        percent = as_float(raw.get("utilization"))
        if percent is None:
            continue
        resets = raw.get("resets_at")
        windows.append(LimitWindow(wid, label, percent / 100, parse_iso(resets if isinstance(resets, str) else None)))
    return windows


def _claude_live() -> LimitReport:
    creds = _claude_credentials()
    if (creds is None or creds[1] - time.time() < 300) and _claude_renew_via_cli():
        creds = _claude_credentials()
    if creds is None:
        return LimitReport(issue=f"Claude Code에 로그인돼 있지 않아요. {_CLAUDE_LOGIN}")
    token, expires = creds
    if not token or expires - time.time() < 300:
        return LimitReport(issue=f"Claude 로그인이 만료됐어요. {_CLAUDE_LOGIN}")
    status, body = _request(ANTHROPIC_USAGE, headers={"Authorization": f"Bearer {token}", "anthropic-beta": ANTHROPIC_BETA})
    if status == 200:
        windows = parse_claude_usage(_json_object(status, body) or {})
        return LimitReport(windows) if windows else LimitReport(issue="Claude 한도 응답을 읽지 못했어요.")
    if status in (401, 403):
        return LimitReport(issue=f"Claude가 로그인을 거부했어요. {_CLAUDE_LOGIN}")
    return LimitReport(issue="Claude 한도 서버가 응답하지 않았어요(요청 제한 또는 네트워크). 곧 다시 읽어요.")


def fetch_claude_limits(busy: bool = False) -> LimitReport:
    return _claude_cache.read(_claude_live, CLAUDE_BUSY_INTERVAL if busy else None)


def claude_login_changed() -> None:
    global _claude_last_renewal
    _claude_cache.expire()
    _claude_last_renewal = 0.0


_ANSI = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b\[[0-9;?]*[@-~]")


class ClaudeLogin:
    """Runs `claude auth login`: the CLI opens the browser and takes the login on
    a localhost callback; if the browser can't reach it, the CLI waits for a
    pasted code on stdin. The app never handles the OAuth tokens itself."""

    TIMEOUT = 10 * 60

    def __init__(self, on_change) -> None:
        self.on_change = on_change
        self.state = "idle"  # idle | waiting | failed | succeeded
        self.manual_url: str | None = None
        self.error: str | None = None
        self._proc: subprocess.Popen | None = None
        self._stopped = False

    @property
    def running(self) -> bool:
        return self.state == "waiting"

    def start(self) -> None:
        if self._proc is not None:
            return
        claude = find_cli("claude")
        if not claude:
            self._set("failed", error="Claude Code CLI를 찾지 못했어요. 설치한 뒤 다시 눌러 주세요.")
            return
        try:
            self._proc = subprocess.Popen(
                [claude, "auth", "login", "--claudeai"],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                cwd=tempfile.gettempdir(), creationflags=_NO_WINDOW,
            )
        except OSError as exc:
            self._set("failed", error=f"claude auth login 을 실행하지 못했어요: {exc}")
            return
        self._stopped = False
        self.manual_url = None
        self._set("waiting")
        threading.Thread(target=self._watch, args=(self._proc,), daemon=True).start()
        threading.Timer(self.TIMEOUT, self._expire, args=(self._proc,)).start()

    def submit(self, code: str) -> None:
        code = code.strip()
        proc = self._proc
        if not code or proc is None or proc.stdin is None:
            return
        try:
            proc.stdin.write((code + "\n").encode("utf-8"))
            proc.stdin.flush()
        except OSError:
            pass

    def cancel(self) -> None:
        self._stopped = True
        if self._proc is not None:
            self._proc.terminate()

    def _expire(self, proc) -> None:
        if self._proc is proc:
            self.cancel()

    def _watch(self, proc: subprocess.Popen) -> None:
        output = ""
        assert proc.stdout is not None
        while True:
            chunk = proc.stdout.read1(4096) if hasattr(proc.stdout, "read1") else proc.stdout.read(1)
            if not chunk:
                break
            output += chunk.decode("utf-8", "replace")
            if self.manual_url is None:
                url = manual_login_url(output)
                if url:
                    self.manual_url = url
                    self.on_change()
        code = proc.wait()
        self._proc = None
        if code == 0:
            claude_login_changed()
            self._set("succeeded")
        elif self._stopped:
            self._set("idle")
        else:
            self._set("failed", error=login_failure(output))

    def _set(self, state: str, error: str | None = None) -> None:
        self.state = state
        self.error = error
        self.on_change()


def manual_login_url(output: str) -> str | None:
    text = _ANSI.sub("", output)
    match = re.search(r"visit:\s*(https://\S+)", text)
    return match.group(1) if match else None


def login_failure(output: str) -> str:
    # The error follows the prompt on the same line: "Paste code here if prompted > Login failed: …".
    lines = [line.split("> ")[-1].strip() for line in _ANSI.sub("", output).splitlines()]
    lines = [line for line in lines if line and "http" not in line and not line.startswith("Paste code")]
    message = "로그인하지 못했어요" + (f": {lines[-1]}." if lines else ".")
    if "status code 400" in output:
        message += " 코드가 맞는지 확인하고 다시 눌러 주세요."
    return message


# --- GPT quota (Codex CLI) ---------------------------------------------------

_codex_cache = ProbeCache(120, 120)


def codex_slot(minutes: int) -> tuple[str, str] | None:
    if minutes <= 360:
        return "5h", "5시간 한도"
    if minutes == 10080:
        return "7d", "주간 한도"
    return None


def parse_codex_rate_limits(snapshot: dict) -> list[LimitWindow]:
    out: list[LimitWindow] = []
    for key in ("primary", "secondary"):
        raw = snapshot.get(key)
        if not isinstance(raw, dict):
            continue
        used = as_float(raw.get("usedPercent"))
        minutes = as_float(raw.get("windowDurationMins"))
        slot = codex_slot(int(minutes)) if minutes is not None else None
        if used is None or slot is None or any(w.id == slot[0] for w in out):
            continue
        resets = as_float(raw.get("resetsAt"))
        out.append(LimitWindow(slot[0], slot[1], used / 100,
                               datetime.fromtimestamp(resets).astimezone() if resets else None))
    return out


def _codex_live() -> LimitReport:
    codex = find_cli("codex")
    if not codex:
        return LimitReport(issue="Codex CLI를 찾지 못했어요. 세션 기록에 남은 한도만 보여줘요.")
    requests = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize",
         "params": {"clientInfo": {"name": "ai-labor-office", "version": "0"}}},
        {"jsonrpc": "2.0", "method": "initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "account/rateLimits/read"},
    ]
    reply = converse_cli([codex, "app-server"], requests, 20, lambda o: o.get("id") == 2)
    if reply is None:
        return LimitReport(issue="Codex CLI가 응답하지 않았어요.")
    err = reply.get("error")
    if isinstance(err, dict):
        msg = str(err.get("message") or "").lower()
        if "auth" in msg:
            return LimitReport(issue="Codex에 로그인돼 있지 않아요. 터미널에서 codex login 을 실행하세요.")
        return LimitReport(issue="Codex 한도를 읽지 못했어요.")
    result = reply.get("result") if isinstance(reply.get("result"), dict) else {}
    limits = result.get("rateLimits")
    if not isinstance(limits, dict):
        return LimitReport(issue="Codex 한도 응답을 읽지 못했어요.")
    windows = parse_codex_rate_limits(limits)
    return LimitReport(windows, None if windows else "이 플랜에는 5시간·주간 한도가 없어요.")


def fetch_gpt_limits(log_fallback: list[LimitWindow]) -> LimitReport:
    report = _codex_cache.read(_codex_live)
    if report.windows:
        return report
    now = datetime.now().astimezone()
    fresh = [w for w in log_fallback if w.resets_at is None or w.resets_at > now]
    return LimitReport(fresh, report.issue)


# --- Gemini quota (Antigravity / Gemini CLI) ---------------------------------

_gemini_cache = ProbeCache(120, 120)
_GEMINI_LOGIN = "Antigravity를 켜 두거나 터미널에서 gemini 로 로그인하세요."
_gemini_client: tuple[str, str] | None | bool = False


def _most_used(models: list[tuple[str, float, datetime | None]], source: str) -> LimitWindow | None:
    if not models:
        return None
    label, remaining, resets = min(models, key=lambda m: m[1])
    return LimitWindow("5h", f"{source} · {label}", min(max(1 - remaining, 0), 1), resets)


def parse_antigravity_status(obj: dict) -> list[LimitWindow]:
    status = obj.get("userStatus") if isinstance(obj.get("userStatus"), dict) else {}
    data = status.get("cascadeModelConfigData") if isinstance(status.get("cascadeModelConfigData"), dict) else {}
    models = []
    for config in data.get("clientModelConfigs") or []:
        quota = config.get("quotaInfo") if isinstance(config, dict) else None
        if not isinstance(quota, dict):
            continue
        # proto3 JSON omits zero values: a quota with no fraction is spent.
        remaining = as_float(quota.get("remainingFraction")) or 0.0
        reset = quota.get("resetTime")
        models.append((str(config.get("label") or "Gemini"), remaining, parse_iso(reset if isinstance(reset, str) else None)))
    window = _most_used(models, "Antigravity")
    return [window] if window else []


def parse_gemini_buckets(obj: dict) -> LimitWindow | None:
    models = []
    for bucket in obj.get("buckets") or []:
        if not isinstance(bucket, dict):
            continue
        remaining = as_float(bucket.get("remainingFraction"))
        if remaining is None:
            continue
        reset = bucket.get("resetTime")
        models.append((pretty_model_name(str(bucket.get("modelId") or "gemini")), remaining,
                       parse_iso(reset if isinstance(reset, str) else None)))
    return _most_used(models, "Gemini CLI")


def _antigravity_servers() -> list[tuple[str, list[int]]]:
    """(csrf token, candidate ports) for each running Antigravity language server."""
    rows: list[tuple[int, str]] = []
    if sys.platform == "win32":
        script = ("Get-CimInstance Win32_Process -Filter \"Name like 'language_server%'\" | "
                  "Select-Object ProcessId,CommandLine | ConvertTo-Json")
        out = run_cli(["powershell", "-NoProfile", "-Command", script], 10)
        try:
            data = json.loads(out[1]) if out and out[1].strip() else []
        except json.JSONDecodeError:
            data = []
        for item in data if isinstance(data, list) else [data]:
            if isinstance(item, dict) and item.get("CommandLine"):
                rows.append((int(item.get("ProcessId") or 0), str(item["CommandLine"])))
    else:
        out = run_cli(["/bin/ps", "-axww", "-o", "pid=,command="], 5)
        for line in (out[1].decode("utf-8", "replace").splitlines() if out else []):
            parts = line.strip().split(None, 1)
            if len(parts) == 2 and parts[0].isdigit():
                rows.append((int(parts[0]), parts[1]))
    servers = []
    for pid, command in rows:
        if "language_server" not in command or "antigravity" not in command.lower():
            continue
        csrf = re.search(r"--csrf_token[= ](\S+)", command)
        if not csrf:
            continue
        ports = _listening_ports(pid)
        ext = re.search(r"--extension_server_port[= ](\d+)", command)
        if ext:
            ports = [p for p in ports if p != int(ext.group(1))] + [int(ext.group(1))]
        if ports:
            servers.append((csrf.group(1), ports))
    return servers


def _listening_ports(pid: int) -> list[int]:
    if sys.platform == "win32":
        out = run_cli(["netstat", "-ano", "-p", "TCP"], 10)
        lines = out[1].decode("utf-8", "replace").splitlines() if out else []
        found = [re.search(r":(\d+)\s", line) for line in lines
                 if "LISTENING" in line and line.strip().endswith(str(pid))]
    else:
        out = run_cli(["/usr/sbin/lsof", "-nP", "-a", "-iTCP", "-sTCP:LISTEN", "-p", str(pid)], 5)
        lines = out[1].decode("utf-8", "replace").splitlines() if out else []
        found = [re.search(r":(\d+) \(LISTEN\)", line) for line in lines]
    return list(dict.fromkeys(int(m.group(1)) for m in found if m))


def _antigravity_live() -> list[LimitWindow] | None:
    loopback = ssl.create_default_context()
    loopback.check_hostname = False
    loopback.verify_mode = ssl.CERT_NONE  # the language server's self-signed loopback cert
    body = json.dumps({"metadata": {"ideName": "antigravity", "extensionName": "antigravity", "locale": "en"}}).encode()
    for csrf, ports in _antigravity_servers():
        for port in ports:
            for scheme in ("https", "http"):
                status, data = _request(
                    f"{scheme}://127.0.0.1:{port}/exa.language_server_pb.LanguageServerService/GetUserStatus",
                    method="POST",
                    headers={"Content-Type": "application/json", "Connect-Protocol-Version": "1",
                             "X-Codeium-Csrf-Token": csrf},
                    data=body,
                    timeout=4,
                    context=loopback if scheme == "https" else None,
                )
                obj = _json_object(status, data)
                if obj and "userStatus" in obj:
                    return parse_antigravity_status(obj)
    return None


def _gemini_cli_client() -> tuple[str, str] | None:
    """The installed-app OAuth client the Gemini CLI ships in its bundle."""
    global _gemini_client
    if _gemini_client is not False:
        return _gemini_client or None
    found = None
    gemini = find_cli("gemini")
    if gemini:
        real = os.path.realpath(gemini)
        candidates = [os.path.dirname(real)]
        # npm on Windows installs a .cmd shim next to node_modules.
        candidates.append(os.path.join(os.path.dirname(gemini), "node_modules", "@google", "gemini-cli", "bundle"))
        for folder in candidates:
            try:
                names = [n for n in os.listdir(folder) if n.endswith(".js")]
            except OSError:
                continue
            for name in names:
                try:
                    with open(os.path.join(folder, name), encoding="utf-8", errors="ignore") as fh:
                        text = fh.read()
                except OSError:
                    continue
                cid = re.search(r'OAUTH_CLIENT_ID = "([^"]+)"', text)
                secret = re.search(r'OAUTH_CLIENT_SECRET = "([^"]+)"', text)
                if cid and secret:
                    found = (cid.group(1), secret.group(1))
                    break
            if found:
                break
    _gemini_client = found
    return found


def _gemini_post(method: str, token: str, body: dict) -> dict | None:
    status, data = _request(
        f"{CODE_ASSIST}:{method}",
        method="POST",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        data=json.dumps(body).encode("utf-8"),
    )
    return _json_object(status, data)


def _gemini_cli_live() -> LimitReport:
    try:
        creds = json.loads((paths.gemini_root() / "oauth_creds.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return LimitReport(issue=f"Gemini 로그인을 찾지 못했어요. {_GEMINI_LOGIN}")
    if not isinstance(creds, dict):
        return LimitReport(issue=f"Gemini 로그인을 찾지 못했어요. {_GEMINI_LOGIN}")
    token = creds.get("access_token")
    expiry = as_float(creds.get("expiry_date")) or 0
    if not isinstance(token, str) or expiry / 1000 - time.time() < 60:
        token = None
        client = _gemini_cli_client()
        refresh = creds.get("refresh_token")
        if client and isinstance(refresh, str):
            # Google refresh tokens do not rotate: renewing in memory leaves the CLI logged in.
            status, data = _request(GOOGLE_TOKEN, method="POST",
                                    headers={"Content-Type": "application/x-www-form-urlencoded"},
                                    data=_form({"grant_type": "refresh_token", "refresh_token": refresh,
                                                "client_id": client[0], "client_secret": client[1]}))
            obj = _json_object(status, data)
            token = obj.get("access_token") if obj else None
    if not isinstance(token, str):
        return LimitReport(issue=f"Gemini CLI 로그인이 만료됐어요. {_GEMINI_LOGIN}")
    load = _gemini_post("loadCodeAssist", token, {"metadata": {
        "ideType": "IDE_UNSPECIFIED", "platform": "PLATFORM_UNSPECIFIED", "pluginType": "GEMINI"}})
    project = load.get("cloudaicompanionProject") if load else None
    if isinstance(project, dict):
        project = project.get("id")
    if not isinstance(project, str):
        return LimitReport(issue="Gemini Code Assist 프로젝트를 찾지 못했어요.")
    quota = _gemini_post("retrieveUserQuota", token, {"project": project})
    if quota is None:
        return LimitReport(issue="Gemini 한도를 읽지 못했어요.")
    window = parse_gemini_buckets(quota)
    return LimitReport([window]) if window else LimitReport(issue="Gemini 한도 응답이 비어 있어요.")


def _gemini_live() -> LimitReport:
    windows = _antigravity_live()
    return LimitReport(windows) if windows else _gemini_cli_live()


def fetch_gemini_limits() -> LimitReport:
    return _gemini_cache.read(_gemini_live)


# --- Grok quota ------------------------------------------------------------


@dataclass
class GrokProduct:
    name: str
    percent: float | None


@dataclass
class GrokBilling:
    used_percent: float
    period_start: datetime | None
    period_end: datetime | None
    products: list[GrokProduct] = field(default_factory=list)
    fetched_at: datetime = field(default_factory=lambda: datetime.now().astimezone())

    @property
    def fraction(self) -> float:
        return min(max(self.used_percent / 100, 0), 1)

    def weekly_window(self) -> LimitWindow:
        return LimitWindow("7d", "주간 한도", self.fraction, self.period_end, self.fetched_at)


def _grok_write_auth(obj: dict) -> None:
    path = paths.grok_root() / "auth.json"
    try:
        path.write_text(json.dumps(obj, indent=2), encoding="utf-8")
        os.chmod(path, 0o600)
    except OSError:
        pass


def _grok_refresh(entry: dict, key: str, all_obj: dict) -> str | None:
    refresh = entry.get("refresh_token")
    client_id = entry.get("oidc_client_id")
    issuer = entry.get("oidc_issuer")
    if not all(isinstance(v, str) and v for v in (refresh, client_id, issuer)):
        return None
    status, body = _request(
        issuer.rstrip("/") + "/oauth2/token",
        method="POST",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        data=_form({
            "grant_type": "refresh_token",
            "refresh_token": refresh,
            "client_id": client_id,
        }),
    )
    obj = _json_object(status, body)
    if not obj or not isinstance(obj.get("access_token"), str) or not obj["access_token"]:
        return None
    updated = dict(entry)
    updated["key"] = obj["access_token"]
    if isinstance(obj.get("refresh_token"), str) and obj["refresh_token"]:
        updated["refresh_token"] = obj["refresh_token"]
    expires_in = as_float(obj.get("expires_in")) or 21600
    now = datetime.now().astimezone()
    updated["expires_at"] = (now + timedelta(seconds=expires_in)).isoformat()
    updated["create_time"] = now.isoformat()
    merged = dict(all_obj)
    merged[key] = updated
    _grok_write_auth(merged)
    return obj["access_token"]


def _grok_token() -> str | None:
    path = paths.grok_root() / "auth.json"
    if path.is_file():
        try:
            obj = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            obj = None
        if isinstance(obj, dict):
            for key, value in obj.items():
                if not isinstance(value, dict):
                    continue
                access = value.get("key")
                if not isinstance(access, str) or not access:
                    continue
                expiry = parse_iso(value.get("expires_at") if isinstance(value.get("expires_at"), str) else None)
                if expiry and (expiry - datetime.now().astimezone()).total_seconds() > 60:
                    return access
                refreshed = _grok_refresh(value, key, obj)
                if refreshed:
                    return refreshed
                if expiry is None:
                    return access
    env = os.environ.get("XAI_API_KEY")
    return env or None


_GROK_LOGIN = "터미널에서 grok login 을 실행하세요."


def fetch_grok_billing() -> tuple[GrokBilling | None, str | None]:
    if not (paths.grok_root() / "auth.json").is_file():
        return None, f"Grok CLI에 로그인돼 있지 않아요. {_GROK_LOGIN}"
    token = _grok_token()
    if not token:
        return None, f"Grok 로그인이 만료됐어요. {_GROK_LOGIN}"
    billing = _grok_live(token)
    if billing is None:
        return None, f"Grok 한도를 읽지 못했어요. 로그인이 만료됐다면 {_GROK_LOGIN}"
    return billing, None


def _grok_live(token: str) -> GrokBilling | None:
    status, body = _request(
        GROK_CREDITS,
        headers={"Authorization": f"Bearer {token}", "X-XAI-Token-Auth": "xai-grok-cli"},
    )
    obj = _json_object(status, body)
    if not obj:
        return None
    config = obj.get("config")
    if not isinstance(config, dict):
        return None
    percent = as_float(config.get("creditUsagePercent"))
    if percent is None:
        return None
    period = config.get("currentPeriod") if isinstance(config.get("currentPeriod"), dict) else {}
    end = parse_iso((period.get("end") or config.get("billingPeriodEnd")) if isinstance(period.get("end") or config.get("billingPeriodEnd"), str) else None)
    start = parse_iso((period.get("start") or config.get("billingPeriodStart")) if isinstance(period.get("start") or config.get("billingPeriodStart"), str) else None)
    products: list[GrokProduct] = []
    rows = config.get("productUsage")
    if isinstance(rows, list):
        for row in rows:
            if not isinstance(row, dict):
                continue
            name = row.get("product")
            if not isinstance(name, str) or not name:
                continue
            products.append(GrokProduct(name, as_float(row.get("usagePercent"))))
    return GrokBilling(percent, start, end, products)


# --- Cursor quota ----------------------------------------------------------


@dataclass
class CursorBilling:
    used_percent: float
    period_start: datetime | None
    period_end: datetime | None
    fetched_at: datetime = field(default_factory=lambda: datetime.now().astimezone())

    @property
    def fraction(self) -> float:
        return min(max(self.used_percent / 100, 0), 1)

    def monthly_window(self) -> LimitWindow:
        return LimitWindow("7d", "월간 한도", self.fraction, self.period_end, self.fetched_at)


def _cursor_item(key: str) -> str | None:
    src = paths.cursor_state_db()
    if src is None or not src.is_file():
        return None
    escaped = key.replace("'", "''")

    def read(conn):
        try:
            row = conn.execute(f"SELECT value FROM ItemTable WHERE key = '{escaped}'").fetchone()
        except Exception:
            return None
        if not row or not row[0]:
            return None
        text = str(row[0])
        return text or None

    try:
        return with_sqlite_copy(src, "cursor-auth", read)
    except SQLiteError:
        return None


def _cursor_client_id() -> str:
    raw = _cursor_item(
        "src.vs.platform.reactivestorage.browser.reactiveStorageServiceImpl.persistentStorage.applicationUser"
    )
    if raw:
        try:
            obj = json.loads(raw)
        except json.JSONDecodeError:
            obj = None
        creds = obj.get("cursorCreds") if isinstance(obj, dict) else None
        if isinstance(creds, dict) and isinstance(creds.get("authClientId"), str) and creds["authClientId"]:
            return creds["authClientId"]
    return CURSOR_CLIENT_FALLBACK


def _parse_cursor(obj: dict) -> CursorBilling | None:
    plan = obj.get("planUsage") if isinstance(obj.get("planUsage"), dict) else {}
    percent = as_float(plan.get("totalPercentUsed"))
    if percent is None:
        limit = as_float(plan.get("limit"))
        if not limit or limit <= 0:
            return None
        used = as_float(plan.get("includedSpend")) or as_float(plan.get("totalSpend")) or 0
        percent = min(max(used / limit * 100, 0), 100)
    return CursorBilling(
        percent,
        parse_epoch_ms(obj.get("billingCycleStart")),
        parse_epoch_ms(obj.get("billingCycleEnd")),
    )


def _cursor_live(token: str) -> CursorBilling | None:
    status, body = _request(
        CURSOR_USAGE,
        method="POST",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Connect-Protocol-Version": "1",
            "x-cursor-client-type": "ide",
        },
        data=b"{}",
    )
    obj = _json_object(status, body)
    return _parse_cursor(obj) if obj else None


_CURSOR_LOGIN = "Cursor 앱에서 다시 로그인하세요."


def fetch_cursor_billing() -> tuple[CursorBilling | None, str | None]:
    token = _cursor_item("cursorAuth/accessToken")
    if not token:
        return None, f"Cursor 앱에 로그인돼 있지 않아요. {_CURSOR_LOGIN}"
    live = _cursor_live(token) or _cursor_refreshed()
    if live is None:
        return None, f"Cursor가 저장된 로그인을 받지 않아요. {_CURSOR_LOGIN}"
    return live, None


def _cursor_refreshed() -> CursorBilling | None:
    """In-memory refresh only; never written back to Cursor's database."""
    refresh = _cursor_item("cursorAuth/refreshToken")
    if not refresh:
        return None
    status, body = _request(
        CURSOR_TOKEN,
        method="POST",
        headers={"Content-Type": "application/json", "x-cursor-client-type": "ide"},
        data=json.dumps({
            "grant_type": "refresh_token",
            "client_id": _cursor_client_id(),
            "refresh_token": refresh,
        }).encode("utf-8"),
    )
    obj = _json_object(status, body)
    if not obj:
        return None
    access = obj.get("access_token") or obj.get("accessToken")
    if not isinstance(access, str) or not access:
        return None
    return _cursor_live(access)

