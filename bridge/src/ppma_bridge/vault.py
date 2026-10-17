"""Encrypted Bridge-only credentials, with the master key in a secure OS keyring."""

import hashlib
import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any

import keyring
from cryptography.fernet import Fernet, InvalidToken
from filelock import FileLock


class VaultError(Exception):
    """A safe diagnostic; never includes a token, a response body or decrypted content."""


def _os_key(directory: Path) -> bytes:
    # Refuse plaintext/file fallbacks, including a Chainer that would select one.
    selected = keyring.get_keyring()
    candidates = [selected, *getattr(selected, "backends", ())]
    allowed = {
        "keyring.backends.Windows",
        "keyring.backends.macOS",
        "keyring.backends.SecretService",
        "keyring.backends.kwallet",
        "keyring.backends.libsecret",
    }
    secure = [backend for backend in candidates if type(backend).__module__ in allowed]
    if not secure:
        raise VaultError("A secure OS keyring is required for Bridge credentials.")
    backend = secure[0]
    account = hashlib.sha256(str(directory.resolve()).encode()).hexdigest()
    try:
        saved: str | None = backend.get_password("ppma-bridge-vault", account)
        if saved is None:
            saved = Fernet.generate_key().decode("ascii")
            backend.set_password("ppma-bridge-vault", account, saved)
        return saved.encode("ascii")
    except Exception as exc:
        raise VaultError("The OS keyring is unavailable or locked.") from exc


class Vault:
    """One encrypted file per account; callers are Bridge connectors, never PPMA.

    ``master_key`` is a dependency-injection seam for offline tests. The CLI always uses
    the OS keyring; there is no environment-key or plaintext-file fallback.
    """

    def __init__(self, directory: Path, *, master_key: bytes | None = None) -> None:
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.directory = directory.resolve()
        if os.name != "nt" and self.directory.stat().st_mode & 0o077:
            raise VaultError("The Bridge vault directory must be owner-only.")
        self._lock = FileLock(self.directory / ".lock")
        try:
            with self._lock:
                self._cipher = Fernet(
                    master_key if master_key is not None else _os_key(self.directory)
                )
        except (ValueError, UnicodeError) as exc:
            raise VaultError("The vault master key is invalid.") from exc

    def _file(self, name: str) -> Path:
        if not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", name):
            raise VaultError(
                "Use a short account name with letters, numbers, underscores or dashes."
            )
        return self.directory / f"{name}.vault"

    def get(self, name: str) -> dict[str, Any]:
        """Authenticate ciphertext before parsing; corrupt credentials fail closed."""
        path = self._file(name)
        try:
            with self._lock:
                value = json.loads(self._cipher.decrypt(path.read_bytes()))
            if (
                not isinstance(value, dict)
                or value.get("account") != name
                or value.get("format") != 1
                or not isinstance(value.get("credentials"), dict)
            ):
                raise ValueError("invalid credential object")
            credentials: dict[str, Any] = value["credentials"]
            return credentials
        except FileNotFoundError as exc:
            raise VaultError("This Bridge account has not been authorized.") from exc
        except (OSError, InvalidToken, ValueError) as exc:
            raise VaultError("Bridge credentials could not be read or authenticated.") from exc

    def exists(self, name: str) -> bool:
        """Whether this account has encrypted material, without opening it."""
        return self._file(name).is_file()

    def put(self, name: str, value: dict[str, Any]) -> None:
        """Replace atomically; an interrupted write leaves the prior credential readable."""
        path = self._file(name)
        encrypted = self._cipher.encrypt(
            json.dumps(
                {
                    "format": 1,
                    "account": name,
                    "credentials": value,
                }
            ).encode("utf-8")
        )
        with self._lock:
            fd, temporary = tempfile.mkstemp(prefix=f".{name}.", dir=self.directory)
            try:
                with os.fdopen(fd, "wb") as stream:
                    stream.write(encrypted)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary, path)
            finally:
                Path(temporary).unlink(missing_ok=True)

    def delete(self, name: str) -> None:
        """Forget this account locally; provider revocation is a separate explicit operation."""
        with self._lock:
            self._file(name).unlink(missing_ok=True)
