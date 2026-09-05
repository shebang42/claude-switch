"""Persistence for the switch registry.

Holds which alias is live and the non-secret metadata needed to restore each
account's identity into ``~/.claude.json``. Credentials never land here.
"""

import json
import os
import tempfile
from pathlib import Path

from claude_switch.models import SwitchState

_FILE_MODE = 0o600


def default_state_path() -> Path:
    """Standard location of the state file."""
    return Path.home() / ".config" / "claude-switch" / "state.json"


class StateFile:
    """A JSON-backed :class:`SwitchState`."""

    def __init__(self, path: Path) -> None:
        """Wrap the state file at ``path``.

        Args:
            path: Location of the state file.
        """
        self.path = path

    def load(self) -> SwitchState:
        """Read the state, returning empty state when absent or corrupt."""
        if not self.path.exists():
            return SwitchState()
        try:
            return SwitchState.model_validate_json(self.path.read_text())
        except (json.JSONDecodeError, ValueError):
            return SwitchState()

    def save(self, state: SwitchState) -> None:
        """Write the state atomically with owner-only permissions."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle, temp_name = tempfile.mkstemp(dir=self.path.parent, suffix=".tmp")
        temp_path = Path(temp_name)
        try:
            with os.fdopen(handle, "w") as stream:
                stream.write(state.model_dump_json(indent=2))
                stream.flush()
                os.fsync(stream.fileno())
            temp_path.chmod(_FILE_MODE)
            temp_path.replace(self.path)
        except BaseException:
            temp_path.unlink(missing_ok=True)
            raise
