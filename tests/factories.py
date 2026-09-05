"""Builders for the payloads Claude Code actually writes."""

import json


def credential_payload(
    access_token: str = "fake-access-token",
    refresh_token: str | None = "fake-refresh-token",
    expires_at: int | None = 4102444800000,
    subscription_type: str | None = "max",
) -> str:
    """Build a credential blob exactly as Claude Code stores it."""
    oauth: dict[str, object] = {
        "accessToken": access_token,
        "expiresAt": expires_at,
        "scopes": ["user:inference", "user:profile"],
    }
    if refresh_token is not None:
        oauth["refreshToken"] = refresh_token
    if subscription_type is not None:
        oauth["subscriptionType"] = subscription_type
    return json.dumps({"claudeAiOauth": oauth})


def oauth_account(
    email: str = "personal@example.com", org: str | None = "Personal"
) -> dict[str, object]:
    """Build an oauthAccount object as it appears in .claude.json."""
    account: dict[str, object] = {"emailAddress": email, "accountUuid": f"uuid-{email}"}
    if org is not None:
        account["organizationName"] = org
    return account
