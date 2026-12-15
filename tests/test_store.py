"""Move-based account switching.

The invariant under test throughout: a credential family occupies exactly one
keychain slot at all times. Duplicating one is not a backup, it is a second
copy of a single-use refresh token that dies when the other copy refreshes.
"""

import json
from pathlib import Path

import pytest

from claude_switch.config import ClaudeConfig, ConfigError
from claude_switch.credsfile import CredentialsFile
from claude_switch.keychain import (
    LIVE_SERVICE,
    InMemoryKeychain,
    keychain_service_for_config_dir,
    stash_service,
)
from claude_switch.state import StateFile, default_state_path
from claude_switch.store import AccountStore, StoreError
from tests.factories import credential_payload, oauth_account


@pytest.fixture
def enrolled(store: AccountStore, keychain: InMemoryKeychain) -> AccountStore:
    """A store with 'personal' live and 'work' stashed."""
    keychain.write(LIVE_SERVICE, credential_payload(access_token="personal-token"))
    store.adopt("personal")
    keychain.write(stash_service("work"), credential_payload(access_token="work-token"))
    state = store.state.load()
    state.accounts["work"] = (
        store.state.load()
        .accounts["personal"]
        .model_copy(
            update={
                "alias": "work",
                "email": "work@example.com",
                "oauth_account": oauth_account("work@example.com", "Work"),
                "user_id": "user-work",
            }
        )
    )
    store.state.save(state)
    return store


def live_families(keychain: InMemoryKeychain) -> list[str]:
    """Every distinct access token currently held, across all slots."""
    return [json.loads(p)["claudeAiOauth"]["accessToken"] for p in keychain.items().values()]


# --- service naming -------------------------------------------------------


def test_an_unset_config_dir_maps_to_the_slot_claude_code_reads():
    assert keychain_service_for_config_dir(None) == LIVE_SERVICE
    assert LIVE_SERVICE == "Claude Code-credentials"


def test_the_service_suffix_is_the_hash_of_the_literal_env_var():
    assert (
        keychain_service_for_config_dir("/Users/you/.claude-work")
        == "Claude Code-credentials-f7aef36f"
    )


def test_an_unexpanded_tilde_is_a_different_entry_from_its_absolute_path():
    # The hash covers the raw string, so these must not collide.
    assert keychain_service_for_config_dir("~/.claude-work") != keychain_service_for_config_dir(
        "/Users/you/.claude-work"
    )


def test_the_config_dir_is_nfc_normalised_before_hashing():
    # Same path, but one spells the accent as a single code point and the
    # other as "e" plus a combining acute. macOS hands out both.
    composed = "/Users/you/.caf\u00e9"
    decomposed = "/Users/you/.cafe\u0301"
    assert composed != decomposed
    assert keychain_service_for_config_dir(composed) == keychain_service_for_config_dir(decomposed)


def test_stash_slots_are_namespaced_away_from_claude_codes_own_entries():
    assert stash_service("work") == "claude-switch:work"
    assert not stash_service("work").startswith(LIVE_SERVICE)


# --- adopt ----------------------------------------------------------------


def test_adopt_labels_the_live_credentials_without_moving_anything(
    store: AccountStore, keychain: InMemoryKeychain
):
    keychain.write(LIVE_SERVICE, credential_payload())

    record = store.adopt("personal")

    assert record.email == "personal@example.com"
    assert record.organization_name == "Personal"
    assert record.subscription_type == "max"
    assert record.user_id == "user-personal"
    assert list(keychain.items()) == [LIVE_SERVICE]
    assert store.state.load().current_alias == "personal"


def test_adopt_refuses_when_nothing_is_logged_in(store: AccountStore):
    with pytest.raises(StoreError, match="no live credentials to adopt"):
        store.adopt("personal")


def test_adopt_refuses_an_alias_already_in_use(enrolled: AccountStore):
    with pytest.raises(StoreError, match="already enrolled"):
        enrolled.adopt("work")


# --- switch ---------------------------------------------------------------


def test_switch_moves_both_families_leaving_no_duplicate(
    enrolled: AccountStore, keychain: InMemoryKeychain
):
    enrolled.switch("work")

    assert keychain.items()[LIVE_SERVICE] == credential_payload(access_token="work-token")
    assert keychain.items()[stash_service("personal")] == credential_payload(
        access_token="personal-token"
    )
    assert stash_service("work") not in keychain.items()
    assert sorted(live_families(keychain)) == ["personal-token", "work-token"]


