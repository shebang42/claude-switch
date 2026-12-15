"""Command line behaviour.

Every invocation gets a store built on in-memory backends via the Click
context object, so no test reaches the real keychain.
"""

import json
import subprocess
from pathlib import Path

import pytest
from click.testing import CliRunner

from claude_switch.cli import cli
from claude_switch.config import ClaudeConfig
from claude_switch.keychain import LIVE_SERVICE, FileKeychain, InMemoryKeychain, stash_service
from claude_switch.state import StateFile
from claude_switch.store import AccountStore
from tests.factories import credential_payload, oauth_account


@pytest.fixture
def runner() -> CliRunner:
    return CliRunner()


@pytest.fixture
def invoke(runner: CliRunner, store: AccountStore):
    def run(*args: str, **kwargs):
        return runner.invoke(cli, list(args), obj=store, **kwargs)

    return run


@pytest.fixture
def two_accounts(store: AccountStore, keychain: InMemoryKeychain) -> AccountStore:
    keychain.write(LIVE_SERVICE, credential_payload(access_token="personal-token"))
    store.adopt("personal")
    keychain.write(stash_service("work"), credential_payload(access_token="work-token"))
    state = store.state.load()
    state.accounts["work"] = state.accounts["personal"].model_copy(
        update={
            "alias": "work",
            "email": "work@example.com",
            "oauth_account": oauth_account("work@example.com", "Work"),
        }
    )
    store.state.save(state)
    return store


def test_list_guides_a_new_user_towards_adopt(invoke):
    result = invoke("list")
    assert result.exit_code == 0
    assert "No accounts enrolled" in result.output
    assert "claude-switch adopt" in result.output


def test_list_marks_the_live_account(invoke, two_accounts):
    result = invoke("list")
    assert result.exit_code == 0
    assert "* personal" in result.output
    assert "[live]" in result.output
    assert "  work" in result.output
    assert "[stashed]" in result.output


def test_list_flags_an_account_whose_credentials_have_gone(
    invoke, two_accounts, keychain: InMemoryKeychain
):
    keychain.delete(stash_service("work"))
    result = invoke("list")
    assert "MISSING" in result.output


def test_adopt_reports_the_account_it_labelled(invoke, keychain: InMemoryKeychain):
    keychain.write(LIVE_SERVICE, credential_payload())
    result = invoke("adopt", "personal")
    assert result.exit_code == 0
    assert "Adopted 'personal' as personal@example.com" in result.output


def test_adopt_fails_cleanly_when_logged_out(invoke):
    result = invoke("adopt", "personal")
    assert result.exit_code == 1
    assert "Error: no live credentials to adopt" in result.output


def test_switch_reports_the_new_live_account(invoke, two_accounts):
    result = invoke("switch", "work")
    assert result.exit_code == 0
    assert "Switched to 'work' (work@example.com)" in result.output


def test_switch_surfaces_the_running_session_guard(
    runner: CliRunner, keychain: InMemoryKeychain, config_path: Path, state_path: Path
):
    from claude_switch.config import ClaudeConfig
    from claude_switch.state import StateFile

    keychain.write(LIVE_SERVICE, credential_payload())
    blocked = AccountStore(
        keychain=keychain,
        state=StateFile(state_path),
        config=ClaudeConfig(config_path),
        session_check=lambda: [4242],
    )
    blocked.adopt("personal")
    keychain.write(stash_service("work"), credential_payload(access_token="work-token"))
    state = blocked.state.load()
    state.accounts["work"] = state.accounts["personal"].model_copy(update={"alias": "work"})
    blocked.state.save(state)

    result = runner.invoke(cli, ["switch", "work"], obj=blocked)
    assert result.exit_code == 1
    assert "pid 4242" in result.output
    assert "--force" in result.output


def test_status_says_so_when_logged_out(invoke):
    result = invoke("status")
    assert result.exit_code == 0
    assert "Not logged in." in result.output


def test_status_reports_the_account_plan_and_expiry(invoke, two_accounts):
    result = invoke("status")
    assert "Alias:   personal" in result.output
    assert "Account: personal@example.com" in result.output
    assert "Org:     Personal" in result.output
    assert "Plan:    max" in result.output
    assert "valid until" in result.output


