"""Read and patch the Claude Code global config (``~/.claude.json``).

Only ``oauthAccount`` and ``userID`` are touched. That file also holds project
trust state, onboarding flags and caches, so writes are read-modify-write and
atomic: a truncated ``.claude.json`` would cost the user far more than a failed
switch.
"""

import json
import os
import stat
import tempfile
from pathlib import Path
from typing import Any

_DEFAULT_MODE = 0o600


class ConfigError(RuntimeError):
    """Raised when the config file cannot be read or written."""


class ClaudeConfig:
    """The Claude Code global config file."""

    def __init__(self, path: Path) -> None:
        """Wrap the config file at ``path``.

        Args:
            path: Location of ``.claude.json``.
        """
        self.path = path

    def _load(self) -> dict[str, Any]:
        if not self.path.exists():
            return {}
        try:
            data = json.loads(self.path.read_text())
        except json.JSONDecodeError as exc:
            raise ConfigError(f"{self.path} is not valid JSON: {exc}") from exc
        if not isinstance(data, dict):
            raise ConfigError(f"{self.path} does not contain a JSON object")
        return data

    def check(self) -> None:
        """Raise when the file is present but unusable.

        Raises:
            ConfigError: When the file is not valid JSON or not a JSON object.
            OSError: When the file cannot be read.
        """
        self._load()

    def read_oauth_account(self) -> dict[str, Any] | None:
        """The stored ``oauthAccount`` object, or None when absent."""
        value = self._load().get("oauthAccount")
        return value if isinstance(value, dict) else None

    def read_user_id(self) -> str | None:
        """The stored ``userID``, or None when absent."""
        value = self._load().get("userID")
        return value if isinstance(value, str) else None

    def write_account(self, oauth_account: dict[str, Any], user_id: str | None) -> None:
        """Replace the account identity, preserving every other key.

        Args:
            oauth_account: The ``oauthAccount`` object to install.
            user_id: The ``userID`` to install. Left unchanged when None.
        """
        data = self._load()
        data["oauthAccount"] = oauth_account
        if user_id is not None:
            data["userID"] = user_id
        self._write_atomic(data)

    def _write_atomic(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        mode = stat.S_IMODE(self.path.stat().st_mode) if self.path.exists() else _DEFAULT_MODE
        handle, temp_name = tempfile.mkstemp(dir=self.path.parent, suffix=".tmp")
        temp_path = Path(temp_name)
        try:
            with os.fdopen(handle, "w") as stream:
                json.dump(data, stream, indent=2)
                stream.flush()
                os.fsync(stream.fileno())
            temp_path.chmod(mode)
            temp_path.replace(self.path)
        except BaseException:
            temp_path.unlink(missing_ok=True)
            raise
