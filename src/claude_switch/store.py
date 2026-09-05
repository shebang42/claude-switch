"""Move-based account switching.

The governing constraint, established by testing against the live service:
Claude Code refresh tokens are single-use, and exchanging one revokes the
entire token family server-side, including an access token that has not yet
expired. A copied credential family is therefore not a backup; it is a
landmine that dies the moment the other copy refreshes.

Every operation here consequently MOVES credentials between keychain slots and
never duplicates them, and nothing in this module ever contacts the token
endpoint. The live slot is the one Claude Code reads; every other enrolled
account sits in its own stash slot.
"""

import hashlib
import unicodedata
from collections.abc import Callable
from pathlib import Path

from claude_switch.config import ClaudeConfig
from claude_switch.credsfile import CredentialsFile
from claude_switch.keychain import KeychainBackend, MacOsKeychain
from claude_switch.models import (
    AccountRecord,
    CredentialBlob,
    ExportedCredentials,
    SwitchState,
)
from claude_switch.process import running_sessions
from claude_switch.state import StateFile, default_state_path

# The service name Claude Code reads when CLAUDE_CONFIG_DIR is unset.
LIVE_SERVICE = "Claude Code-credentials"

_STASH_PREFIX = "claude-switch:"


class StoreError(RuntimeError):
    """Raised when an operation would be unsafe or is not possible."""


def stash_service(alias: str) -> str:
    """Keychain service name holding the credentials of a non-live account."""
    return f"{_STASH_PREFIX}{alias}"


def keychain_service_for_config_dir(config_dir: str | None) -> str:
    """Keychain service name Claude Code uses for a given CLAUDE_CONFIG_DIR.

    Mirrors ``getMacOsKeychainStorageServiceName``: the suffix is the first
    eight hex characters of the SHA-256 of the environment variable's raw,
    NFC-normalised string, and is omitted entirely when the variable is unset.
    The hash covers the literal value, so "~/.claude-temp" and
    "/Users/you/.claude-temp" do not resolve to the same entry.

    Args:
        config_dir: The ``CLAUDE_CONFIG_DIR`` value, or None when unset.
    """
    if config_dir is None:
        return LIVE_SERVICE
    normalised = unicodedata.normalize("NFC", config_dir)
    digest = hashlib.sha256(normalised.encode("utf-8")).hexdigest()[:8]
    return f"{LIVE_SERVICE}-{digest}"


