from __future__ import annotations

import base64
import hashlib
import logging
import socket
import threading
import time
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
import pytest

from kcd_mod_manager.infrastructure import nexus_oauth
from kcd_mod_manager.infrastructure.credentials import (
    CHUNK_SIZE,
    FileCredentialStore,
    KeyringCredentialStore,
    MemoryCredentialStore,
)
from kcd_mod_manager.infrastructure.logging_setup import RedactingFilter
from kcd_mod_manager.infrastructure.nexus import NexusAuthError, NexusClient, NexusError
from kcd_mod_manager.infrastructure.nexus_oauth import (
    NexusTokenStore,
    OAuthCancelled,
    OAuthPortBusy,
    OAuthTokens,
    authorize,
    build_authorize_url,
    make_pkce,
)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def token_endpoint(
    seen: list[dict[str, list[str]]], status: int = 200, payload: object = None
) -> httpx.MockTransport:
    body = (
        payload if payload is not None else {"access_token": "AT", "refresh_token": "RT", "expires_in": 21600}
    )

    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == nexus_oauth.TOKEN_URL and request.method == "POST"
        assert request.headers["content-type"] == "application/x-www-form-urlencoded"
        seen.append(parse_qs(request.content.decode(), keep_blank_values=True))
        return httpx.Response(status, json=body)

    return httpx.MockTransport(handler)


def test_pkce_pair_is_s256() -> None:
    verifier, challenge = make_pkce()
    assert 43 <= len(verifier) <= 128
    expected = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    assert challenge == expected and "=" not in challenge
    assert make_pkce()[0] != verifier


def test_authorize_url_parameters() -> None:
    url = urlsplit(build_authorize_url("STATE", "CHALLENGE", port=8734))
    assert f"{url.scheme}://{url.netloc}{url.path}" == nexus_oauth.AUTHORIZE_URL
    query = parse_qs(url.query, keep_blank_values=True)
    assert query == {
        "client_id": [nexus_oauth.CLIENT_ID],
        "response_type": ["code"],
        "scope": [""],
        "redirect_uri": ["http://127.0.0.1:8734/callback"],
        "state": ["STATE"],
        "code_challenge_method": ["S256"],
        "code_challenge": ["CHALLENGE"],
    }


def run_login(port: int, respond, transport: httpx.BaseTransport | None = None):  # type: ignore[no-untyped-def]
    """Run ``authorize`` with a fake browser that calls ``respond(authorize_query)``."""

    def browser(url: str) -> None:
        query = {k: v[0] for k, v in parse_qs(urlsplit(url).query, keep_blank_values=True).items()}
        threading.Thread(target=respond, args=(query,), daemon=True).start()

    return authorize(browser, threading.Event(), timeout_seconds=10, port=port, transport=transport)


def callback(port: int, params: dict[str, str]) -> httpx.Response:
    return httpx.get(f"http://127.0.0.1:{port}/callback?{urlencode(params)}", timeout=5)


def test_full_login_exchanges_code_with_verifier() -> None:
    port = free_port()
    seen: list[dict[str, list[str]]] = []
    pages: list[httpx.Response] = []
    challenges: list[str] = []

    answered = threading.Event()

    def respond(query: dict[str, str]) -> None:
        challenges.append(query["code_challenge"])
        pages.append(callback(port, {"code": "THECODE", "state": query["state"]}))
        answered.set()

    tokens = run_login(port, respond, token_endpoint(seen))
    assert (tokens.access_token, tokens.refresh_token) == ("AT", "RT")
    assert tokens.expires_at > time.time() + 21000
    form = seen[0]
    assert form["grant_type"] == ["authorization_code"] and form["code"] == ["THECODE"]
    assert form["client_id"] == [nexus_oauth.CLIENT_ID]
    assert form["redirect_uri"] == [f"http://127.0.0.1:{port}/callback"]
    verifier = form["code_verifier"][0]
    digest = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    assert challenges == [digest]
    assert "client_secret" not in form
    assert answered.wait(5) and pages[0].status_code == 200


def test_login_rejects_a_wrong_state() -> None:
    port = free_port()
    seen: list[dict[str, list[str]]] = []
    with pytest.raises(NexusAuthError, match="state"):
        run_login(port, lambda q: callback(port, {"code": "X", "state": "forged"}), token_endpoint(seen))
    assert seen == []  # the code is never exchanged


def test_login_reports_a_denied_authorization() -> None:
    port = free_port()
    with pytest.raises(NexusAuthError, match="access_denied"):
        run_login(port, lambda q: callback(port, {"error": "access_denied", "state": q["state"]}))


def test_login_ignores_other_paths_and_can_be_cancelled() -> None:
    port = free_port()
    cancelled = threading.Event()

    def browser(url: str) -> None:
        def poke() -> None:
            assert httpx.get(f"http://127.0.0.1:{port}/favicon.ico", timeout=5).status_code == 404
            cancelled.set()

        threading.Thread(target=poke, daemon=True).start()

    with pytest.raises(OAuthCancelled):
        authorize(browser, cancelled, timeout_seconds=10, port=port)


def test_login_reports_a_busy_port() -> None:
    with socket.socket() as blocker:
        blocker.bind(("127.0.0.1", 0))
        blocker.listen()
        port = int(blocker.getsockname()[1])
        with pytest.raises(OAuthPortBusy):
            authorize(lambda url: None, threading.Event(), timeout_seconds=1, port=port)


