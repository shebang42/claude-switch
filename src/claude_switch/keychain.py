"""Credential slot backends.

A backend stores named credential payloads ("slots"). Two real backends exist,
one per place Claude Code keeps its credentials:

- ``MacOsKeychain``: the macOS login keychain. Payloads are stored
  hex-encoded, matching what Claude Code itself does: the ``security`` command
  line is visible to process monitors, so the raw token must never appear as
  an argument. Writes prefer ``security -i`` (payload on stdin) and fall back
  to argv only when the command would exceed the 4096-byte ``fgets`` buffer
  that ``security -i`` reads with.
- ``FileKeychain``: owner-only files, for platforms where Claude Code keeps
  its credentials in ``.credentials.json``.
"""

import hashlib
import stat
import subprocess
import sys
import unicodedata
from getpass import getuser
from pathlib import Path
from typing import Protocol
from urllib.parse import quote

from claude_switch.credsfile import CREDENTIALS_FILENAME, CredentialsFile

# The service name Claude Code reads when CLAUDE_CONFIG_DIR is unset.
LIVE_SERVICE = "Claude Code-credentials"

_STASH_PREFIX = "claude-switch:"
_PROFILE_PREFIX = "file:"
_STASH_DIR_MODE = 0o700

# `security -i` reads stdin with a 4096-byte buffer; a longer line is silently
# truncated mid-argument, which fails the write while leaving the previous
# entry intact. Keep headroom below the limit.
_STDIN_LINE_LIMIT = 4096 - 64


class KeychainError(RuntimeError):
    """Raised when a keychain operation fails."""


def _reason(exc: Exception) -> str:
    """The OS reason for ``exc`` without the path it repeats, else its message."""
    return getattr(exc, "strerror", None) or str(exc)


def stash_service(alias: str) -> str:
    """Service name of the slot holding the credentials of a non-live account."""
    return f"{_STASH_PREFIX}{alias}"


def keychain_service_for_config_dir(config_dir: str | None) -> str:
    """Keychain service name Claude Code uses on macOS for a CLAUDE_CONFIG_DIR.

    Mirrors ``getMacOsKeychainStorageServiceName``: the suffix is the first
    eight hex characters of the SHA-256 of the environment variable's raw,
    NFC-normalised string, and is omitted entirely when the variable is unset.
    The hash covers the literal value, so "~/.claude-temp" and
    "/Users/you/.claude-temp" do not resolve to the same entry.

    Args:
        config_dir: The ``CLAUDE_CONFIG_DIR`` value, or None when unset.
    """
    if config_dir is None:
        return LIVE_SERVICE
    normalised = unicodedata.normalize("NFC", config_dir)
    digest = hashlib.sha256(normalised.encode("utf-8")).hexdigest()[:8]
    return f"{LIVE_SERVICE}-{digest}"


class KeychainBackend(Protocol):
    """Storage for named credential payloads."""

    def read(self, service: str) -> str | None:
        """Return the payload for ``service``, or None when absent."""
        ...

    def write(self, service: str, payload: str) -> None:
        """Store ``payload`` under ``service``, replacing any existing entry."""
        ...

    def delete(self, service: str) -> bool:
        """Delete ``service``. Returns whether an entry was actually removed."""
        ...

    def profile_service(self, config_dir: str | None) -> str:
        """Service name of the slot a ``CLAUDE_CONFIG_DIR`` profile reads.

        Returns ``LIVE_SERVICE`` when ``config_dir`` is the default profile.
        """
        ...


