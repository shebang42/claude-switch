"""Data models for credentials and switch state.

Credential payloads are moved between keychain slots verbatim as raw strings;
these models exist only to inspect and validate them, never to re-serialise a
payload that will be written back. Round-tripping through a model risks
dropping fields that a future Claude Code release adds.
"""

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class OAuthCredentials(BaseModel):
    """The ``claudeAiOauth`` object Claude Code stores in the keychain."""

    model_config = ConfigDict(populate_by_name=True, extra="allow")

    access_token: str = Field(alias="accessToken", min_length=1)
    refresh_token: str | None = Field(default=None, alias="refreshToken")
    expires_at: int | None = Field(default=None, alias="expiresAt")
    scopes: list[str] = Field(default_factory=list)
    subscription_type: str | None = Field(default=None, alias="subscriptionType")
    rate_limit_tier: str | None = Field(default=None, alias="rateLimitTier")

    def is_expired(self, now_ms: int | None = None) -> bool:
        """Whether the access token has passed its expiry.

        Args:
            now_ms: Current time in milliseconds since the epoch. Defaults to now.

        Returns:
            False when no expiry is recorded, since such tokens cannot be
            judged locally.
        """
        if self.expires_at is None:
            return False
        current = now_ms if now_ms is not None else int(datetime.now(UTC).timestamp() * 1000)
        return current >= self.expires_at

    def expires_at_datetime(self) -> datetime | None:
        """The expiry as an aware datetime, or None when not recorded."""
        if self.expires_at is None:
            return None
        return datetime.fromtimestamp(self.expires_at / 1000, tz=UTC)


class CredentialBlob(BaseModel):
    """Top-level wrapper of the keychain payload."""

    model_config = ConfigDict(populate_by_name=True, extra="allow")

    claude_ai_oauth: OAuthCredentials = Field(alias="claudeAiOauth")


class AccountRecord(BaseModel):
    """Non-secret metadata about an enrolled account.

    Credentials live in the keychain, never here. This record only carries what
    is needed to restore ``~/.claude.json`` when the account becomes live.
    """

    alias: str
    email: str
    organization_name: str | None = None
    subscription_type: str | None = None
    oauth_account: dict[str, Any] = Field(default_factory=dict)
    user_id: str | None = None
    added_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class ExportedCredentials(BaseModel):
    """What an export wrote, for reporting back to the user.

    Deliberately holds no token. The secret's only copies are the keychain
    entry and the file that was just written, which is already one too many.
    """

    path: Path
    alias: str | None = None
    subscription_type: str | None = None
    expires_at: datetime | None = None
    access_token_expired: bool = False
    has_refresh_token: bool = False


class SwitchState(BaseModel):
    """Which account is live, and what else is enrolled."""

    current_alias: str | None = None
    accounts: dict[str, AccountRecord] = Field(default_factory=dict)