def test_callback_server_listens_on_loopback_only() -> None:
    assert nexus_oauth.CALLBACK_HOST == "127.0.0.1"
    assert nexus_oauth.redirect_uri() == "http://127.0.0.1:8734/callback"


def test_tokens_round_trip_and_reject_legacy_keys() -> None:
    tokens = OAuthTokens("a", "r", 123.0)
    assert OAuthTokens.from_json(tokens.to_json()) == tokens
    for raw in (None, "", "PERSONALAPIKEY", "[]", '{"access_token": "a"}'):
        assert OAuthTokens.from_json(raw) is None
    assert OAuthTokens("a", "r", 100.0).expires_soon(now=50.0)
    assert not OAuthTokens("a", "r", 1000.0).expires_soon(now=50.0)


def test_token_store_refreshes_expiring_tokens() -> None:
    seen: list[dict[str, list[str]]] = []
    creds = MemoryCredentialStore(OAuthTokens("OLD", "R1", time.time() + 5).to_json())
    body = {"access_token": "NEW", "refresh_token": "R2", "expires_in": 3600}
    store = NexusTokenStore(creds, token_endpoint(seen, payload=body))
    assert store.access_token() == "NEW"
    assert seen[0]["grant_type"] == ["refresh_token"] and seen[0]["refresh_token"] == ["R1"]
    stored = store.load()
    assert stored is not None and stored.refresh_token == "R2"
    assert store.access_token() == "NEW" and len(seen) == 1  # still valid: no second refresh


def test_token_store_keeps_refresh_token_when_not_rotated() -> None:
    seen: list[dict[str, list[str]]] = []
    creds = MemoryCredentialStore(OAuthTokens("OLD", "R1", 0).to_json())
    store = NexusTokenStore(creds, token_endpoint(seen, payload={"access_token": "NEW", "expires_in": 60}))
    assert store.access_token() == "NEW"
    stored = store.load()
    assert stored is not None and stored.refresh_token == "R1"


def test_revoked_refresh_logs_out() -> None:
    seen: list[dict[str, list[str]]] = []
    creds = MemoryCredentialStore(OAuthTokens("OLD", "R1", 0).to_json())
    store = NexusTokenStore(creds, token_endpoint(seen, status=400, payload={"error": "invalid_grant"}))
    assert store.access_token() is None
    assert creds.get() is None


def test_server_error_on_refresh_keeps_the_login() -> None:
    seen: list[dict[str, list[str]]] = []
    creds = MemoryCredentialStore(OAuthTokens("OLD", "R1", 0).to_json())
    store = NexusTokenStore(creds, token_endpoint(seen, status=503, payload={}))
    with pytest.raises(NexusError):
        store.access_token()
    assert store.has_tokens()


def test_client_renews_once_after_401() -> None:
    sent: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request.headers["Authorization"])
        return httpx.Response(401 if len(sent) == 1 else 200, json={"files": []})

    client = NexusClient(
        lambda: "STALE", transport=httpx.MockTransport(handler), renew_access_token=lambda: "FRESH"
    )
    assert client.mod_files("d", 1) == []
    assert sent == ["Bearer STALE", "Bearer FRESH"]


def test_client_gives_up_when_renewal_fails() -> None:
    client = NexusClient(
        lambda: "STALE",
        transport=httpx.MockTransport(lambda r: httpx.Response(401)),
        renew_access_token=lambda: None,
    )
    with pytest.raises(NexusAuthError):
        client.mod_files("d", 1)


class FakeKeyring:
    """Mimics the Windows Credential Manager size limit."""

    def __init__(self) -> None:
        self.entries: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, user: str) -> str | None:
        return self.entries.get((service, user))

    def set_password(self, service: str, user: str, password: str) -> None:
        assert len(password.encode("utf-16-le")) <= 2560, "too long for Windows"
        self.entries[(service, user)] = password

    def delete_password(self, service: str, user: str) -> None:
        from keyring.errors import PasswordDeleteError

        if (service, user) not in self.entries:
            raise PasswordDeleteError(user)
        del self.entries[(service, user)]


def test_keyring_store_splits_long_tokens(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:  # type: ignore[no-untyped-def]
    import keyring

    fake = FakeKeyring()
    for name in ("get_password", "set_password", "delete_password"):
        monkeypatch.setattr(keyring, name, getattr(fake, name))
    monkeypatch.setattr(KeyringCredentialStore, "_probe", staticmethod(lambda: True))
    fallback = FileCredentialStore(tmp_path / "tokens.json")
    store = KeyringCredentialStore(fallback)

    long_secret = OAuthTokens("A" * 2500, "R" * 300, 1.0).to_json()
    store.set(long_secret)
    assert store.get() == long_secret and len(fake.entries) == 1 + -(-len(long_secret) // CHUNK_SIZE)
    assert fallback.get() is None
    store.set("short")
    assert store.get() == "short" and len(fake.entries) == 2  # old chunks are removed
    store.delete()
    assert fake.entries == {} and store.get() is None


def test_redacting_filter_masks_oauth_tokens() -> None:
    for message in (
        "Authorization: Bearer eyJhbGciOiJSUzI1NiJ9.payload.signature",
        "refresh_token=abcdefghijklmnopqrstuvwxyz",
        '{"access_token": "abcdefghijklmnopqrstuvwxyz"}',
        "code_verifier=abcdefghijklmnopqrstuvwxyz",
    ):
        record = logging.LogRecord("x", logging.INFO, __file__, 1, message, None, None)
        RedactingFilter().filter(record)
        assert "abcdefghijklmnop" not in record.getMessage() and "eyJhbGci" not in record.getMessage()