class MacOsKeychain:
    """The macOS login keychain, driven through the ``security`` CLI."""

    def __init__(self, account: str | None = None) -> None:
        """Target the login keychain as ``account``.

        Args:
            account: Keychain account name. Defaults to the current username,
                matching what Claude Code uses.
        """
        self._account = account or getuser()

    def read(self, service: str) -> str | None:
        """Return the payload for ``service``, or None when absent."""
        result = subprocess.run(
            ["security", "find-generic-password", "-a", self._account, "-w", "-s", service],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode != 0:
            return None
        raw = result.stdout.strip()
        if not raw:
            return None
        try:
            return bytes.fromhex(raw).decode("utf-8")
        except ValueError:
            # Entries written as plain text rather than hex still read back.
            return raw

    def write(self, service: str, payload: str) -> None:
        """Store ``payload`` under ``service``, replacing any existing entry."""
        if not payload:
            raise KeychainError("refusing to write an empty payload")
        hex_value = payload.encode("utf-8").hex()
        command = f'add-generic-password -U -a "{self._account}" -s "{service}" -X "{hex_value}"\n'
        if len(command) <= _STDIN_LINE_LIMIT:
            result = subprocess.run(
                ["security", "-i"], input=command, capture_output=True, text=True, check=False
            )
        else:
            result = subprocess.run(
                [
                    "security",
                    "add-generic-password",
                    "-U",
                    "-a",
                    self._account,
                    "-s",
                    service,
                    "-X",
                    hex_value,
                ],
                capture_output=True,
                text=True,
                check=False,
            )
        if result.returncode != 0:
            raise KeychainError(
                f"failed to write keychain entry {service}: {result.stderr.strip()}"
            )

    def delete(self, service: str) -> bool:
        """Delete ``service``. Returns whether an entry was actually removed."""
        result = subprocess.run(
            ["security", "delete-generic-password", "-a", self._account, "-s", service],
            capture_output=True,
            text=True,
            check=False,
        )
        return result.returncode == 0

    def profile_service(self, config_dir: str | None) -> str:
        """Service name of the slot a ``CLAUDE_CONFIG_DIR`` profile reads."""
        return keychain_service_for_config_dir(config_dir)


class FileKeychain:
    """Credential slots as owner-only files, as Claude Code uses them on Linux.

    The live slot is the standard profile's ``.credentials.json``. Each stash
    slot is a file in ``stash_dir``, named after the percent-encoded alias, so
    any alias maps to exactly one file directly inside ``stash_dir``. A
    profile slot is the ``.credentials.json`` inside that profile's directory.

    A slot that exists but cannot be read raises instead of reading as absent:
    the store treats an absent live slot as "logged out" and would write over
    it.
    """

    def __init__(self, live_path: Path | None = None, stash_dir: Path | None = None) -> None:
        """Place the live slot and the stash.

        Args:
            live_path: The credentials file Claude Code reads. Defaults to
                ``~/.claude/.credentials.json``.
            stash_dir: Directory for stashed accounts. Defaults to
                ``~/.config/claude-switch/stash``, beside the state file.
        """
        self.live_path = live_path or Path.home() / ".claude" / CREDENTIALS_FILENAME
        self.stash_dir = stash_dir or Path.home() / ".config" / "claude-switch" / "stash"

    def path_for(self, service: str) -> Path:
        """The file that holds ``service``.

        Raises:
            KeychainError: When ``service`` is not a slot this backend knows.
        """
        if service == LIVE_SERVICE:
            return self.live_path
        if service.startswith(_STASH_PREFIX):
            alias = service.removeprefix(_STASH_PREFIX)
            return self.stash_dir / f"{quote(alias, safe='')}.json"
        if service.startswith(_PROFILE_PREFIX):
            return Path(service.removeprefix(_PROFILE_PREFIX))
        raise KeychainError(f"unknown credential slot '{service}'")

    def profile_service(self, config_dir: str | None) -> str:
        """Service name of the slot a ``CLAUDE_CONFIG_DIR`` profile reads.

        Unlike the macOS keychain, the slot follows the directory, not the
        literal string: ``~/.claude-work`` and its absolute path are one slot.
        """
        if config_dir is None:
            return LIVE_SERVICE
        directory = Path(config_dir).expanduser().resolve()
        if directory == self.live_path.parent.resolve():
            return LIVE_SERVICE
        return f"{_PROFILE_PREFIX}{directory / CREDENTIALS_FILENAME}"

    def read(self, service: str) -> str | None:
        """Return the payload for ``service``, or None when absent or empty.

        Raises:
            KeychainError: When the slot exists but cannot be read.
        """
        path = self.path_for(service)
        try:
            payload = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        except (OSError, UnicodeDecodeError) as exc:
            raise KeychainError(f"cannot read credential slot {path}: {_reason(exc)}") from exc
        return payload if payload.strip() else None

    def write(self, service: str, payload: str) -> None:
        """Store ``payload`` under ``service``, atomically and owner-only."""
        if not payload:
            raise KeychainError("refusing to write an empty payload")
        path = self.path_for(service)
        try:
            if path.parent == self.stash_dir:
                self._prepare_stash_dir()
            CredentialsFile(path).write(payload)
        except OSError as exc:
            raise KeychainError(f"failed to write credential slot {path}: {_reason(exc)}") from exc

    def _prepare_stash_dir(self) -> None:
        """Create the stash directory owner-only, and strip group and other access.

        Owner bits of an existing directory are left alone, so a directory the
        owner made read-only stays read-only.
        """
        self.stash_dir.mkdir(mode=_STASH_DIR_MODE, parents=True, exist_ok=True)
        mode = stat.S_IMODE(self.stash_dir.stat().st_mode)
        if mode & ~_STASH_DIR_MODE:
            self.stash_dir.chmod(mode & _STASH_DIR_MODE)

    def delete(self, service: str) -> bool:
        """Delete ``service``. Returns whether a slot was actually removed."""
        path = self.path_for(service)
        try:
            path.unlink()
        except FileNotFoundError:
            return False
        except OSError as exc:
            raise KeychainError(f"failed to delete credential slot {path}: {_reason(exc)}") from exc
        return True


def default_backend() -> KeychainBackend:
    """The backend for where Claude Code keeps credentials on this platform."""
    if sys.platform == "darwin":
        return MacOsKeychain()
    return FileKeychain()


class InMemoryKeychain:
    """Test double that records the order of operations.

    Order matters: a switch that writes before it reads, or deletes before it
    writes, can leave a credential family duplicated or lost.
    """

    def __init__(self) -> None:
        """Start with every slot empty."""
        self._entries: dict[str, str] = {}
        self.operations: list[tuple[str, str]] = []

    def read(self, service: str) -> str | None:
        """Return the payload for ``service``, or None when absent."""
        self.operations.append(("read", service))
        return self._entries.get(service)

    def write(self, service: str, payload: str) -> None:
        """Store ``payload`` under ``service``, replacing any existing entry."""
        if not payload:
            raise KeychainError("refusing to write an empty payload")
        self.operations.append(("write", service))
        self._entries[service] = payload

    def delete(self, service: str) -> bool:
        """Delete ``service``. Returns whether an entry was actually removed."""
        self.operations.append(("delete", service))
        return self._entries.pop(service, None) is not None

    def profile_service(self, config_dir: str | None) -> str:
        """Service name of a profile's slot, using the macOS naming scheme."""
        return keychain_service_for_config_dir(config_dir)

    def items(self) -> dict[str, str]:
        """Snapshot of every occupied slot, for assertions."""
        return dict(self._entries)
