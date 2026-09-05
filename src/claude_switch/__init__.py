"""Switch between Claude Code subscription accounts.

Credentials are moved between macOS keychain slots rather than re-obtained,
so switching costs no browser login and never consumes a single-use refresh
token.
"""

from claude_switch.models import AccountRecord, CredentialBlob, OAuthCredentials, SwitchState
from claude_switch.store import AccountStore, StoreError

__all__ = [
    "AccountRecord",
    "AccountStore",
    "CredentialBlob",
    "OAuthCredentials",
    "StoreError",
    "SwitchState",
]
