# claude-switch

Switch between Claude Code subscription accounts on macOS and Linux without a
browser login each time.

Claude Code stores one set of OAuth credentials: in the login keychain on
macOS, and in `~/.claude/.credentials.json` on Linux. Signing into a second
account overwrites the first, so going back and forth between, say, a personal
and a work subscription normally means a full `/login` round trip every time.

`claude-switch` keeps each enrolled account in its own slot and moves the
credentials of the account you want into the slot Claude Code reads. No
network call, no browser, no token exchange.

## Why moving, and not copying

Claude Code refresh tokens are single-use, and spending one revokes the whole
token family server-side, including an access token that has not yet expired.
A copied credential set is therefore not a backup. It is a second copy of a
token that dies the moment the other copy refreshes.

Every operation in this tool moves credentials between slots rather than
duplicating them, and nothing in it ever contacts the token endpoint. The one
exception is `export`, which copies by definition and says so before it runs.

## Requirements

- macOS (the tool drives the `security` CLI against the login keychain), or
  Linux (the tool moves owner-only credential files)
- Python 3.13 or newer
- Claude Code installed and on `PATH`

## Install

```sh
uv tool install git+https://github.com/shebang42/claude-switch
```

Or from a local checkout:

```sh
uv tool install .
```

## Quick start

Label the account you are already signed in as:

```sh
claude-switch adopt personal
```

Enrol a second account. Your current account is parked first, and restored if
the login does not complete:

```sh
claude-switch add work
```

From then on:

```sh
claude-switch switch personal
claude-switch list
```

If you already keep a second account in a separate `CLAUDE_CONFIG_DIR`
profile, enrol it without logging in at all:

```sh
claude-switch import work --from ~/.claude-work
```

Pass the `CLAUDE_CONFIG_DIR` value exactly as you set it. On macOS, Claude
Code derives the keychain entry name from a hash of that literal string, so
`~/.claude-work` and `/Users/you/.claude-work` are two different entries. On
Linux the profile's credentials are the file `.credentials.json` inside that
directory, so either spelling works.

## Commands

| Command | What it does |
| --- | --- |
| `adopt ALIAS` | Label the currently live credentials as `ALIAS`. Moves nothing. Use it once at the start, or to recover after a manual `claude /login`. |
| `add ALIAS` | Park the live account, run a browser login, and enrol the result as `ALIAS`. |
| `import ALIAS --from DIR` | Enrol an existing `CLAUDE_CONFIG_DIR` profile as `ALIAS`, taking its credentials and identity. No login needed. |
| `switch ALIAS` | Make `ALIAS` live, stashing whichever account it displaces. |
| `list` | Show enrolled accounts, which one is live, and whether each one's credentials are still present. |
| `status` | Show the live account, its plan, and its token expiry. |
| `export` | Copy the live credentials to a `.credentials.json` file. See the warning below. |
| `remove ALIAS` | Forget `ALIAS` and delete its stored credentials. |

## How it works

Three things have to stay in step for Claude Code to believe it is a given
account: the credential payload, the `oauthAccount` identity in
`~/.claude.json`, and this tool's own record of which alias is live.

Where the credential slots are:

| Slot | macOS | Linux |
| --- | --- | --- |
| live (what Claude Code reads) | keychain entry `Claude Code-credentials` | `~/.claude/.credentials.json` |
| stashed account `ALIAS` | keychain entry `claude-switch:ALIAS` | `~/.config/claude-switch/stash/ALIAS.json` |
| `CLAUDE_CONFIG_DIR` profile | keychain entry `Claude Code-credentials-<hash>` | `DIR/.credentials.json` |

On Linux every file is written atomically and owner-only (`0600`, the stash
directory `0700`). This is the same protection Claude Code itself gives its
credentials file there.

```mermaid
flowchart LR
    subgraph keychain["credential slots (keychain on macOS, files on Linux)"]
        live["Claude Code-credentials<br/>(the slot Claude Code reads)"]
        stash1["claude-switch:personal"]
        stash2["claude-switch:work"]
    end

    state["~/.config/claude-switch/state.json<br/>aliases and identities, no secrets"]
    config["~/.claude.json<br/>oauthAccount, userID"]

    stash2 -- "switch work" --> live
    live -- "displaced account" --> stash1
    state -. "restores identity" .-> config
```

A switch reads the incoming payload before disturbing anything, writes the
outgoing one to its stash, then installs the incoming one and clears the stash
it came from. At no point does the same credential family occupy two slots.

The state file holds aliases, email addresses, organisation names and the
`oauthAccount` object needed to restore `~/.claude.json`. Credentials never
land in it. Writes to both the state file and `~/.claude.json` are atomic and
owner-only, and `~/.claude.json` is patched read-modify-write so project trust
state and onboarding flags survive.

## Safety notes

**Running sessions block a switch.** Claude Code caches OAuth tokens per
process and writes refreshed tokens back to the live slot, so a session started
under one account can overwrite whichever account was swapped in behind it.
`switch` and `import` refuse to run while `claude` is running. `--force`
overrides this, and you own the consequences.

**`export` duplicates a token family.** It is the only command that copies
rather than moves. Afterwards the file and the keychain hold the same
single-use refresh token, and refreshing either one revokes the other. Use it
to hand an account to an environment with no keychain, then stop using the
other copy. On Linux the live slot already is `~/.claude/.credentials.json`, so
`export` is only useful there with `--to` another path. The command explains this and asks for confirmation before it
writes.

**Presence is not validity.** `status` reports what is stored, not what the
server accepts. Revoked credentials still read as present. Only an actual API
call proves a token works.

## Development

```sh
uv sync
uv run pytest --cov=claude_switch --cov-report=term-missing
uv run ruff check .
uv run ruff format --check .
uv run mypy
```

The suite runs entirely against an in-memory keychain and `tmp_path`. No test
touches the real login keychain, your own credentials file or your own
`~/.claude.json`.

```
src/claude_switch/
  cli.py         Click commands
  store.py       AccountStore, the move-not-copy orchestration
  keychain.py    KeychainBackend protocol, macOS, file and in-memory backends
  config.py      ~/.claude.json
  state.py       the alias registry
  credsfile.py   .credentials.json
  models.py      Pydantic models
  process.py     running session detection
```

[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) covers the ordering rules inside a
switch, the slot layout, and why none of this ever calls the token
endpoint. Read it before changing anything in `store.py`.

## License

MIT. See [LICENSE](LICENSE).
