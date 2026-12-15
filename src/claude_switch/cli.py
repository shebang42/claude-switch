"""Command line interface for claude-switch."""

import subprocess
import sys
from pathlib import Path

import click

from claude_switch.config import ConfigError
from claude_switch.credsfile import CredentialsFile, default_credentials_path
from claude_switch.keychain import KeychainError
from claude_switch.store import AccountStore, StoreError


def _fail(message: str) -> None:
    """Print an error and exit non-zero."""
    click.echo(f"Error: {message}")
    sys.exit(1)


class _ReportingGroup(click.Group):
    """Command group that reports storage failures as an error message.

    A credential slot, the state file, ``~/.claude.json`` or an export
    destination that cannot be read or written (permissions, a full disk), or a
    ``~/.claude.json`` that is not a JSON object, is a condition of the user's
    machine, not a bug, so it exits 1 with ``Error: <reason>`` instead of a
    traceback. Any other exception propagates.
    """

    def invoke(self, ctx: click.Context) -> object:
        """Run the command, turning storage failures into an error message."""
        try:
            return super().invoke(ctx)
        except (KeychainError, ConfigError, OSError) as exc:
            _fail(str(exc))
            return None


@click.group(cls=_ReportingGroup)
@click.pass_context
def cli(ctx: click.Context) -> None:
    """Switch between Claude Code subscription accounts.

    Credentials are moved between credential slots, so switching needs no
    browser login. Enrol each account once with 'add', then use 'switch'.
    """
    if ctx.obj is None:
        ctx.obj = AccountStore.default()


@cli.command("list")
@click.pass_obj
def list_accounts(store: AccountStore) -> None:
    """List enrolled accounts."""
    state, available = store.list_accounts()
    if not state.accounts:
        click.echo("No accounts enrolled. Run 'claude-switch adopt <alias>' to label the")
        click.echo("account you are logged in as, then 'claude-switch add <alias>' for others.")
        return
    width = max(len(alias) for alias in state.accounts)
    for alias, record in sorted(state.accounts.items()):
        marker = "*" if alias == state.current_alias else " "
        location = "live" if alias == state.current_alias else "stashed"
        if not available[alias]:
            location = "MISSING"
        details = record.email
        if record.subscription_type:
            details += f" ({record.subscription_type})"
        click.echo(f"{marker} {alias.ljust(width)}  {details}  [{location}]")


@cli.command()
@click.argument("alias")
@click.pass_obj
def adopt(store: AccountStore, alias: str) -> None:
    """Label the currently logged-in account as ALIAS.

    Use this once for the account you are already signed in as, or to recover
    after a manual 'claude /login'.
    """
    try:
        record = store.adopt(alias)
    except StoreError as exc:
        _fail(str(exc))
        return
    click.echo(f"Adopted '{alias}' as {record.email}.")


@cli.command()
@click.argument("alias")
@click.pass_obj
def add(store: AccountStore, alias: str) -> None:
    """Enrol a new account under ALIAS via a browser login.

    The account currently live is parked first, and restored if the login does
    not complete.
    """
    state = store.state.load()
    if alias in state.accounts:
        _fail(f"alias '{alias}' is already enrolled")
        return
    try:
        parked = store.stash_live()
    except StoreError as exc:
        _fail(str(exc))
        return
    if parked:
        click.echo(f"Parked '{parked}'.")
    click.echo("Starting browser login...")
    result = subprocess.run(["claude", "auth", "login"], check=False)
    if result.returncode != 0 or store.live_credentials() is None:
        click.echo("Login did not complete.")
        if parked:
            store.restore_live(parked)
            click.echo(f"Restored '{parked}'.")
        sys.exit(1)
    try:
        record = store.adopt(alias)
    except StoreError as exc:
        _fail(str(exc))
        return
    click.echo(f"Enrolled '{alias}' as {record.email}.")


@cli.command("import")
@click.argument("alias")
@click.option(
    "--from",
    "config_dir",
    required=True,
    help="The profile's CLAUDE_CONFIG_DIR value, exactly as you set it.",
)
@click.option("--force", is_flag=True, help="Import even while a session is running.")
@click.pass_obj
def import_profile(store: AccountStore, alias: str, config_dir: str, force: bool) -> None:
    """Enrol an existing CLAUDE_CONFIG_DIR profile as ALIAS, without logging in.

    Moves that profile's stored credentials into this tool's keeping. Any
    session running against that profile will lose its credentials.
    """
    try:
        record = store.import_profile(alias, config_dir, force=force)
    except StoreError as exc:
        _fail(str(exc))
        return
    click.echo(f"Imported '{alias}' as {record.email} from {config_dir}.")
    click.echo(f"Switch to it with 'claude-switch switch {alias}'.")