def test_switch_installs_the_targets_identity_into_the_config(
    enrolled: AccountStore, config_path: Path
):
    enrolled.switch("work")

    data = json.loads(config_path.read_text())
    assert data["oauthAccount"]["emailAddress"] == "work@example.com"
    assert data["userID"] == "user-work"
    assert data["projects"]["/some/project"]["hasTrustDialogAccepted"] is True


def test_switch_records_the_new_live_alias(enrolled: AccountStore):
    enrolled.switch("work")
    assert enrolled.state.load().current_alias == "work"


def test_switching_to_the_account_already_live_is_a_no_op(
    enrolled: AccountStore, keychain: InMemoryKeychain
):
    before = keychain.items()
    enrolled.switch("personal")
    assert keychain.items() == before


def test_switch_rejects_an_unknown_alias(enrolled: AccountStore):
    with pytest.raises(StoreError, match="unknown account 'nobody'"):
        enrolled.switch("nobody")


def test_a_missing_stash_aborts_before_the_live_slot_is_disturbed(
    enrolled: AccountStore, keychain: InMemoryKeychain
):
    keychain.delete(stash_service("work"))
    before = keychain.items()

    with pytest.raises(StoreError, match="no stored credentials for 'work'"):
        enrolled.switch("work")

    # The live account must not end up duplicated across two slots.
    assert keychain.items() == before
    assert enrolled.state.load().current_alias == "personal"


def test_switch_refuses_when_the_live_credentials_are_unattributable(
    enrolled: AccountStore, keychain: InMemoryKeychain
):
    # A manual `claude /login` replaced the live credentials, so the tool no
    # longer knows whose stash the outgoing family belongs in.
    state = enrolled.state.load()
    state.current_alias = None
    enrolled.state.save(state)
    keychain.write(LIVE_SERVICE, credential_payload(access_token="mystery-token"))
    before = keychain.items()

    with pytest.raises(StoreError, match="unrecognised account"):
        enrolled.switch("work")

    assert keychain.items() == before


def test_switch_captures_identity_drift_from_a_manual_login(
    enrolled: AccountStore, config_path: Path
):
    # The user ran `claude /login` by hand, so the config no longer matches
    # what was recorded when 'personal' was adopted.
    ClaudeConfig(config_path).write_account(
        oauth_account("moved@example.com", "Moved"), "user-moved"
    )

    enrolled.switch("work")

    personal = enrolled.state.load().accounts["personal"]
    assert personal.email == "moved@example.com"
    assert personal.user_id == "user-moved"


def test_switch_is_blocked_while_a_session_is_running(
    keychain: InMemoryKeychain, config_path: Path, tmp_path: Path
):
    keychain.write(LIVE_SERVICE, credential_payload())
    store = AccountStore(
        keychain=keychain,
        state=StateFile(tmp_path / "state.json"),
        config=ClaudeConfig(config_path),
        session_check=lambda: [4242],
    )
    store.adopt("personal")
    keychain.write(stash_service("work"), credential_payload(access_token="work-token"))
    state = store.state.load()
    state.accounts["work"] = state.accounts["personal"].model_copy(update={"alias": "work"})
    store.state.save(state)

    with pytest.raises(StoreError, match="pid 4242"):
        store.switch("work")

    store.switch("work", force=True)
    assert store.state.load().current_alias == "work"


# --- import ---------------------------------------------------------------


def test_import_moves_a_profile_out_of_its_own_slot(
    store: AccountStore, keychain: InMemoryKeychain, tmp_path: Path
):
    profile = tmp_path / "work-profile"
    profile.mkdir()
    (profile / ".claude.json").write_text(
        json.dumps(
            {"userID": "user-work", "oauthAccount": oauth_account("work@example.com", "Work")}
        )
    )
    source = keychain_service_for_config_dir(str(profile))
    keychain.write(source, credential_payload(access_token="work-token"))
    keychain.write(LIVE_SERVICE, credential_payload(access_token="personal-token"))
    store.adopt("personal")

    record = store.import_profile("work", str(profile))

    assert record.email == "work@example.com"
    assert record.organization_name == "Work"
    assert record.user_id == "user-work"
    assert keychain.items()[stash_service("work")] == credential_payload(access_token="work-token")
    assert source not in keychain.items()
    # The live account is untouched by an import.
    assert keychain.items()[LIVE_SERVICE] == credential_payload(access_token="personal-token")


