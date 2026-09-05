"""Credential model parsing and expiry logic."""

import json
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from claude_switch.models import AccountRecord, CredentialBlob, OAuthCredentials, SwitchState
from tests.factories import credential_payload


def test_parses_claude_code_camel_case_payload():
    blob = CredentialBlob.model_validate_json(credential_payload())
    creds = blob.claude_ai_oauth
    assert creds.access_token == "fake-access-token"
    assert creds.refresh_token == "fake-refresh-token"
    assert creds.subscription_type == "max"
    assert creds.scopes == ["user:inference", "user:profile"]


def test_keeps_unknown_fields_so_new_releases_do_not_break_parsing():
    payload = json.loads(credential_payload())
    payload["claudeAiOauth"]["somethingNew"] = "value"
    payload["topLevelNovelty"] = 1
    blob = CredentialBlob.model_validate(payload)
    assert blob.claude_ai_oauth.access_token == "fake-access-token"


def test_rejects_a_blob_with_no_access_token():
    with pytest.raises(ValidationError):
        CredentialBlob.model_validate({"claudeAiOauth": {"accessToken": ""}})


def test_rejects_a_payload_that_is_not_a_credential_blob():
    with pytest.raises(ValidationError):
        CredentialBlob.model_validate_json('{"unrelated": true}')


@pytest.mark.parametrize(
    ("expires_at", "now_ms", "expected"),
    [
        (1000, 999, False),
        (1000, 1000, True),
        (1000, 1001, True),
    ],
)
def test_expiry_boundary_is_inclusive(expires_at, now_ms, expected):
    creds = OAuthCredentials(accessToken="t", expiresAt=expires_at)
    assert creds.is_expired(now_ms) is expected


def test_a_token_with_no_recorded_expiry_is_never_judged_expired():
    creds = OAuthCredentials(accessToken="t", expiresAt=None)
    assert creds.is_expired() is False
    assert creds.expires_at_datetime() is None


def test_expiry_converts_from_milliseconds_to_an_aware_datetime():
    creds = OAuthCredentials(accessToken="t", expiresAt=1_700_000_000_000)
    moment = creds.expires_at_datetime()
    assert moment == datetime.fromtimestamp(1_700_000_000, tz=UTC)
    assert moment.tzinfo is not None


def test_account_record_defaults_carry_no_secret():
    record = AccountRecord(alias="personal", email="personal@example.com")
    assert "token" not in record.model_dump_json().lower()
    assert record.oauth_account == {}


def test_empty_switch_state_has_no_live_account():
    state = SwitchState()
    assert state.current_alias is None
    assert state.accounts == {}
