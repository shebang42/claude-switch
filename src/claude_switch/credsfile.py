"""Claude Code's file-based credential store (``.credentials.json``).

Claude Code reads this file when no keychain is available. Writing one is the
only operation in this tool that duplicates a credential family instead of
moving it, so the file is written owner-only and atomically: a half-written
credentials file is worse than no file at all, since Claude Code will read it
and fail rather than fall back to anything.
"""

import os
import tempfile
from pathlib import Path

_FILE_MODE = 0o600

CREDENTIALS_FILENAME = ".credentials.json"


def default_credentials_path() -> Path:
    """Where Claude Code looks for a credentials file in this environment.

    Follows ``CLAUDE_CONFIG_DIR`` when set, so an export lands in the profile
    the caller's shell is pointed at rather than always in ``~/.claude``.
    """
    config_dir = os.environ.get("CLAUDE_CONFIG_DIR")
    base = Path(config_dir).expanduser() if config_dir else Path.home() / ".claude"
    return base / CREDENTIALS_FILENAME


class CredentialsFile:
    """A ``.credentials.json`` file on disk."""

    def __init__(self, path: Path) -> None:
        """Wrap the credentials file at ``path``.

        Args:
            path: Location of the credentials file.
        """
        self.path = path

    def exists(self) -> bool:
        """Whether anything already occupies the path, including a dead symlink."""
        return self.path.exists() or self.path.is_symlink()

    def write(self, payload: str) -> None:
        """Write ``payload`` verbatim, atomically and owner-only.

        The payload is stored byte for byte rather than re-serialised, so no
        field a future Claude Code release adds is silently dropped. The
        rename replaces the path itself, so a symlink planted at the
        destination is overwritten rather than followed.

        Args:
            payload: The raw credential JSON.

        Raises:
            ValueError: When the payload is empty.
        """
        if not payload:
            raise ValueError("refusing to write an empty credentials file")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle, temp_name = tempfile.mkstemp(dir=self.path.parent, suffix=".tmp")
        temp_path = Path(temp_name)
        try:
            with os.fdopen(handle, "w") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            temp_path.chmod(_FILE_MODE)
            temp_path.replace(self.path)
        except BaseException:
            temp_path.unlink(missing_ok=True)
            raise