def test_import_rejects_the_default_profile_whose_credentials_are_already_live(
    store: AccountStore,
):
    with pytest.raises(StoreError, match="already live"):
        store.import_profile("work", None)  # type: ignore[arg-type]


def test_import_rejects_an_alias_already_in_use(enrolled: AccountStore, tmp_path: Path):
    with pytest.raises(StoreError, match="already enrolled"):
        enrolled.import_profile("work", str(tmp_path / "somewhere"))


def test_importing_a_logged_out_profile_says_so(store: AccountStore, tmp_path: Path):
    with pytest.raises(StoreError, match="that profile is logged out"):
        store.import_profile("work", str(tmp_path / "empty-profile"))


def test_import_is_blocked_while_a_session_is_running(
    keychain: InMemoryKeychain, config_path: Path, tmp_path: Path
):
    store = AccountStore(
        keychain=keychain,
        state=StateFile(tmp_path / "state.json"),
        config=ClaudeConfig(config_path),
        session_check=lambda: [99],
    )
    with pytest.raises(StoreError, match="pid 99"):
        store.import_profile("work", str(tmp_path / "profile"))


def test_import_falls_back_to_the_alias_when_the_profile_has_no_identity(
    store: AccountStore, keychain: InMemoryKeychain, tmp_path: Path
):
    profile = tmp_path / "bare-profile"
    source = keychain_service_for_config_dir(str(profile))
    keychain.write(source, credential_payload())

    record = store.import_profile("work", str(profile))

    assert record.email == "work"
    assert record.organization_name is None


# --- export ---------------------------------------------------------------


def test_export_copies_without_disturbing_the_keychain(
    enrolled: AccountStore, keychain: InMemoryKeychain, tmp_path: Path
):
    before = keychain.items()
    destination = CredentialsFile(tmp_path / ".credentials.json")

    result = enrolled.export_live(destination)

    assert destination.path.read_text() == credential_payload(access_token="personal-token")
    assert keychain.items() == before
    assert result.alias == "personal"
    assert result.has_refresh_token is True
    assert result.access_token_expired is False
    assert result.subscription_type == "max"


def test_the_export_summary_carries_no_token(enrolled: AccountStore, tmp_path: Path):
    result = enrolled.export_live(CredentialsFile(tmp_path / ".credentials.json"))
    assert "personal-token" not in result.model_dump_json()


def test_export_reports_a_payload_with_no_refresh_token(
    store: AccountStore, keychain: InMemoryKeychain, tmp_path: Path
):
    keychain.write(LIVE_SERVICE, credential_payload(refresh_token=None))
    store.adopt("personal")

    result = store.export_live(CredentialsFile(tmp_path / ".credentials.json"))

    assert result.has_refresh_token is False


def test_export_reports_an_already_expired_access_token(
    store: AccountStore, keychain: InMemoryKeychain, tmp_path: Path
):
    keychain.write(LIVE_SERVICE, credential_payload(expires_at=1))
    store.adopt("personal")

    result = store.export_live(CredentialsFile(tmp_path / ".credentials.json"))

    assert result.access_token_expired is True


def test_export_refuses_when_nothing_is_live(store: AccountStore, tmp_path: Path):
    with pytest.raises(StoreError, match="no live credentials to export"):
        store.export_live(CredentialsFile(tmp_path / ".credentials.json"))


def test_export_refuses_to_write_an_unrecognisable_payload(
    store: AccountStore, keychain: InMemoryKeychain, tmp_path: Path
):
    keychain.write(LIVE_SERVICE, "not a credential blob")
    destination = tmp_path / ".credentials.json"

    with pytest.raises(StoreError, match="not a recognisable credential blob"):
        store.export_live(CredentialsFile(destination))

    assert not destination.exists()


def test_export_will_not_clobber_an_existing_file_by_default(
    enrolled: AccountStore, tmp_path: Path
):
    destination = tmp_path / ".credentials.json"
    destination.write_text("existing")

    with pytest.raises(StoreError, match="pass --overwrite"):
        enrolled.export_live(CredentialsFile(destination))

    assert destination.read_text() == "existing"
    enrolled.export_live(CredentialsFile(destination), overwrite=True)
    assert destination.read_text() != "existing"


