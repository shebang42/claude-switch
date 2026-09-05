"""The .credentials.json file Claude Code reads when no keychain is available."""

import os
import stat
from pathlib import Path

import pytest

from claude_switch.credsfile import CredentialsFile, default_credentials_path
from tests.factories import credential_payload


def test_the_default_path_follows_claude_config_dir(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "profile"))
    assert default_credentials_path() == tmp_path / "profile" / ".credentials.json"


def test_the_default_path_expands_a_tilde(monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "~/.claude-work")
    assert default_credentials_path() == Path.home() / ".claude-work" / ".credentials.json"


def test_the_default_path_falls_back_to_the_standard_profile(monkeypatch):
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    assert default_credentials_path() == Path.home() / ".claude" / ".credentials.json"


def test_the_payload_is_written_byte_for_byte(tmp_path: Path):
    payload = credential_payload()
    path = tmp_path / ".credentials.json"
    CredentialsFile(path).write(payload)
    # Verbatim, so no field a future release adds is dropped in a re-serialise.
    assert path.read_text() == payload


def test_the_file_is_owner_only(tmp_path: Path):
    path = tmp_path / ".credentials.json"
    CredentialsFile(path).write(credential_payload())
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_writing_creates_missing_parent_directories(tmp_path: Path):
    path = tmp_path / "nested" / "deeper" / ".credentials.json"
    CredentialsFile(path).write(credential_payload())
    assert path.exists()


def test_an_empty_payload_is_refused(tmp_path: Path):
    with pytest.raises(ValueError, match="refusing to write an empty"):
        CredentialsFile(tmp_path / ".credentials.json").write("")


def test_a_symlink_at_the_destination_is_replaced_not_followed(tmp_path: Path):
    target = tmp_path / "elsewhere.json"
    target.write_text("untouched")
    path = tmp_path / ".credentials.json"
    path.symlink_to(target)

    CredentialsFile(path).write(credential_payload())

    assert not path.is_symlink()
    assert target.read_text() == "untouched"


def test_a_dead_symlink_counts_as_existing(tmp_path: Path):
    path = tmp_path / ".credentials.json"
    path.symlink_to(tmp_path / "nothing-here.json")
    assert CredentialsFile(path).exists() is True


def test_a_failed_write_leaves_no_temporary_file_behind(tmp_path: Path, monkeypatch):
    path = tmp_path / ".credentials.json"

    def explode(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(os, "fsync", explode)
    with pytest.raises(OSError):
        CredentialsFile(path).write(credential_payload())

    assert not path.exists()
    assert list(tmp_path.glob("*.tmp")) == []
