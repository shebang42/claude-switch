"""The file-based credential backend used where there is no macOS keychain.

Claude Code on Linux keeps its credentials in ``~/.claude/.credentials.json``.
FileKeychain treats that file as the live slot and keeps stashed accounts in
owner-only files of their own. Every test runs against ``tmp_path``.
"""

import json
import random
import stat
from pathlib import Path

import pytest

from claude_switch.config import ClaudeConfig
from claude_switch.keychain import (
    LIVE_SERVICE,
    FileKeychain,
    KeychainError,
    MacOsKeychain,
    default_backend,
    stash_service,
)
from claude_switch.state import StateFile, default_state_path
from claude_switch.store import AccountStore, StoreError
from tests.factories import credential_payload, oauth_account


@pytest.fixture
def live_path(tmp_path: Path) -> Path:
    return tmp_path / "home" / ".claude" / ".credentials.json"


@pytest.fixture
def stash_dir(tmp_path: Path) -> Path:
    return tmp_path / "home" / ".config" / "claude-switch" / "stash"


@pytest.fixture
def backend(live_path: Path, stash_dir: Path) -> FileKeychain:
    return FileKeychain(live_path=live_path, stash_dir=stash_dir)


# --- slot layout ----------------------------------------------------------


def test_the_live_slot_is_the_file_claude_code_reads(backend: FileKeychain, live_path: Path):
    backend.write(LIVE_SERVICE, "payload")
    assert live_path.read_text() == "payload"


def test_the_default_live_slot_is_the_standard_profiles_credentials_file():
    assert FileKeychain().live_path == Path.home() / ".claude" / ".credentials.json"


def test_the_default_stash_sits_beside_the_state_file():
    stash = FileKeychain().stash_dir
    assert stash == Path.home() / ".config" / "claude-switch" / "stash"
    assert stash.parent == default_state_path().parent


def test_a_stash_slot_is_a_file_of_its_own(backend: FileKeychain, stash_dir: Path):
    backend.write(stash_service("work"), "payload")
    assert (stash_dir / "work.json").read_text() == "payload"


def test_an_unknown_service_is_refused(backend: FileKeychain):
    with pytest.raises(KeychainError, match="unknown credential slot"):
        backend.read("Claude Code-credentials-1234abcd")


# --- read / write / delete -------------------------------------------------


def test_a_missing_slot_reads_as_none(backend: FileKeychain):
    assert backend.read(LIVE_SERVICE) is None
    assert backend.read(stash_service("work")) is None


def test_an_empty_slot_reads_as_none(backend: FileKeychain, live_path: Path):
    live_path.parent.mkdir(parents=True)
    live_path.write_text("  \n")
    assert backend.read(LIVE_SERVICE) is None


def test_a_payload_round_trips_verbatim(backend: FileKeychain):
    payload = credential_payload() + "\n"
    backend.write(stash_service("work"), payload)
    assert backend.read(stash_service("work")) == payload


def test_writes_are_owner_only(backend: FileKeychain, live_path: Path, stash_dir: Path):
    backend.write(LIVE_SERVICE, "payload")
    backend.write(stash_service("work"), "payload")

    assert stat.S_IMODE(live_path.stat().st_mode) == 0o600
    assert stat.S_IMODE((stash_dir / "work.json").stat().st_mode) == 0o600
    assert stat.S_IMODE(stash_dir.stat().st_mode) == 0o700


def test_a_write_replaces_the_previous_payload(backend: FileKeychain):
    backend.write(LIVE_SERVICE, "old")
    backend.write(LIVE_SERVICE, "new")
    assert backend.read(LIVE_SERVICE) == "new"


def test_writing_an_empty_payload_is_refused_before_touching_disk(
    backend: FileKeychain, live_path: Path
):
    with pytest.raises(KeychainError, match="refusing to write an empty payload"):
        backend.write(LIVE_SERVICE, "")
    assert not live_path.exists()


def test_delete_reports_whether_a_slot_was_actually_removed(backend: FileKeychain, live_path: Path):
    backend.write(LIVE_SERVICE, "payload")
    assert backend.delete(LIVE_SERVICE) is True
    assert not live_path.exists()
    assert backend.delete(LIVE_SERVICE) is False