def test_status_always_warns_that_presence_is_not_validity(invoke, two_accounts):
    result = invoke("status")
    assert "not verified against the server" in result.output


def test_status_explains_an_expired_token_that_can_still_refresh(
    invoke, store: AccountStore, keychain: InMemoryKeychain
):
    keychain.write(LIVE_SERVICE, credential_payload(expires_at=1))
    store.adopt("personal")
    result = invoke("status")
    assert "refreshes on next use" in result.output


def test_status_flags_an_expired_token_with_no_way_back(
    invoke, store: AccountStore, keychain: InMemoryKeychain
):
    keychain.write(LIVE_SERVICE, credential_payload(expires_at=1, refresh_token=None))
    store.adopt("personal")
    result = invoke("status")
    assert "login required" in result.output


def test_export_warns_and_aborts_when_the_user_declines(invoke, two_accounts, tmp_path: Path):
    destination = tmp_path / "out.json"
    result = invoke("export", "--to", str(destination), input="n\n")
    assert result.exit_code != 0
    assert "single-use token" in result.output
    assert not destination.exists()


def test_export_writes_when_confirmed(invoke, two_accounts, tmp_path: Path):
    destination = tmp_path / "out.json"
    result = invoke("export", "--to", str(destination), input="y\n")
    assert result.exit_code == 0
    assert destination.read_text() == credential_payload(access_token="personal-token")
    assert "revokes the other" in result.output


def test_export_yes_skips_the_prompt(invoke, two_accounts, tmp_path: Path):
    destination = tmp_path / "out.json"
    result = invoke("export", "--to", str(destination), "--yes")
    assert result.exit_code == 0
    assert "Continue?" not in result.output


def test_remove_asks_before_deleting(invoke, two_accounts, keychain: InMemoryKeychain):
    result = invoke("remove", "work", input="n\n")
    assert result.exit_code != 0
    assert stash_service("work") in keychain.items()


def test_remove_deletes_when_confirmed(invoke, two_accounts, keychain: InMemoryKeychain):
    result = invoke("remove", "work", "--yes")
    assert result.exit_code == 0
    assert "Removed 'work'." in result.output
    assert stash_service("work") not in keychain.items()


def test_remove_refuses_the_live_account(invoke, two_accounts):
    result = invoke("remove", "personal", "--yes")
    assert result.exit_code == 1
    assert "currently live" in result.output


def test_remove_rejects_an_unknown_alias(invoke, two_accounts):
    result = invoke("remove", "nobody", "--yes")
    assert result.exit_code == 1
    assert "unknown account 'nobody'" in result.output


def test_import_reports_what_it_enrolled(invoke, store: AccountStore, keychain, tmp_path: Path):
    from claude_switch.keychain import keychain_service_for_config_dir

    profile = tmp_path / "work-profile"
    profile.mkdir()
    (profile / ".claude.json").write_text(
        json.dumps({"oauthAccount": oauth_account("work@example.com", "Work")})
    )
    keychain.write(keychain_service_for_config_dir(str(profile)), credential_payload())

    result = invoke("import", "work", "--from", str(profile))

    assert result.exit_code == 0
    assert "Imported 'work' as work@example.com" in result.output
    assert "claude-switch switch work" in result.output


def test_add_parks_the_live_account_and_enrols_the_new_one(
    invoke, store: AccountStore, keychain: InMemoryKeychain, config_path: Path, monkeypatch
):
    keychain.write(LIVE_SERVICE, credential_payload(access_token="personal-token"))
    store.adopt("personal")

    def fake_login(command, **kwargs):
        assert command == ["claude", "auth", "login"]
        # A real login writes fresh credentials into the live slot.
        keychain.write(LIVE_SERVICE, credential_payload(access_token="work-token"))
        from claude_switch.config import ClaudeConfig

        ClaudeConfig(config_path).write_account(oauth_account("work@example.com", "Work"), "u-work")
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(subprocess, "run", fake_login)

    result = invoke("add", "work")

    assert result.exit_code == 0
    assert "Parked 'personal'." in result.output
    assert "Enrolled 'work' as work@example.com" in result.output
    assert keychain.items()[stash_service("personal")] == credential_payload(
        access_token="personal-token"
    )


