"""Keychain backends.

Payloads are stored hex-encoded, matching what Claude Code itself does: the
``security`` command line is visible to process monitors, so the raw token
must never appear as an argument. Writes prefer ``security -i`` (payload on
stdin) and fall back to argv only when the command would exceed the 4096-byte
``fgets`` buffer that ``security -i`` reads with.
"""

import subprocess
from getpass import getuser
from typing import Protocol

# `security -i` reads stdin with a 4096-byte buffer; a longer line is silently
# truncated mid-argument, which fails the write while leaving the previous
# entry intact. Keep headroom below the limit.
_STDIN_LINE_LIMIT = 4096 - 64


class KeychainError(RuntimeError):
    """Raised when a keychain operation fails."""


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

    def items(self) -> dict[str, str]:
        """Snapshot of every occupied slot, for assertions."""
        return dict(self._entries)
