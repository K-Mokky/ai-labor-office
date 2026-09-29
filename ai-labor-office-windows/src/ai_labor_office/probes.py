"""프로바이더 한도 조회.

Mac 프로브와 같은 엔드포인트를 친다.
CLI 리프레시 토큰은 쓰지 않는다. 예외는 이 앱이 직접 받은 Anthropic 쌍과,
Grok OIDC 갱신(auth.json에 다시 기록)뿐이다.
Cursor 갱신은 메모리에만 둔다. state.vscdb에 쓰지 않는다.
"""

from __future__ import annotations

import json
import os
import threading
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import paths
from .jsonutil import as_float, as_int, parse_epoch_ms, parse_iso
from .models import LimitWindow
from .sqliteutil import SQLiteError, with_sqlite_copy

ANTHROPIC_USAGE = "https://api.anthropic.com/api/oauth/usage"
ANTHROPIC_BETA = "oauth-2025-04-20"
ANTHROPIC_CLIENT_ID = "9d1c250a-e61b-44d9-88ed-5944d1962f5e"
ANTHROPIC_REDIRECT = "https://console.anthropic.com/oauth/code/callback"
ANTHROPIC_TOKEN = "https://console.anthropic.com/v1/oauth/token"
LOCAL_REDIRECT = "http://127.0.0.1:54545/callback"

GROK_CREDITS = "https://cli-chat-proxy.grok.com/v1/billing?format=credits"
CURSOR_USAGE = "https://api2.cursor.sh/aiserver.v1.DashboardService/GetCurrentPeriodUsage"
CURSOR_TOKEN = "https://api2.cursor.sh/oauth/token"
CURSOR_CLIENT_FALLBACK = "KbZUR41cY7W6zRSdpSUJ7I7mLYBKOCmB"

_TIMEOUT = 8
_lock = threading.Lock()
_last_refresh_failure: datetime | None = None


def _request(url: str, *, method: str = "GET", headers: dict | None = None,
             data: bytes | None = None, timeout: float = _TIMEOUT) -> tuple[int, bytes]:
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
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


# --- own Anthropic token ---------------------------------------------------


@dataclass
class OAuthPair:
    access: str
    refresh: str
    expires: float  # ms since epoch

    def fresh(self) -> bool:
        return datetime.fromtimestamp(self.expires / 1000, tz=timezone.utc) > datetime.now(timezone.utc) + timedelta(seconds=60)