def test_a_failed_login_restores_the_account_it_parked(
    invoke, store: AccountStore, keychain: InMemoryKeychain, monkeypatch
):
    keychain.write(LIVE_SERVICE, credential_payload(access_token="personal-token"))
    store.adopt("personal")

    monkeypatch.setattr(
        subprocess, "run", lambda command, **kwargs: subprocess.CompletedProcess(command, 1)
    )

    result = invoke("add", "work")

    assert result.exit_code == 1
    assert "Restored 'personal'." in result.output
    assert keychain.items()[LIVE_SERVICE] == credential_payload(access_token="personal-token")
    assert "work" not in store.state.load().accounts


def test_add_rejects_an_alias_already_in_use(invoke, two_accounts):
    result = invoke("add", "work")
    assert result.exit_code == 1
    assert "already enrolled" in result.output


def test_switch_rejects_an_unknown_alias(invoke, two_accounts):
    result = invoke("switch", "nobody")
    assert result.exit_code == 1
    assert "unknown account 'nobody'" in result.output


def test_import_surfaces_a_logged_out_profile(invoke, tmp_path: Path):
    result = invoke("import", "work", "--from", str(tmp_path / "empty"))
    assert result.exit_code == 1
    assert "that profile is logged out" in result.output


def test_export_refuses_when_logged_out(invoke, tmp_path: Path):
    result = invoke("export", "--to", str(tmp_path / "out.json"), "--yes")
    assert result.exit_code == 1
    assert "no live credentials to export" in result.output


def test_export_refuses_to_clobber_without_overwrite(invoke, two_accounts, tmp_path: Path):
    destination = tmp_path / "out.json"
    destination.write_text("existing")
    result = invoke("export", "--to", str(destination), "--yes")
    assert result.exit_code == 1
    assert "--overwrite" in result.output
    assert destination.read_text() == "existing"


def test_export_notes_a_payload_that_cannot_outlive_its_access_token(
    invoke, store: AccountStore, keychain: InMemoryKeychain, tmp_path: Path
):
    keychain.write(LIVE_SERVICE, credential_payload(refresh_token=None))
    store.adopt("personal")
    result = invoke("export", "--to", str(tmp_path / "out.json"), "--yes")
    assert "dies with its access token" in result.output


def test_export_warns_harder_when_the_access_token_has_already_expired(
    invoke, store: AccountStore, keychain: InMemoryKeychain, tmp_path: Path
):
    keychain.write(LIVE_SERVICE, credential_payload(expires_at=1))
    store.adopt("personal")
    result = invoke("export", "--to", str(tmp_path / "out.json"), "--yes")
    assert "revokes the other immediately" in result.output


def test_a_login_that_reports_success_but_leaves_no_credentials_is_not_enrolled(
    invoke, store: AccountStore, keychain: InMemoryKeychain, monkeypatch
):
    keychain.write(LIVE_SERVICE, credential_payload(access_token="personal-token"))
    store.adopt("personal")

    # Exit code 0, but the live slot is still empty.
    monkeypatch.setattr(
        subprocess, "run", lambda command, **kwargs: subprocess.CompletedProcess(command, 0)
    )

    result = invoke("add", "work")

    assert result.exit_code == 1
    assert "Login did not complete." in result.output
    assert keychain.items()[LIVE_SERVICE] == credential_payload(access_token="personal-token")


def test_add_from_a_logged_out_state_needs_nothing_parked(
    invoke, keychain: InMemoryKeychain, config_path: Path, monkeypatch
):
    def fake_login(command, **kwargs):
        keychain.write(LIVE_SERVICE, credential_payload())
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(subprocess, "run", fake_login)

    result = invoke("add", "personal")

    assert result.exit_code == 0
    assert "Parked" not in result.output
    assert "Enrolled 'personal'" in result.output


def test_add_refuses_when_the_live_account_is_unattributable(invoke, keychain: InMemoryKeychain):
    keychain.write(LIVE_SERVICE, credential_payload())
    result = invoke("add", "work")
    assert result.exit_code == 1
    assert "unrecognised account" in result.output


