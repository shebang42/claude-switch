"""Shared fixtures.

Every fixture builds a store wired to in-memory or tmp_path backends, so no
test touches the real login keychain or the user's own .claude.json.
"""

import json
from pathlib import Path

import pytest

from claude_switch.config import ClaudeConfig
from claude_switch.keychain import InMemoryKeychain
from claude_switch.state import StateFile
from claude_switch.store import AccountStore
from tests.factories import oauth_account


@pytest.fixture
def keychain() -> InMemoryKeychain:
    return InMemoryKeychain()


@pytest.fixture
def config_path(tmp_path: Path) -> Path:
    path = tmp_path / ".claude.json"
    path.write_text(
        json.dumps(
            {
                "userID": "user-personal",
                "oauthAccount": oauth_account(),
                "projects": {"/some/project": {"hasTrustDialogAccepted": True}},
            }
        )
    )
    return path


@pytest.fixture
def state_path(tmp_path: Path) -> Path:
    return tmp_path / "state.json"


@pytest.fixture
def store(keychain: InMemoryKeychain, config_path: Path, state_path: Path) -> AccountStore:
    """A store with no running sessions and nothing enrolled."""
    return AccountStore(
        keychain=keychain,
        state=StateFile(state_path),
        config=ClaudeConfig(config_path),
        session_check=lambda: [],
    )