class AccountStore:
    """Enrolled accounts and the credential slot each one occupies."""

    def __init__(
        self,
        keychain: KeychainBackend,
        state: StateFile,
        config: ClaudeConfig,
        session_check: Callable[[], list[int]] = running_sessions,
    ) -> None:
        """Wire a store to its backends.

        Args:
            keychain: Backend holding credential payloads.
            state: Persistence for the account registry.
            config: The Claude Code global config to keep in step.
            session_check: Returns PIDs of running sessions; injected for testing.
        """
        self.keychain = keychain
        self.state = state
        self.config = config
        self._session_check = session_check

    @classmethod
    def default(cls) -> "AccountStore":
        """Build a store wired to the real keychain and the user's config."""
        return cls(
            keychain=MacOsKeychain(),
            state=StateFile(default_state_path()),
            config=ClaudeConfig(Path.home() / ".claude.json"),
        )

    def live_credentials(self) -> str | None:
        """Raw payload currently in the live slot, or None when logged out."""
        return self.keychain.read(LIVE_SERVICE)

    def parse(self, payload: str) -> CredentialBlob | None:
        """Parse a payload for display, returning None when unrecognisable."""
        try:
            return CredentialBlob.model_validate_json(payload)
        except ValueError:
            return None

    def adopt(self, alias: str) -> AccountRecord:
        """Record the currently live credentials as belonging to ``alias``.

        Moves nothing. Used for first-time enrolment and to recover from drift
        after a manual ``claude /login``.

        Raises:
            StoreError: When nothing is logged in, or the alias is taken.
        """
        if self.live_credentials() is None:
            raise StoreError("no live credentials to adopt; run 'claude auth login' first")
        state = self.state.load()
        if alias in state.accounts:
            raise StoreError(f"alias '{alias}' is already enrolled")
        record = self._record_from_config(alias)
        state.accounts[alias] = record
        state.current_alias = alias
        self.state.save(state)
        return record

    def switch(self, alias: str, force: bool = False) -> None:
        """Make ``alias`` the live account, stashing whichever account it displaces.

        Args:
            alias: The account to make live.
            force: Skip the running-session guard.

        Raises:
            StoreError: When the switch would be unsafe or is not possible.
        """
        if not force:
            self._guard_no_running_sessions()

        state = self.state.load()
        if alias not in state.accounts:
            raise StoreError(f"unknown account '{alias}'")
        if state.current_alias == alias and self.live_credentials() is not None:
            return

        # Read the incoming payload before disturbing anything, so a missing
        # stash cannot leave the live account duplicated across two slots.
        incoming = self.keychain.read(stash_service(alias))
        if incoming is None:
            raise StoreError(
                f"no stored credentials for '{alias}'; re-enrol it with 'claude-switch add {alias}'"
            )

        outgoing = self.live_credentials()
        if outgoing is not None:
            if state.current_alias is None:
                raise StoreError(
                    "the live credentials belong to an unrecognised account; "
                    "run 'claude-switch adopt <alias>' to label them before switching"
                )
            # Capture any identity drift (a manual /login) before stashing.
            state.accounts[state.current_alias] = self._record_from_config(
                state.current_alias, fallback=state.accounts[state.current_alias]
            )
            self.keychain.write(stash_service(state.current_alias), outgoing)

        self.keychain.write(LIVE_SERVICE, incoming)
        self.keychain.delete(stash_service(alias))

        target = state.accounts[alias]
        if target.oauth_account:
            self.config.write_account(target.oauth_account, target.user_id)

        state.current_alias = alias
        self.state.save(state)

    def import_profile(self, alias: str, config_dir: str, force: bool = False) -> AccountRecord:
        """Enrol the account belonging to an existing ``CLAUDE_CONFIG_DIR`` profile.

        Moves that profile's credentials out of its own keychain slot and into
        ``alias``'s stash, taking the account identity from the profile's own
        ``.claude.json``. Costs no browser login. The live slot is untouched.

        Any Claude Code session running against ``config_dir`` loses its
        credentials, since it reads the slot being emptied.

        Args:
            alias: Name to enrol the account under.
            config_dir: The profile's ``CLAUDE_CONFIG_DIR`` value, verbatim.
            force: Skip the running-session guard.

        Raises:
            StoreError: When the alias is taken, the profile is the live one,
                or the profile has no stored credentials.
        """
        if not force:
            self._guard_no_running_sessions()
        state = self.state.load()
        if alias in state.accounts:
            raise StoreError(f"alias '{alias}' is already enrolled")

        source = keychain_service_for_config_dir(config_dir)
        if source == LIVE_SERVICE:
            raise StoreError(
                f"'{config_dir}' is the default profile, whose credentials are already live; "
                f"label them with 'claude-switch adopt {alias}' instead"
            )
        payload = self.keychain.read(source)
        if payload is None:
            raise StoreError(
                f"no credentials stored for '{config_dir}' (keychain entry '{source}'); "
                f"that profile is logged out, so enrol it with 'claude-switch add {alias}'"
            )

        source_config = ClaudeConfig(Path(config_dir).expanduser() / ".claude.json")
        oauth_account = source_config.read_oauth_account() or {}
        organization = oauth_account.get("organizationName")
        subscription = None
        parsed = self.parse(payload)
        if parsed is not None:
            subscription = parsed.claude_ai_oauth.subscription_type
        record = AccountRecord(
            alias=alias,
            email=str(oauth_account.get("emailAddress") or alias),
            organization_name=str(organization) if organization else None,
            subscription_type=subscription,
            oauth_account=oauth_account,
            user_id=source_config.read_user_id(),
        )

        self.keychain.write(stash_service(alias), payload)
        self.keychain.delete(source)
        state.accounts[alias] = record
        self.state.save(state)
        return record

    def export_live(
        self, destination: CredentialsFile, overwrite: bool = False
    ) -> ExportedCredentials:
        """Copy the live credentials into a Claude Code credentials file.

        This is the one operation in this module that duplicates a credential
        family rather than moving it, and it is unsafe for precisely the reason
        the module docstring gives: the file and the keychain then hold the
        same single-use refresh token, so whichever copy is refreshed first
        revokes the other server-side. Nothing here can prevent that; callers
        are expected to say so plainly before invoking it.

        The keychain is left exactly as it was. The live account therefore keeps
        working right up until something spends the token family.

        Args:
            destination: The credentials file to write.
            overwrite: Replace an existing file rather than refusing.

        Returns:
            A summary of what was written, holding no secret.

        Raises:
            StoreError: When nothing is live, the live payload is not a
                credential blob, or the destination exists and ``overwrite``
                is False.
        """
        payload = self.live_credentials()
        if payload is None:
            raise StoreError("no live credentials to export; switch to an account first")
        blob = self.parse(payload)
        if blob is None:
            raise StoreError(
                "the live slot is not a recognisable credential blob; "
                "refusing to write it to a credentials file"
            )
        if destination.exists() and not overwrite:
            raise StoreError(f"{destination.path} already exists; pass --overwrite to replace it")

        destination.write(payload)

        creds = blob.claude_ai_oauth
        return ExportedCredentials(
            path=destination.path,
            alias=self.state.load().current_alias,
            subscription_type=creds.subscription_type,
            expires_at=creds.expires_at_datetime(),
            access_token_expired=creds.is_expired(),
            has_refresh_token=creds.refresh_token is not None,
        )

    def stash_live(self) -> str | None:
        """Move the live credentials out to their owner's stash slot.

        Used before an interactive login, which would otherwise destroy the
        credentials currently in the live slot.

        Returns:
            The alias whose credentials were stashed, or None when nothing was
            logged in.

        Raises:
            StoreError: When the live credentials are not attributable.
        """
        payload = self.live_credentials()
        if payload is None:
            return None
        state = self.state.load()
        if state.current_alias is None:
            raise StoreError(
                "the live credentials belong to an unrecognised account; "
                "run 'claude-switch adopt <alias>' to label them first"
            )
        alias = state.current_alias
        state.accounts[alias] = self._record_from_config(alias, fallback=state.accounts.get(alias))
        self.keychain.write(stash_service(alias), payload)
        self.keychain.delete(LIVE_SERVICE)
        state.current_alias = None
        self.state.save(state)
        return alias

    def restore_live(self, alias: str) -> None:
        """Move ``alias`` back into the live slot, undoing :meth:`stash_live`.

        Raises:
            StoreError: When the alias has no stashed credentials.
        """
        payload = self.keychain.read(stash_service(alias))
        if payload is None:
            raise StoreError(f"no stored credentials to restore for '{alias}'")
        self.keychain.write(LIVE_SERVICE, payload)
        self.keychain.delete(stash_service(alias))
        state = self.state.load()
        state.current_alias = alias
        record = state.accounts.get(alias)
        if record is not None and record.oauth_account:
            self.config.write_account(record.oauth_account, record.user_id)
        self.state.save(state)

    def remove(self, alias: str) -> None:
        """Forget ``alias`` and delete its stashed credentials.

        Raises:
            StoreError: When the alias is unknown or currently live.
        """
        state = self.state.load()
        if alias not in state.accounts:
            raise StoreError(f"unknown account '{alias}'")
        if state.current_alias == alias:
            raise StoreError(
                f"'{alias}' is currently live; switch to another account before removing it"
            )
        self.keychain.delete(stash_service(alias))
        del state.accounts[alias]
        self.state.save(state)

    def list_accounts(self) -> tuple[SwitchState, dict[str, bool]]:
        """Enrolled accounts, plus whether each one's credentials are present.

        Returns:
            The state, and a mapping of alias to credential availability.
        """
        state = self.state.load()
        available = {}
        for alias in state.accounts:
            if alias == state.current_alias:
                available[alias] = self.live_credentials() is not None
            else:
                available[alias] = self.keychain.read(stash_service(alias)) is not None
        return state, available

    def _guard_no_running_sessions(self) -> None:
        pids = self._session_check()
        if pids:
            listed = ", ".join(str(pid) for pid in pids)
            raise StoreError(
                f"Claude Code is running (pid {listed}); a running session can overwrite "
                "swapped-in credentials when it refreshes. Quit it, or pass --force."
            )

    def _record_from_config(
        self, alias: str, fallback: AccountRecord | None = None
    ) -> AccountRecord:
        """Build a record from the identity currently in ``.claude.json``."""
        oauth_account = self.config.read_oauth_account() or (
            fallback.oauth_account if fallback else {}
        )
        user_id = self.config.read_user_id() or (fallback.user_id if fallback else None)
        email = str(oauth_account.get("emailAddress") or (fallback.email if fallback else alias))
        organization = oauth_account.get("organizationName")
        subscription = None
        payload = self.live_credentials()
        if payload is not None:
            blob = self.parse(payload)
            if blob is not None:
                subscription = blob.claude_ai_oauth.subscription_type
        return AccountRecord(
            alias=alias,
            email=email,
            organization_name=str(organization) if organization else None,
            subscription_type=subscription,
            oauth_account=oauth_account,
            user_id=user_id,
            added_at=fallback.added_at
            if fallback
            else AccountRecord(alias=alias, email=email).added_at,
        )