# --- storage failures are reported, not dumped as a traceback -------------


@pytest.fixture
def file_store(tmp_path: Path) -> tuple[AccountStore, FileKeychain]:
    home = tmp_path / "home"
    backend = FileKeychain(
        live_path=home / ".claude" / ".credentials.json",
        stash_dir=home / ".config" / "claude-switch" / "stash",
    )
    config = home / ".claude.json"
    config.parent.mkdir(parents=True)
    config.write_text(json.dumps({"oauthAccount": oauth_account()}))
    store = AccountStore(
        keychain=backend,
        state=StateFile(home / ".config" / "claude-switch" / "state.json"),
        config=ClaudeConfig(config),
        session_check=lambda: [],
    )
    return store, backend


def _assert_clean_error(result, fragment: str) -> None:
    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)
    assert result.output.startswith("Error: ")
    assert fragment in result.output
    assert "Traceback" not in result.output


def test_an_unreadable_credentials_file_is_an_error_message(runner, file_store):
    store, backend = file_store
    backend.write(LIVE_SERVICE, credential_payload())
    backend.live_path.chmod(0o000)
    try:
        result = runner.invoke(cli, ["status"], obj=store)
    finally:
        backend.live_path.chmod(0o600)
    _assert_clean_error(result, "cannot read credential slot")


def test_an_unwritable_state_directory_is_an_error_message(runner, file_store):
    store, backend = file_store
    backend.write(LIVE_SERVICE, credential_payload())
    store.state.path.parent.mkdir(parents=True)
    store.state.path.parent.chmod(0o500)
    try:
        result = runner.invoke(cli, ["adopt", "private"], obj=store)
    finally:
        store.state.path.parent.chmod(0o700)
    _assert_clean_error(result, "Permission denied")


def test_an_unwritable_stash_aborts_a_switch_with_the_live_account_in_place(runner, file_store):
    store, backend = file_store
    backend.write(LIVE_SERVICE, credential_payload(access_token="personal-token"))
    store.adopt("personal")
    backend.write(stash_service("work"), credential_payload(access_token="work-token"))
    state = store.state.load()
    state.accounts["work"] = state.accounts["personal"].model_copy(update={"alias": "work"})
    store.state.save(state)
    backend.stash_dir.chmod(0o500)
    try:
        result = runner.invoke(cli, ["switch", "work"], obj=store)
    finally:
        backend.stash_dir.chmod(0o700)
    _assert_clean_error(result, "failed to write credential slot")
    assert backend.read(LIVE_SERVICE) == credential_payload(access_token="personal-token")


def test_an_unwritable_export_destination_is_an_error_message(invoke, two_accounts, tmp_path: Path):
    locked = tmp_path / "locked"
    locked.mkdir()
    locked.chmod(0o500)
    try:
        result = invoke("export", "--to", str(locked / ".credentials.json"), "--yes")
    finally:
        locked.chmod(0o700)
    _assert_clean_error(result, "Permission denied")


def test_a_bug_still_surfaces_as_an_exception(invoke, store: AccountStore, monkeypatch):
    def broken() -> None:
        raise RuntimeError("a bug, not a storage failure")

    monkeypatch.setattr(store, "live_credentials", broken)
    result = invoke("status")
    assert isinstance(result.exception, RuntimeError)


@pytest.mark.parametrize(
    ("content", "fragment"),
    [("{not json", "is not valid JSON"), ("[1, 2]", "does not contain a JSON object")],
)
def test_a_broken_claude_json_is_an_error_message(
    invoke, store: AccountStore, keychain: InMemoryKeychain, content: str, fragment: str
):
    keychain.write(LIVE_SERVICE, credential_payload())
    store.config.path.write_text(content)

    result = invoke("adopt", "private")

    _assert_clean_error(result, fragment)
    assert store.state.load().accounts == {}


def test_a_valid_claude_json_still_adopts(invoke, keychain: InMemoryKeychain):
    keychain.write(LIVE_SERVICE, credential_payload())
    result = invoke("adopt", "private")
    assert result.exit_code == 0
    assert "Adopted 'private'" in result.output