def test_an_existing_stash_dir_is_tightened_to_owner_only(backend: FileKeychain, stash_dir: Path):
    stash_dir.mkdir(parents=True, mode=0o755)
    stash_dir.chmod(0o755)
    backend.write(stash_service("work"), "payload")
    assert stat.S_IMODE(stash_dir.stat().st_mode) == 0o700


def test_a_read_only_stash_dir_is_not_made_writable(backend: FileKeychain, stash_dir: Path):
    stash_dir.mkdir(parents=True)
    stash_dir.chmod(0o500)
    try:
        with pytest.raises(KeychainError, match="failed to write"):
            backend.write(stash_service("work"), "payload")
        assert stat.S_IMODE(stash_dir.stat().st_mode) == 0o500
    finally:
        stash_dir.chmod(0o700)


def test_a_failed_write_raises_a_keychain_error(backend: FileKeychain, live_path: Path):
    live_path.parent.parent.mkdir(parents=True)
    live_path.parent.write_text("a file where the directory should be")
    with pytest.raises(KeychainError, match="failed to write"):
        backend.write(LIVE_SERVICE, "payload")


def test_a_failed_stash_dir_creation_raises_a_keychain_error(
    backend: FileKeychain, stash_dir: Path
):
    stash_dir.parent.mkdir(parents=True)
    stash_dir.write_text("a file where the directory should be")
    with pytest.raises(KeychainError, match="failed to write"):
        backend.write(stash_service("work"), "payload")


def test_a_failed_delete_raises_rather_than_reporting_nothing_removed(
    backend: FileKeychain, live_path: Path
):
    live_path.mkdir(parents=True)
    with pytest.raises(KeychainError, match="failed to delete"):
        backend.delete(LIVE_SERVICE)


def test_an_unreadable_slot_raises_rather_than_reading_as_logged_out(
    backend: FileKeychain, live_path: Path
):
    # Reading "absent" here would let a switch overwrite the live account.
    live_path.mkdir(parents=True)
    with pytest.raises(KeychainError, match="cannot read"):
        backend.read(LIVE_SERVICE)


# --- alias to file name ----------------------------------------------------


@pytest.mark.parametrize(
    "alias",
    ["../../etc/passwd", "..", ".", "a/b", "/abs", "", "with space", "caf\u00e9", "nul\x00x"],
)
def test_hostile_or_odd_aliases_stay_inside_the_stash(
    backend: FileKeychain, stash_dir: Path, alias: str
):
    backend.write(stash_service(alias), f"payload-{alias!r}")

    assert backend.read(stash_service(alias)) == f"payload-{alias!r}"
    assert [p.parent for p in stash_dir.iterdir()] == [stash_dir]


@pytest.mark.parametrize("alias", ["work", "personal", "my-work_2", "a.b"])
def test_plain_aliases_keep_a_readable_file_name(
    backend: FileKeychain, stash_dir: Path, alias: str
):
    backend.write(stash_service(alias), "payload")
    assert (stash_dir / f"{alias}.json").exists()


def test_distinct_aliases_never_share_a_file(backend: FileKeychain, stash_dir: Path):
    rng = random.Random(42)  # noqa: S311 - reproducible test data, not a secret
    alphabet = "ab./%_-~ \\:\x00\u00e9"
    aliases = {"".join(rng.choices(alphabet, k=rng.randint(0, 8))) for _ in range(2000)}

    paths = {backend.path_for(stash_service(alias)) for alias in aliases}

    assert len(paths) == len(aliases)
    assert all(path.parent == stash_dir for path in paths)


# --- CLAUDE_CONFIG_DIR profiles ------------------------------------------


def test_a_profile_slot_is_the_credentials_file_inside_its_config_dir(
    backend: FileKeychain, tmp_path: Path
):
    profile = tmp_path / "work-profile"
    service = backend.profile_service(str(profile))
    assert backend.path_for(service) == profile / ".credentials.json"


def test_a_profile_given_with_a_tilde_is_expanded(backend: FileKeychain):
    service = backend.profile_service("~/.claude-work")
    assert backend.path_for(service) == Path.home() / ".claude-work" / ".credentials.json"


