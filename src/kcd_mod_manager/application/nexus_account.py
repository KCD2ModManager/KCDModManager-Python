"""Nexus Mods account state: OAuth login, validation, logout."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable

from kcd_mod_manager.application.settings import AppSettings
from kcd_mod_manager.domain.models import NexusUser
from kcd_mod_manager.infrastructure.nexus import NexusAuthError, NexusClient
from kcd_mod_manager.infrastructure.nexus_oauth import NexusTokenStore, OAuthTokens, authorize

log = logging.getLogger(__name__)

Authorizer = Callable[[Callable[[str], None], threading.Event], OAuthTokens]


class NexusAccount:
    def __init__(
        self,
        settings: AppSettings,
        save_settings: Callable[[], None],
        tokens: NexusTokenStore,
        client: NexusClient,
        authorizer: Authorizer = authorize,
    ) -> None:
        self._settings = settings
        self._save_settings = save_settings
        self.tokens = tokens
        self.client = client
        self._authorize = authorizer

    @property
    def is_logged_in(self) -> bool:
        return self.tokens.has_tokens()

    @property
    def username(self) -> str:
        return self._settings.nexus_username

    @property
    def is_premium(self) -> bool:
        return self._settings.nexus_is_premium

    def _store_user(self, user: NexusUser) -> None:
        self._settings.nexus_username = user.name
        self._settings.nexus_user_email = user.email
        self._settings.nexus_user_id = user.user_id
        self._settings.nexus_is_premium = user.is_premium
        self._save_settings()

    def discard_legacy_api_key(self) -> None:
        """Older versions stored a personal API key; it is no longer used, so drop it and the account."""
        if self.tokens.discard_legacy_secret():
            self._settings.clear_nexus_account()
            self._save_settings()

    def login(self, open_browser: Callable[[str], None], cancelled: threading.Event) -> NexusUser:
        tokens = self._authorize(open_browser, cancelled)
        user = self.client.validate(tokens.access_token)
        self.tokens.save(tokens)
        self._store_user(user)
        log.info("Logged in to Nexus Mods as %s (premium=%s)", user.name, user.is_premium)
        return user

    def refresh(self) -> NexusUser | None:
        """Re-validate the login (updates premium status). Clears the account if access was revoked."""
        if not self.is_logged_in:
            if self._settings.nexus_username:
                self.logout()
            return None
        try:
            user = self.client.validate()
        except NexusAuthError:
            log.warning("Nexus login was rejected; logging out")
            self.logout()
            return None
        self._store_user(user)
        return user

    def logout(self) -> None:
        self.tokens.clear()
        self._settings.clear_nexus_account()
        self._save_settings()