# --- stash and restore ----------------------------------------------------


def test_stash_live_empties_the_live_slot(enrolled: AccountStore, keychain: InMemoryKeychain):
    alias = enrolled.stash_live()

    assert alias == "personal"
    assert LIVE_SERVICE not in keychain.items()
    assert keychain.items()[stash_service("personal")] == credential_payload(
        access_token="personal-token"
    )
    assert enrolled.state.load().current_alias is None


def test_stashing_with_nothing_logged_in_reports_nothing_parked(store: AccountStore):
    assert store.stash_live() is None


def test_stashing_unattributable_credentials_is_refused(
    store: AccountStore, keychain: InMemoryKeychain
):
    keychain.write(LIVE_SERVICE, credential_payload())
    with pytest.raises(StoreError, match="unrecognised account"):
        store.stash_live()


def test_restore_undoes_a_stash(
    enrolled: AccountStore, keychain: InMemoryKeychain, config_path: Path
):
    enrolled.stash_live()
    enrolled.restore_live("personal")

    assert keychain.items()[LIVE_SERVICE] == credential_payload(access_token="personal-token")
    assert stash_service("personal") not in keychain.items()
    assert enrolled.state.load().current_alias == "personal"
    assert json.loads(config_path.read_text())["oauthAccount"]["emailAddress"] == (
        "personal@example.com"
    )


def test_restoring_an_account_with_no_stash_is_refused(enrolled: AccountStore):
    with pytest.raises(StoreError, match="no stored credentials to restore"):
        enrolled.restore_live("nobody")


# --- remove and list ------------------------------------------------------


def test_remove_forgets_the_alias_and_deletes_its_credentials(
    enrolled: AccountStore, keychain: InMemoryKeychain
):
    enrolled.remove("work")

    assert stash_service("work") not in keychain.items()
    assert "work" not in enrolled.state.load().accounts


def test_remove_rejects_an_unknown_alias(enrolled: AccountStore):
    with pytest.raises(StoreError, match="unknown account"):
        enrolled.remove("nobody")


def test_the_live_account_cannot_be_removed(enrolled: AccountStore, keychain: InMemoryKeychain):
    with pytest.raises(StoreError, match="currently live"):
        enrolled.remove("personal")

    assert keychain.items()[LIVE_SERVICE] is not None


def test_list_reports_which_accounts_still_have_credentials(
    enrolled: AccountStore, keychain: InMemoryKeychain
):
    state, available = enrolled.list_accounts()

    assert state.current_alias == "personal"
    assert available == {"personal": True, "work": True}

    keychain.delete(stash_service("work"))
    _, available = enrolled.list_accounts()
    assert available["work"] is False


def test_list_on_an_empty_store_reports_nothing(store: AccountStore):
    state, available = store.list_accounts()
    assert state.accounts == {}
    assert available == {}


def test_the_default_store_is_wired_to_the_platform_backend_and_config():
    from claude_switch.keychain import default_backend

    store = AccountStore.default()

    assert type(store.keychain) is type(default_backend())
    assert store.config.path.name == ".claude.json"
    assert store.state.path == default_state_path()


# --- a broken .claude.json is found before anything moves -----------------


def test_a_logged_out_switch_with_a_broken_config_moves_nothing(
    enrolled: AccountStore, keychain: InMemoryKeychain
):
    enrolled.stash_live()
    before = keychain.items()
    enrolled.config.path.write_text("{broken")

    with pytest.raises(ConfigError):
        enrolled.switch("work")

    assert keychain.items() == before
    assert LIVE_SERVICE not in keychain.items()
    assert enrolled.state.load().current_alias is None


def test_a_restore_with_a_broken_config_moves_nothing(
    enrolled: AccountStore, keychain: InMemoryKeychain
):
    enrolled.stash_live()
    before = keychain.items()
    enrolled.config.path.write_text("[]")

    with pytest.raises(ConfigError):
        enrolled.restore_live("personal")

    assert keychain.items() == before


def test_a_logged_out_switch_with_a_valid_config_still_goes_through(
    enrolled: AccountStore, keychain: InMemoryKeychain
):
    enrolled.stash_live()
    enrolled.switch("work")
    assert keychain.items()[LIVE_SERVICE] == credential_payload(access_token="work-token")
    assert sorted(live_families(keychain)) == ["personal-token", "work-token"]
    assert enrolled.state.load().current_alias == "work"
