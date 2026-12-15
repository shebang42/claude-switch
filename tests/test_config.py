"""Reading and patching ~/.claude.json."""

import json
import stat
from pathlib import Path

import pytest

from claude_switch.config import ClaudeConfig, ConfigError
from tests.factories import oauth_account


def test_reads_identity_from_an_existing_config(config_path: Path):
    config = ClaudeConfig(config_path)
    account = config.read_oauth_account()
    assert account is not None
    assert account["emailAddress"] == "personal@example.com"
    assert config.read_user_id() == "user-personal"


def test_a_missing_config_reads_as_empty_rather_than_raising(tmp_path: Path):
    config = ClaudeConfig(tmp_path / "absent.json")
    assert config.read_oauth_account() is None
    assert config.read_user_id() is None


def test_writing_preserves_every_other_key(config_path: Path):
    config = ClaudeConfig(config_path)
    config.write_account(oauth_account("work@example.com", "Work"), "user-work")

    data = json.loads(config_path.read_text())
    assert data["oauthAccount"]["emailAddress"] == "work@example.com"
    assert data["userID"] == "user-work"
    # Project trust state is the reason writes are read-modify-write.
    assert data["projects"]["/some/project"]["hasTrustDialogAccepted"] is True


def test_a_none_user_id_leaves_the_existing_one_alone(config_path: Path):
    config = ClaudeConfig(config_path)
    config.write_account(oauth_account("work@example.com"), None)
    assert json.loads(config_path.read_text())["userID"] == "user-personal"


def test_writing_creates_the_parent_directory_and_an_owner_only_file(tmp_path: Path):
    path = tmp_path / "nested" / "deeper" / ".claude.json"
    ClaudeConfig(path).write_account(oauth_account(), "user-1")
    assert path.exists()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_writing_keeps_the_permissions_an_existing_file_already_had(config_path: Path):
    config_path.chmod(0o644)
    ClaudeConfig(config_path).write_account(oauth_account(), "user-1")
    assert stat.S_IMODE(config_path.stat().st_mode) == 0o644


def test_a_failed_write_leaves_no_temporary_file_behind(config_path: Path, monkeypatch):
    def explode(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr("json.dump", explode)
    with pytest.raises(OSError):
        ClaudeConfig(config_path).write_account(oauth_account(), "user-1")

    assert list(config_path.parent.glob("*.tmp")) == []
    # The original file survived intact.
    assert json.loads(config_path.read_text())["userID"] == "user-personal"


def test_corrupt_json_is_reported_rather_than_silently_discarded(tmp_path: Path):
    path = tmp_path / ".claude.json"
    path.write_text("{not json")
    with pytest.raises(ConfigError, match="not valid JSON"):
        ClaudeConfig(path).read_oauth_account()


def test_a_json_array_is_rejected_as_a_config(tmp_path: Path):
    path = tmp_path / ".claude.json"
    path.write_text("[1, 2, 3]")
    with pytest.raises(ConfigError, match="does not contain a JSON object"):
        ClaudeConfig(path).read_user_id()


def test_a_non_object_oauth_account_reads_as_absent(tmp_path: Path):
    path = tmp_path / ".claude.json"
    path.write_text(json.dumps({"oauthAccount": "not-an-object", "userID": 42}))
    config = ClaudeConfig(path)
    assert config.read_oauth_account() is None
    assert config.read_user_id() is None


def test_check_accepts_a_missing_or_valid_file(tmp_path: Path):
    ClaudeConfig(tmp_path / "absent.json").check()
    path = tmp_path / ".claude.json"
    path.write_text('{"userID": "u"}')
    ClaudeConfig(path).check()


@pytest.mark.parametrize("content", ["{broken", "[]", '"text"'])
def test_check_rejects_a_file_that_is_not_a_json_object(tmp_path: Path, content: str):
    path = tmp_path / ".claude.json"
    path.write_text(content)
    with pytest.raises(ConfigError):
        ClaudeConfig(path).check()
