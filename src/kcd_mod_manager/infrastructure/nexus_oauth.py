"""Nexus Mods login: OAuth 2.0 Authorization Code flow with PKCE (public client, no secret).

Flow (https://modding.wiki/en/api/oauth2-guide):

1. Create a random ``code_verifier`` and its S256 ``code_challenge`` plus a random ``state``.
2. Listen on ``http://127.0.0.1:<port>/callback`` (loopback only) and open the authorize URL.
3. The callback must carry the same ``state``; anything else is rejected.
4. Exchange the ``code`` (with the verifier) at the token endpoint for access + refresh tokens.
5. API requests send ``Authorization: Bearer <access token>``; the token is renewed with the
   refresh token shortly before it expires. A 4xx answer to a refresh means access was revoked.

Tokens live only in the credential store (system keyring) and are never logged.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any, cast
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx

from kcd_mod_manager import __version__
from kcd_mod_manager.infrastructure.credentials import CredentialStore
from kcd_mod_manager.infrastructure.nexus import NexusAuthError, NexusError

log = logging.getLogger(__name__)

AUTHORIZE_URL = "https://users.nexusmods.com/oauth/authorize"
TOKEN_URL = "https://users.nexusmods.com/oauth/token"
CLIENT_ID = os.environ.get("KCDMM_NEXUS_CLIENT_ID") or "kcd2mm"
CALLBACK_HOST = "127.0.0.1"
CALLBACK_PORT = 8734
CALLBACK_PATH = "/callback"
SCOPE = ""
REFRESH_MARGIN_SECONDS = 60.0
DEFAULT_TIMEOUT = httpx.Timeout(20.0, connect=10.0)


class OAuthCancelled(NexusError):
    pass


class OAuthPortBusy(NexusError):
    """The loopback callback port is already in use."""


def redirect_uri(port: int = CALLBACK_PORT) -> str:
    return f"http://{CALLBACK_HOST}:{port}{CALLBACK_PATH}"


@dataclass(frozen=True, slots=True)
class OAuthTokens:
    access_token: str
    refresh_token: str
    expires_at: float
    """Unix time at which the access token expires."""

    def expires_soon(self, now: float | None = None, margin: float = REFRESH_MARGIN_SECONDS) -> bool:
        return (time.time() if now is None else now) >= self.expires_at - margin

    def to_json(self) -> str:
        return json.dumps(
            {
                "access_token": self.access_token,
                "refresh_token": self.refresh_token,
                "expires_at": self.expires_at,
            }
        )

    @classmethod
    def from_json(cls, raw: str | None) -> OAuthTokens | None:
        """Parse stored tokens; ``None`` for anything else (e.g. a legacy personal API key)."""
        if not raw:
            return None
        try:
            data = json.loads(raw)
        except ValueError:
            return None
        if not isinstance(data, dict):
            return None
        access, refresh, expires = data.get("access_token"), data.get("refresh_token"), data.get("expires_at")
        if not (isinstance(access, str) and access and isinstance(refresh, str) and refresh):
            return None
        if not isinstance(expires, int | float):
            return None
        return cls(access, refresh, float(expires))


def make_pkce() -> tuple[str, str]:
    """Return ``(code_verifier, code_challenge)`` per RFC 7636 (S256)."""
    verifier = secrets.token_urlsafe(64)  # 86 chars, within the 43..128 limit
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def build_authorize_url(state: str, code_challenge: str, port: int = CALLBACK_PORT) -> str:
    params = {
        "client_id": CLIENT_ID,
        "response_type": "code",
        "scope": SCOPE,
        "redirect_uri": redirect_uri(port),
        "state": state,
        "code_challenge_method": "S256",
        "code_challenge": code_challenge,
    }
    return f"{AUTHORIZE_URL}?{urlencode(params)}"


def _http_client(transport: httpx.BaseTransport | None) -> httpx.Client:
    return httpx.Client(
        timeout=DEFAULT_TIMEOUT,
        transport=transport,
        headers={"User-Agent": f"KCDModManager/{__version__}", "Accept": "application/json"},
    )


def _parse_token_response(payload: Any, previous_refresh: str | None = None) -> OAuthTokens:
    if not isinstance(payload, dict):
        raise NexusError("Unexpected response from the Nexus token endpoint")
    access = payload.get("access_token")
    refresh = payload.get("refresh_token") or previous_refresh
    if not isinstance(access, str) or not access or not isinstance(refresh, str) or not refresh:
        raise NexusError("Nexus token response is missing tokens")
    try:
        expires_in = float(payload.get("expires_in") or 0)
    except (TypeError, ValueError):
        expires_in = 0.0
    if expires_in <= 0:
        expires_in = 3600.0
    return OAuthTokens(access, refresh, time.time() + expires_in)


def _token_request(form: dict[str, str], transport: httpx.BaseTransport | None) -> httpx.Response:
    try:
        with _http_client(transport) as http:
            return http.post(TOKEN_URL, data=form)
    except httpx.HTTPError as exc:
        raise NexusError(f"Network error: {type(exc).__name__}") from exc


def exchange_code(
    code: str, code_verifier: str, port: int = CALLBACK_PORT, transport: httpx.BaseTransport | None = None
) -> OAuthTokens:
    response = _token_request(
        {
            "grant_type": "authorization_code",
            "client_id": CLIENT_ID,
            "redirect_uri": redirect_uri(port),
            "scope": SCOPE,
            "code": code,
            "code_verifier": code_verifier,
        },
        transport,
    )
    if response.status_code >= 400:
        raise NexusAuthError(f"Nexus rejected the login (HTTP {response.status_code})")
    return _parse_token_response(_json(response))


def refresh_tokens(tokens: OAuthTokens, transport: httpx.BaseTransport | None = None) -> OAuthTokens:
    response = _token_request(
        {"grant_type": "refresh_token", "client_id": CLIENT_ID, "refresh_token": tokens.refresh_token},
        transport,
    )
    if 400 <= response.status_code < 500:
        raise NexusAuthError(f"Nexus refused to renew the login (HTTP {response.status_code})")
    if response.status_code >= 500:
        raise NexusError(f"Nexus token endpoint returned HTTP {response.status_code}")
    return _parse_token_response(_json(response), previous_refresh=tokens.refresh_token)


def _json(response: httpx.Response) -> Any:
    try:
        return response.json()
    except ValueError:
        return None


_PAGE = (
    "<!DOCTYPE html><html><head><meta charset='utf-8'><title>KCD Mod Manager</title></head>"
    "<body style='font-family:sans-serif;background:#1e1e1e;color:#eee;text-align:center;padding-top:15%'>"
    "<h2>{title}</h2><p>{text}</p></body></html>"
)


@dataclass(slots=True)
class _CallbackResult:
    code: str | None = None
    error: str | None = None


class _CallbackServer(HTTPServer):
    expected_state: str
    result: _CallbackResult


class _CallbackHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        server = cast(_CallbackServer, self.server)
        url = urlsplit(self.path)
        if url.path != CALLBACK_PATH:
            self._respond(404, "Not found", "")
            return
        query = parse_qs(url.query)
        state = (query.get("state") or [""])[0]
        result = server.result
        if not secrets.compare_digest(state.encode(), server.expected_state.encode()):
            result.error = "Login response did not match this request (state mismatch)"
            self._respond(400, "Login failed", "The response did not belong to this login attempt.")
            return
        if "error" in query:
            result.error = (query.get("error_description") or query.get("error") or ["denied"])[0]
            self._respond(400, "Login cancelled", "You can close this window.")
            return
        code = (query.get("code") or [""])[0]
        if not code:
            result.error = "Login response did not contain an authorization code"
            self._respond(400, "Login failed", "No authorization code was received.")
            return
        result.code = code
        self._respond(200, "Logged in", "You can close this window and return to KCD Mod Manager.")

    def _respond(self, status: int, title: str, text: str) -> None:
        body = _PAGE.format(title=title, text=text).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: Any) -> None:
        pass  # the query string contains the authorization code


def authorize(
    open_browser: Callable[[str], None],
    cancelled: threading.Event,
    timeout_seconds: float = 300.0,
    port: int = CALLBACK_PORT,
    transport: httpx.BaseTransport | None = None,
) -> OAuthTokens:
    """Run the browser login and return fresh tokens."""
    verifier, challenge = make_pkce()
    state = secrets.token_urlsafe(32)
    try:
        server = _CallbackServer((CALLBACK_HOST, port), _CallbackHandler)
    except OSError as exc:
        raise OAuthPortBusy(f"Port {port} on {CALLBACK_HOST} is already in use") from exc
    server.expected_state = state
    server.result = _CallbackResult()
    server.timeout = 0.5
    deadline = time.monotonic() + timeout_seconds
    try:
        open_browser(build_authorize_url(state, challenge, port))
        while server.result.code is None and server.result.error is None:
            if cancelled.is_set():
                raise OAuthCancelled("Login cancelled")
            if time.monotonic() > deadline:
                raise NexusError("Nexus login timed out")
            server.handle_request()
    finally:
        server.server_close()
    if server.result.error is not None:
        raise NexusAuthError(server.result.error)
    code = server.result.code
    if code is None:
        raise NexusError("Nexus login did not return an authorization code")
    return exchange_code(code, verifier, port, transport)


class NexusTokenStore:
    """Persists OAuth tokens in a credential store and hands out a valid access token."""

    def __init__(self, credentials: CredentialStore, transport: httpx.BaseTransport | None = None) -> None:
        self._credentials = credentials
        self._transport = transport
        self._lock = threading.Lock()

    @property
    def is_secure(self) -> bool:
        return self._credentials.is_secure

    def load(self) -> OAuthTokens | None:
        return OAuthTokens.from_json(self._credentials.get())

    def has_tokens(self) -> bool:
        return self.load() is not None

    def save(self, tokens: OAuthTokens) -> None:
        self._credentials.set(tokens.to_json())

    def clear(self) -> None:
        self._credentials.delete()

    def discard_legacy_secret(self) -> bool:
        """Delete a stored value that is not OAuth tokens (a legacy personal API key). True if removed."""
        raw = self._credentials.get()
        if raw and OAuthTokens.from_json(raw) is None:
            self._credentials.delete()
            log.info("Removed a stored legacy Nexus API key; please log in again")
            return True
        return False

    def access_token(self) -> str | None:
        """A valid access token, renewed first if it is about to expire; ``None`` if logged out."""
        with self._lock:
            tokens = self.load()
            if tokens is None:
                return None
            if tokens.expires_soon():
                tokens = self._renew(tokens)
            return tokens.access_token if tokens else None

    def renew(self) -> str | None:
        """Force a refresh (after a 401). ``None`` if there is no login or it was revoked."""
        with self._lock:
            tokens = self.load()
            if tokens is None:
                return None
            renewed = self._renew(tokens)
            return renewed.access_token if renewed else None

    def _renew(self, tokens: OAuthTokens) -> OAuthTokens | None:
        try:
            renewed = refresh_tokens(tokens, self._transport)
        except NexusAuthError:
            log.warning("Nexus login was revoked or expired; logging out")
            self.clear()
            return None
        self.save(renewed)
        log.debug("Renewed the Nexus access token")
        return renewed