@cli.command()
@click.argument("alias")
@click.option("--force", is_flag=True, help="Switch even while a session is running.")
@click.pass_obj
def switch(store: AccountStore, alias: str, force: bool) -> None:
    """Make ALIAS the live account."""
    try:
        store.switch(alias, force=force)
    except StoreError as exc:
        _fail(str(exc))
        return
    record = store.state.load().accounts[alias]
    click.echo(f"Switched to '{alias}' ({record.email}).")


@cli.command()
@click.option(
    "--to",
    "path",
    type=click.Path(dir_okay=False, path_type=Path),
    default=None,
    help="Destination file. Defaults to Claude Code's own .credentials.json.",
)
@click.option("--overwrite", is_flag=True, help="Replace an existing credentials file.")
@click.option("--yes", is_flag=True, help="Do not prompt for confirmation.")
@click.pass_obj
def export(store: AccountStore, path: Path | None, overwrite: bool, yes: bool) -> None:
    """Write the live credentials to a credentials file.

    Unlike every other command, this COPIES the credential family rather than
    moving it: the file and the keychain end up holding the same single-use
    refresh token, and whichever is spent first revokes the other. Export to
    hand an account to somewhere with no keychain, then stop using one copy.
    """
    destination = CredentialsFile(path or default_credentials_path())
    if not yes:
        click.echo(f"This copies the live refresh token to {destination.path}.")
        click.echo(
            "That file and the keychain will then hold the same single-use token "
            "family, and refreshing either one revokes the other."
        )
        click.confirm("Continue?", abort=True)

    try:
        result = store.export_live(destination, overwrite=overwrite)
    except StoreError as exc:
        _fail(str(exc))
        return

    owner = result.alias or "<unadopted>"
    click.echo(f"Wrote {result.path} (owner-only) for '{owner}'.")
    if not result.has_refresh_token:
        click.echo("No refresh token in the payload: the file dies with its access token.")
    elif result.expires_at is not None:
        stamp = result.expires_at.isoformat(timespec="seconds")
        if result.access_token_expired:
            click.echo(f"Its access token expired at {stamp}, so the next use of either")
            click.echo("copy refreshes the family and revokes the other immediately.")
        else:
            click.echo(f"Its access token is valid until {stamp}. Both copies work")
            click.echo("until one of them refreshes, which revokes the other.")


@cli.command()
@click.pass_obj
def status(store: AccountStore) -> None:
    """Show the live account."""
    state = store.state.load()
    payload = store.live_credentials()
    if payload is None:
        click.echo("Not logged in.")
        return
    alias = state.current_alias or "<unadopted>"
    click.echo(f"Alias:   {alias}")
    if state.current_alias and state.current_alias in state.accounts:
        record = state.accounts[state.current_alias]
        click.echo(f"Account: {record.email}")
        if record.organization_name:
            click.echo(f"Org:     {record.organization_name}")
    blob = store.parse(payload)
    if blob is not None:
        creds = blob.claude_ai_oauth
        if creds.subscription_type:
            click.echo(f"Plan:    {creds.subscription_type}")
        expiry = creds.expires_at_datetime()
        if expiry is not None:
            stamp = expiry.isoformat(timespec="seconds")
            if not creds.is_expired():
                click.echo(f"Token:   valid until {stamp}")
            elif creds.refresh_token:
                # Routine: Claude Code refreshes an hour-old access token itself.
                click.echo(f"Token:   access token expired at {stamp}, refreshes on next use")
            else:
                click.echo(f"Token:   expired at {stamp} with no refresh token, login required")
    click.echo()
    click.echo("Credentials are present but not verified against the server.")
    click.echo("Revoked credentials still read as present; only an API call proves validity.")


@cli.command()
@click.argument("alias")
@click.option("--yes", is_flag=True, help="Do not prompt for confirmation.")
@click.pass_obj
def remove(store: AccountStore, alias: str, yes: bool) -> None:
    """Forget ALIAS and delete its stored credentials."""
    state = store.state.load()
    if alias not in state.accounts:
        _fail(f"unknown account '{alias}'")
        return
    if state.current_alias == alias:
        _fail(f"'{alias}' is currently live; switch to another account before removing it")
        return
    if not yes:
        click.confirm(
            f"Delete stored credentials for '{alias}'? This cannot be undone "
            "and requires a fresh browser login to restore.",
            abort=True,
        )
    try:
        store.remove(alias)
    except StoreError as exc:
        _fail(str(exc))
        return
    click.echo(f"Removed '{alias}'.")


if __name__ == "__main__":
    cli()
