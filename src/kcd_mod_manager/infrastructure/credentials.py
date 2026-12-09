"""Storage of the Nexus Mods OAuth tokens.

The tokens are kept in the OS credential store (Windows Credential Manager, Secret Service/KWallet
on Linux) via ``keyring``. Windows limits one credential to 2560 bytes, so long values are split
over several entries. If no usable backend exists, it falls back to a file in the data directory
that is readable only by the current user; the UI reports this as "insecure storage".
Secrets are never logged.
"""

from __future__ import annotations

import contextlib
import logging
import os
import sys
from pathlib import Path
from typing import Protocol

log = logging.getLogger(__name__)

SERVICE_NAME = "KCDModManager"
ACCOUNT_NAME = "nexus_oauth_tokens"
LEGACY_ACCOUNT_NAME = "nexus_api_key"
"""Where versions before the OAuth login kept a personal API key; removed on startup."""
CHUNK_SIZE = 1000
"""Characters per keyring entry (Windows stores UTF-16, at most 2560 bytes)."""
_CHUNK_HEADER = "chunks:"


class CredentialStore(Protocol):
    @property
    def is_secure(self) -> bool: ...

    def get(self) -> str | None: ...

    def set(self, secret: str) -> None: ...

    def delete(self) -> None: ...


class MemoryCredentialStore:
    """In-memory store for tests."""

    def __init__(self, secret: str | None = None) -> None:
        self._secret = secret

    @property
    def is_secure(self) -> bool:
        return True

    def get(self) -> str | None:
        return self._secret

    def set(self, secret: str) -> None:
        self._secret = secret

    def delete(self) -> None:
        self._secret = None


class FileCredentialStore:
    def __init__(self, path: Path) -> None:
        self.path = path

    @property
    def is_secure(self) -> bool:
        return False

    def get(self) -> str | None:
        try:
            value = self.path.read_text(encoding="utf-8").strip()
        except OSError:
            return None
        return value or None

    def set(self, secret: str) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
        fd = os.open(self.path, flags, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(secret)
        if sys.platform != "win32":
            self.path.chmod(0o600)

    def delete(self) -> None:
        with contextlib.suppress(FileNotFoundError):
            self.path.unlink()


class KeyringCredentialStore:
    def __init__(self, fallback: FileCredentialStore, account: str = ACCOUNT_NAME) -> None:
        self._fallback = fallback
        self._account = account
        self._keyring_ok = self._probe()

    @staticmethod
    def _probe() -> bool:
        try:
            import keyring
            from keyring.backends import fail

            backend = keyring.get_keyring()
            if isinstance(backend, fail.Keyring):
                return False
            name = type(backend).__name__.lower()
            return "null" not in name and "plaintext" not in name
        except Exception:  # keyring backends can fail in surprising ways
            log.warning("No usable system keyring; falling back to file storage")
            return False

    @property
    def is_secure(self) -> bool:
        return self._keyring_ok

    def _part(self, index: int) -> str:
        return f"{self._account}.{index}"

    def _read(self) -> str | None:
        import keyring

        head = keyring.get_password(SERVICE_NAME, self._account)
        if not head or not head.startswith(_CHUNK_HEADER):
            return head
        try:
            count = int(head[len(_CHUNK_HEADER) :])
        except ValueError:
            return None
        parts = [keyring.get_password(SERVICE_NAME, self._part(i)) for i in range(count)]
        if any(part is None for part in parts):
            return None
        return "".join(part for part in parts if part is not None)

    def get(self) -> str | None:
        if self._keyring_ok:
            try:
                value = self._read()
                if value:
                    return value
            except Exception as exc:
                log.warning("Reading from the keyring failed: %s", type(exc).__name__)
        return self._fallback.get()

    def set(self, secret: str) -> None:
        if self._keyring_ok:
            try:
                import keyring

                self._delete_keyring()
                parts = [secret[i : i + CHUNK_SIZE] for i in range(0, len(secret), CHUNK_SIZE)] or [""]
                for index, part in enumerate(parts):
                    keyring.set_password(SERVICE_NAME, self._part(index), part)
                keyring.set_password(SERVICE_NAME, self._account, f"{_CHUNK_HEADER}{len(parts)}")
                self._fallback.delete()
                return
            except Exception as exc:
                log.warning("Writing to the keyring failed (%s); using file storage", type(exc).__name__)
                self._keyring_ok = False
        self._fallback.set(secret)

    def _delete_keyring(self) -> None:
        import keyring
        from keyring.errors import PasswordDeleteError

        head = keyring.get_password(SERVICE_NAME, self._account)
        count = 0
        if head and head.startswith(_CHUNK_HEADER):
            with contextlib.suppress(ValueError):
                count = int(head[len(_CHUNK_HEADER) :])
        for name in [self._account, *(self._part(i) for i in range(count))]:
            with contextlib.suppress(PasswordDeleteError):
                keyring.delete_password(SERVICE_NAME, name)

    def delete(self) -> None:
        if self._keyring_ok:
            try:
                self._delete_keyring()
            except Exception as exc:
                log.warning("Deleting from the keyring failed: %s", type(exc).__name__)
        self._fallback.delete()


def remove_legacy_api_key(legacy_file: Path) -> None:
    """Delete a personal API key stored by versions before the OAuth login (keyring entry and file)."""
    FileCredentialStore(legacy_file).delete()
    try:
        import keyring
        from keyring.errors import PasswordDeleteError

        if keyring.get_password(SERVICE_NAME, LEGACY_ACCOUNT_NAME) is not None:
            with contextlib.suppress(PasswordDeleteError):
                keyring.delete_password(SERVICE_NAME, LEGACY_ACCOUNT_NAME)
            log.info("Removed the legacy Nexus API key from the keyring")
    except Exception as exc:  # keyring backends can fail in surprising ways
        log.debug("Could not check the keyring for a legacy API key: %s", type(exc).__name__)