class AccountTokenStore:
    @staticmethod
    def path() -> Path:
        return paths.support_dir() / "oauth.json"

    @staticmethod
    def load() -> OAuthPair | None:
        try:
            raw = json.loads(AccountTokenStore.path().read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        if not isinstance(raw, dict):
            return None
        access, refresh = raw.get("access"), raw.get("refresh")
        if not isinstance(access, str) or not isinstance(refresh, str):
            return None
        return OAuthPair(access, refresh, float(raw.get("expires") or 0))

    @staticmethod
    def save(pair: OAuthPair) -> None:
        path = AccountTokenStore.path()
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(
            {"access": pair.access, "refresh": pair.refresh, "expires": pair.expires},
            ensure_ascii=False,
        )
        path.write_text(payload, encoding="utf-8")
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass

    @staticmethod
    def delete() -> None:
        try:
            AccountTokenStore.path().unlink()
        except OSError:
            pass

    @staticmethod
    def parse_pair(data: bytes) -> OAuthPair | None:
        try:
            obj = json.loads(data)
        except json.JSONDecodeError:
            return None
        if not isinstance(obj, dict):
            return None
        access, refresh = obj.get("access_token"), obj.get("refresh_token")
        if not isinstance(access, str) or not isinstance(refresh, str):
            return None
        expires_in = as_float(obj.get("expires_in")) or 3600
        expires = (datetime.now().timestamp() + expires_in) * 1000
        return OAuthPair(access, refresh, expires)

    @staticmethod
    def valid_access_token() -> str | None:
        global _last_refresh_failure
        pair = AccountTokenStore.load()
        if pair is None:
            return None
        if pair.fresh():
            return pair.access
        with _lock:
            again = AccountTokenStore.load()
            if again and again.fresh():
                return again.access
            if _last_refresh_failure and (datetime.now() - _last_refresh_failure).total_seconds() < 15 * 60:
                return None
            status, body = _request(
                ANTHROPIC_TOKEN,
                method="POST",
                headers={"Content-Type": "application/json"},
                data=json.dumps({
                    "grant_type": "refresh_token",
                    "refresh_token": pair.refresh,
                    "client_id": ANTHROPIC_CLIENT_ID,
                }).encode("utf-8"),
                timeout=15,
            )
            refreshed = AccountTokenStore.parse_pair(body) if status == 200 else None
            if refreshed is None:
                _last_refresh_failure = datetime.now()
                return None
            _last_refresh_failure = None
            AccountTokenStore.save(refreshed)
            return refreshed.access


def exchange_code(code: str, verifier: str, redirect_uri: str, state: str | None) -> OAuthPair | None:
    status, body = _request(
        ANTHROPIC_TOKEN,
        method="POST",
        headers={"Content-Type": "application/json"},
        data=json.dumps({
            "grant_type": "authorization_code",
            "code": code,
            "state": state or verifier,
            "client_id": ANTHROPIC_CLIENT_ID,
            "redirect_uri": redirect_uri,
            "code_verifier": verifier,
        }).encode("utf-8"),
        timeout=15,
    )
    if status != 200:
        return None
    return AccountTokenStore.parse_pair(body)


# --- Claude quota ----------------------------------------------------------


def _claude_file_token() -> str | None:
    path = paths.claude_credentials()
    if not path.is_file():
        return None
    try:
        obj = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    oauth = obj.get("claudeAiOauth") if isinstance(obj, dict) else None
    if not isinstance(oauth, dict):
        return None
    token = oauth.get("accessToken")
    expires = as_float(oauth.get("expiresAt"))
    if not isinstance(token, str) or expires is None:
        return None
    if datetime.fromtimestamp(expires / 1000, tz=timezone.utc) <= datetime.now(timezone.utc) + timedelta(seconds=60):
        return None
    return token


def _agent_db_token_and_cache() -> tuple[str | None, list[LimitWindow]]:
    src = paths.gjc_agent_db()
    if not src.is_file():
        return None, []
    try:
        return with_sqlite_copy(src, "agent", _read_agent_db)
    except SQLiteError:
        return None, []


def _read_agent_db(conn) -> tuple[str | None, list[LimitWindow]]:
    token = None
    try:
        rows = conn.execute(
            "SELECT data FROM auth_credentials WHERE provider = 'anthropic' AND credential_type = 'oauth'"
        )
        for (raw,) in rows:
            if not raw:
                continue
            try:
                obj = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if not isinstance(obj, dict):
                continue
            access = obj.get("access")
            expires = as_float(obj.get("expires"))
            if not isinstance(access, str) or expires is None:
                continue
            if datetime.fromtimestamp(expires / 1000, tz=timezone.utc) > datetime.now(timezone.utc) + timedelta(seconds=60):
                token = access
                break
    except Exception:
        token = None

    newest: tuple[float, list[LimitWindow]] | None = None
    try:
        rows = conn.execute("SELECT value FROM cache WHERE key LIKE 'usage_cache:report:%'")
        for (raw,) in rows:
            if not raw:
                continue
            try:
                obj = json.loads(raw)
            except json.JSONDecodeError:
                continue
            value = obj.get("value") if isinstance(obj, dict) else None
            if not isinstance(value, dict):
                continue
            entries = value.get("limits")
            if not isinstance(entries, list):
                continue
            fetched = as_float(value.get("fetchedAt")) or 0
            as_of = datetime.fromtimestamp(fetched / 1000, tz=timezone.utc).astimezone() if fetched > 0 else None
            windows: list[LimitWindow] = []
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                raw_id = entry.get("id")
                amount = entry.get("amount")
                if not isinstance(raw_id, str) or not isinstance(amount, dict):
                    continue
                used = as_float(amount.get("usedFraction"))
                if used is None:
                    continue
                wid = raw_id.split(":")[-1]
                if wid not in ("5h", "7d"):
                    continue
                window = entry.get("window") if isinstance(entry.get("window"), dict) else {}
                resets = as_float(window.get("resetsAt"))
                windows.append(LimitWindow(
                    id=wid,
                    label=str(entry.get("label") or ("Claude 5 Hour" if wid == "5h" else "Claude 7 Day")),
                    used_fraction=used,
                    resets_at=datetime.fromtimestamp(resets / 1000, tz=timezone.utc).astimezone() if resets else None,
                    as_of=as_of,
                ))
            if windows and fetched >= (newest[0] if newest else -1):
                newest = (fetched, windows)
    except Exception:
        pass
    return token, (newest[1] if newest else [])


def _fetch_claude_live(token: str) -> list[LimitWindow] | None:
    status, body = _request(
        ANTHROPIC_USAGE,
        headers={"Authorization": f"Bearer {token}", "anthropic-beta": ANTHROPIC_BETA},
    )
    obj = _json_object(status, body)
    if obj is None:
        return None
    windows: list[LimitWindow] = []
    for wid, key, label in (("5h", "five_hour", "Claude 5 Hour"), ("7d", "seven_day", "Claude 7 Day")):
        raw = obj.get(key)
        if not isinstance(raw, dict):
            continue
        percent = as_float(raw.get("utilization"))
        if percent is None:
            continue
        windows.append(LimitWindow(
            id=wid,
            label=label,
            used_fraction=percent / 100,
            resets_at=parse_iso(raw.get("resets_at") if isinstance(raw.get("resets_at"), str) else None),
        ))
    return windows or None


def fetch_claude_limits() -> list[LimitWindow]:
    token, cached = _agent_db_token_and_cache()
    candidates = []
    own = AccountTokenStore.valid_access_token()
    if own:
        candidates.append(own)
    if token:
        candidates.append(token)
    file_token = _claude_file_token()
    if file_token:
        candidates.append(file_token)
    for candidate in candidates:
        live = _fetch_claude_live(candidate)
        if live:
            return live
    return cached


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
        return LimitWindow("7d", "Grok Weekly", self.fraction, self.period_end, self.fetched_at)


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


def fetch_grok_billing() -> GrokBilling | None:
    token = _grok_token()
    if not token:
        return None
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
        return LimitWindow("7d", "Cursor Monthly", self.fraction, self.period_end, self.fetched_at)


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


def fetch_cursor_billing() -> CursorBilling | None:
    token = _cursor_item("cursorAuth/accessToken")
    if not token:
        return None
    live = _cursor_live(token)
    if live:
        return live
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


_ = as_int