@pytest.mark.parametrize("spelling", ["{d}", "{d}/", "{d}/../.claude"])
def test_the_default_profile_maps_to_the_live_slot_however_it_is_spelled(
    backend: FileKeychain, live_path: Path, spelling: str
):
    assert backend.profile_service(spelling.format(d=live_path.parent)) == LIVE_SERVICE


def test_an_unset_config_dir_maps_to_the_live_slot(backend: FileKeychain):
    assert backend.profile_service(None) == LIVE_SERVICE


# --- platform choice -------------------------------------------------------


def test_macos_uses_the_login_keychain(monkeypatch):
    monkeypatch.setattr("sys.platform", "darwin")
    assert isinstance(default_backend(), MacOsKeychain)


@pytest.mark.parametrize("platform", ["linux", "win32"])
def test_other_platforms_use_the_credentials_file(monkeypatch, platform: str):
    monkeypatch.setattr("sys.platform", platform)
    assert isinstance(default_backend(), FileKeychain)


# --- the store on top of files ---------------------------------------------


@pytest.fixture
def file_store(backend: FileKeychain, tmp_path: Path) -> AccountStore:
    config_path = tmp_path / "home" / ".claude.json"
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text(json.dumps({"userID": "u-p", "oauthAccount": oauth_account()}))
    return AccountStore(
        keychain=backend,
        state=StateFile(tmp_path / "state.json"),
        config=ClaudeConfig(config_path),
        session_check=lambda: [],
    )


def _tokens(*paths: Path) -> list[str]:
    return [json.loads(p.read_text())["claudeAiOauth"]["accessToken"] for p in paths]


def test_adopt_add_and_switch_move_files_without_duplicating(
    file_store: AccountStore, live_path: Path, stash_dir: Path
):
    live_path.parent.mkdir(parents=True)
    live_path.write_text(credential_payload(access_token="personal-token"))
    file_store.adopt("personal")

    # What 'add work' does around the browser login.
    assert file_store.stash_live() == "personal"
    assert not live_path.exists()
    live_path.write_text(credential_payload(access_token="work-token"))
    file_store.adopt("work")

    file_store.switch("personal")

    assert _tokens(live_path) == ["personal-token"]
    assert sorted(p.name for p in stash_dir.iterdir()) == ["work.json"]
    assert _tokens(stash_dir / "work.json") == ["work-token"]


def test_import_moves_a_profiles_credentials_file_into_the_stash(
    file_store: AccountStore, live_path: Path, stash_dir: Path, tmp_path: Path
):
    profile = tmp_path / "home" / ".claude-work"
    profile.mkdir(parents=True)
    (profile / ".credentials.json").write_text(credential_payload(access_token="work-token"))
    (profile / ".claude.json").write_text(
        json.dumps({"oauthAccount": oauth_account("work@example.com", "Work")})
    )

    record = file_store.import_profile("work", str(profile))

    assert record.email == "work@example.com"
    assert not (profile / ".credentials.json").exists()
    assert _tokens(stash_dir / "work.json") == ["work-token"]
    assert not live_path.exists()


def test_importing_the_default_profile_is_refused(file_store: AccountStore, live_path: Path):
    with pytest.raises(StoreError, match="already live"):
        file_store.import_profile("work", str(live_path.parent))


def test_a_switch_with_an_unreadable_live_slot_leaves_everything_in_place(
    file_store: AccountStore, backend: FileKeychain, live_path: Path, stash_dir: Path
):
    live_path.parent.mkdir(parents=True)
    live_path.write_text(credential_payload(access_token="personal-token"))
    file_store.adopt("personal")
    backend.write(stash_service("work"), credential_payload(access_token="work-token"))
    state = file_store.state.load()
    state.accounts["work"] = state.accounts["personal"].model_copy(update={"alias": "work"})
    file_store.state.save(state)
    live_path.chmod(0o000)

    try:
        with pytest.raises(KeychainError):
            file_store.switch("work")
    finally:
        live_path.chmod(0o600)

    assert _tokens(live_path) == ["personal-token"]
    assert _tokens(stash_dir / "work.json") == ["work-token"]
