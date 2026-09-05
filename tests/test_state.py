"""Persistence of the switch registry."""

import stat
from pathlib import Path

import pytest

from claude_switch.models import AccountRecord, SwitchState
from claude_switch.state import StateFile, default_state_path


def test_absent_state_loads_as_empty(tmp_path: Path):
    state = StateFile(tmp_path / "absent.json").load()
    assert state == SwitchState()


def test_a_saved_state_round_trips(tmp_path: Path):
    path = tmp_path / "state.json"
    original = SwitchState(
        current_alias="personal",
        accounts={
            "personal": AccountRecord(
                alias="personal",
                email="personal@example.com",
                organization_name="Personal",
                subscription_type="max",
                oauth_account={"emailAddress": "personal@example.com"},
                user_id="user-personal",
            )
        },
    )
    StateFile(path).save(original)

    restored = StateFile(path).load()
    assert restored.current_alias == "personal"
    assert restored.accounts["personal"].email == "personal@example.com"
    assert restored.accounts["personal"].user_id == "user-personal"
    assert restored.accounts["personal"].added_at == original.accounts["personal"].added_at


def test_corrupt_state_degrades_to_empty_rather_than_blocking_every_command(tmp_path: Path):
    path = tmp_path / "state.json"
    path.write_text("{ truncated")
    assert StateFile(path).load() == SwitchState()


def test_state_that_is_valid_json_but_the_wrong_shape_degrades_to_empty(tmp_path: Path):
    path = tmp_path / "state.json"
    path.write_text('{"accounts": "not-a-mapping"}')
    assert StateFile(path).load() == SwitchState()


def test_saving_creates_the_directory_and_an_owner_only_file(tmp_path: Path):
    path = tmp_path / "nested" / "state.json"
    StateFile(path).save(SwitchState())
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_saving_leaves_no_temporary_files_behind(tmp_path: Path):
    path = tmp_path / "state.json"
    store = StateFile(path)
    store.save(SwitchState(current_alias="a"))
    store.save(SwitchState(current_alias="b"))
    assert list(path.parent.glob("*.tmp")) == []
    assert store.load().current_alias == "b"


def test_the_default_location_sits_under_the_user_config_directory():
    path = default_state_path()
    assert path.name == "state.json"
    assert path.parent.name == "claude-switch"


def test_a_failed_save_leaves_the_previous_state_intact(tmp_path: Path, monkeypatch):
    import os

    path = tmp_path / "state.json"
    store = StateFile(path)
    store.save(SwitchState(current_alias="personal"))

    def explode(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(os, "fsync", explode)
    with pytest.raises(OSError):
        store.save(SwitchState(current_alias="work"))

    assert list(path.parent.glob("*.tmp")) == []
    assert store.load().current_alias == "personal"
