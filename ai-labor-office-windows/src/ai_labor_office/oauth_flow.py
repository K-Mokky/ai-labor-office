"""Claude 계정 연결.

PKCE로 authorize URL을 만들고, 127.0.0.1:54545에서 code를 받는다.
포트가 이미 쓰이면 브라우저 코드를 붙여넣는 경로로 돌아간다.
로컬 서버는 code 쿼리만 읽고, 로그에 토큰을 남기지 않는다.
client id와 redirect는 Mac AccountAuth와 같다.
"""

from __future__ import annotations

import base64
import hashlib
import secrets
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlencode, urlparse

from .probes import ANTHROPIC_CLIENT_ID, ANTHROPIC_REDIRECT, LOCAL_REDIRECT, AccountTokenStore, exchange_code

PORT = 54545


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def new_verifier() -> str:
    return _b64url(secrets.token_bytes(64))


def authorize_url(verifier: str, redirect_uri: str) -> str:
    challenge = _b64url(hashlib.sha256(verifier.encode("utf-8")).digest())
    query = urlencode({
        "code": "true",
        "client_id": ANTHROPIC_CLIENT_ID,
        "response_type": "code",
        "redirect_uri": redirect_uri,
        "scope": "org:create_api_key user:profile user:inference",
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "state": verifier,
    })
    return "https://claude.ai/oauth/authorize?" + query


class LoginSession:
    def __init__(self) -> None:
        self.verifier = new_verifier()
        self.redirect_uri = ANTHROPIC_REDIRECT
        self.server: ThreadingHTTPServer | None = None
        self.error: str | None = None
        self.done = threading.Event()

    def start(self) -> bool:
        """Bind the callback port. False means the paste fallback should be used."""
        session = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                parsed = urlparse(self.path)
                if parsed.path != "/callback":
                    body = _html("찾을 수 없습니다.")
                    self._send(404, body)
                    return
                items = parse_qs(parsed.query)
                code = (items.get("code") or [""])[0]
                state = (items.get("state") or [None])[0]
                if not code:
                    reason = (items.get("error") or ["코드 없음"])[0]
                    self._send(200, _html(f"로그인이 완료되지 않았습니다 ({reason}). 앱에서 다시 시도해주세요."))
                    return
                self._send(200, _html("연결 완료! 이 탭을 닫고 AI 노동청으로 돌아가세요."))
                threading.Thread(
                    target=session._finish, args=(code, state), daemon=True
                ).start()

            def _send(self, status: int, body: str) -> None:
                data = body.encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, fmt: str, *args) -> None:
                return

        try:
            self.server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
        except OSError:
            self.redirect_uri = ANTHROPIC_REDIRECT
            return False
        self.redirect_uri = LOCAL_REDIRECT
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return True

    def open_browser(self) -> None:
        webbrowser.open(authorize_url(self.verifier, self.redirect_uri))

    def _finish(self, code: str, state: str | None) -> None:
        pair = exchange_code(code, self.verifier, self.redirect_uri, state)
        if pair is None:
            self.error = "코드 교환에 실패했습니다. 로그인부터 다시 시도해주세요"
        else:
            AccountTokenStore.save(pair)
            self.error = None
        self.stop()
        self.done.set()

    def complete_pasted(self, raw: str) -> str | None:
        text = raw.strip()
        if not text:
            return "코드가 비어 있습니다"
        parts = text.split("#", 1)
        code = parts[0]
        state = parts[1] if len(parts) > 1 else None
        pair = exchange_code(code, self.verifier, self.redirect_uri, state)
        if pair is None:
            return "코드 교환에 실패했습니다. 로그인부터 다시 시도해주세요"
        AccountTokenStore.save(pair)
        self.stop()
        return None

    def stop(self) -> None:
        server = self.server
        self.server = None
        if server is not None:
            threading.Thread(target=server.shutdown, daemon=True).start()


def _html(message: str) -> str:
    return (
        "<!doctype html><html><head><meta charset='utf-8'><title>AI 노동청</title></head>"
        "<body style='font-family:Segoe UI,sans-serif;display:flex;align-items:center;"
        "justify-content:center;height:90vh;margin:0'><h2>"
        + message
        + "</h2></body></html>"
    )
