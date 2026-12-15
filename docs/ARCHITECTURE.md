# Architecture

## The constraint everything else follows from

Claude Code OAuth refresh tokens are single-use. Exchanging one revokes the
entire token family server-side, including an access token that has not yet
expired.

A copied credential family is therefore not a backup. It is a second copy of a
token that dies the moment the other copy refreshes, and the copy that dies is
whichever one the user was not looking at.

Two rules fall out of this, and they shape every module:

1. Credentials are **moved** between slots, never duplicated. At every
   point in every operation, a given credential family occupies exactly one
   slot.
2. Nothing in this codebase contacts the token endpoint. No refresh, no
   validation call, no "let me just check if this still works". Spending a
   token to inspect it would destroy the thing being inspected.

`export` is the single deliberate exception to rule 1, and it exists because
some environments have no keychain. It says what it is doing and asks first.

## Layers

```mermaid
flowchart TD
    cli["cli.py<br/>Click commands, user-facing wording"]
    store["store.py<br/>AccountStore: the move-not-copy orchestration"]
    models["models.py<br/>Pydantic models, parsing and expiry only"]

    keychain["keychain.py<br/>KeychainBackend protocol"]
    state["state.py<br/>StateFile: the alias registry"]
    config["config.py<br/>ClaudeConfig: ~/.claude.json"]
    credsfile["credsfile.py<br/>CredentialsFile: .credentials.json"]
    process["process.py<br/>running session detection"]

    cli --> store
    store --> keychain
    store --> state
    store --> config
    store --> credsfile
    store --> process
    store --> models
```

`AccountStore` is the only module that knows the ordering rules. Everything
below it is a dumb, single-purpose adapter over one piece of the system, which
is what makes the store testable against `InMemoryKeychain` and `tmp_path`.

## The three things that must stay in step

For Claude Code to behave as a given account, three separate pieces of state
have to agree:

| State | Owner | Holds |
| --- | --- | --- |
| Live slot (`Claude Code-credentials`) | Claude Code | The live credential blob |
| `~/.claude.json` (`oauthAccount`, `userID`) | Claude Code | The account identity |
| `~/.config/claude-switch/state.json` | This tool | Which alias is live, and each account's identity |

A switch updates all three. The state file is the only one this tool owns
outright, and it deliberately holds **no secrets** — only aliases, email
addresses, organisation names, and the `oauthAccount` object needed to restore
the identity.

## Slot layout

The store addresses slots by service name. A `KeychainBackend` maps each name
to storage. `default_backend()` picks `MacOsKeychain` on macOS and
`FileKeychain` everywhere else, matching where Claude Code keeps its
credentials.

| Slot | Contents |
| --- | --- |
| `Claude Code-credentials` | The live account. This is what Claude Code reads. |
| `Claude Code-credentials-<hash>` | A `CLAUDE_CONFIG_DIR` profile's own credentials. Read by `import`, never written. |
| `claude-switch:<alias>` | A stashed, non-live enrolled account. |

The `<hash>` is the first eight hex characters of the SHA-256 of the raw,
NFC-normalised `CLAUDE_CONFIG_DIR` value, mirroring Claude Code's own
`getMacOsKeychainStorageServiceName`. It covers the literal string, so
`~/.claude-work` and `/Users/you/.claude-work` are two different entries.
`keychain_service_for_config_dir` reproduces this, and
`test_the_service_suffix_is_the_hash_of_the_literal_env_var` pins it.

The `claude-switch:` prefix keeps stash slots in a namespace Claude Code will
never look in.

`FileKeychain` maps the same names to files:

| Slot | File |
| --- | --- |
| `Claude Code-credentials` | `~/.claude/.credentials.json`, the file Claude Code reads |
| `claude-switch:<alias>` | `~/.config/claude-switch/stash/<alias>.json`, beside the state file |
| a profile, from `profile_service(dir)` | `<dir>/.credentials.json` |

The alias in a stash file name is percent-encoded, so every alias maps to one
file directly inside the stash directory: no alias can name a path outside it,
and no alias is rejected. A profile slot follows the resolved directory, not
the literal string, and a profile that resolves to `~/.claude` is the live
slot, so `import` refuses it.

A file slot that exists but cannot be read raises `KeychainError`. It never
reads as absent: the store treats an absent live slot as "logged out", and
`switch` would then write over the account that was there.

## Ordering within a switch

The order is the correctness property, not an implementation detail:

```mermaid
sequenceDiagram
    participant S as AccountStore.switch
    participant K as Keychain
    participant C as ~/.claude.json
    participant F as state.json

    S->>K: read stash(target)
    Note over S: Abort here if absent, before anything moves.
    S->>C: check ~/.claude.json is usable
    Note over S: Abort here if broken, before anything moves.
    S->>K: write stash(current), outgoing payload
    S->>K: write LIVE, incoming payload
    S->>K: delete stash(target)
    S->>C: write target identity
    S->>F: record target as live
```

Reading the incoming payload first is what prevents the failure that matters:
if the target's stash is missing and the live slot has already been emptied
into a stash, the live account would exist in two slots at once, and the next
refresh would kill one of them.

Before stashing the outgoing account, the store re-reads `~/.claude.json` and
folds any identity drift back into the record. That covers the user having run
`claude /login` by hand since the last switch.

## Guards

**Running sessions.** Claude Code memoises OAuth tokens per process and writes
refreshed tokens back to the live slot. A session started under one account
can therefore overwrite whichever account was swapped in behind it. `switch`
and `import` refuse to run while `pgrep -x claude` matches. `--force` skips
the check.

**Unattributable live credentials.** If the live slot holds credentials the
tool cannot name, it refuses to stash them rather than guessing which alias
owns them. `adopt` is the way out.

**Never write an empty payload.** Both keychain backends refuse. An empty
write would look like a successful move while destroying the credential.

**Storage failures are errors, not tracebacks.** The CLI group catches
`KeychainError` and `OSError` (a slot, the state file, `~/.claude.json` or an
export destination that cannot be read or written) and `ConfigError` (a
`~/.claude.json` that is not a JSON object), and exits 1 with
`Error: <reason>`. Every other exception still propagates, since it is a bug.

## Durability

Every file this tool writes goes out through the same pattern: write to a
temporary file in the destination directory, `fsync`, `chmod`, then
`Path.replace` onto the target. Failures unlink the temporary file.

This matters most for `~/.claude.json`, which is not ours: it also carries
project trust state, onboarding flags, and caches. Writes are
read-modify-write, touching only `oauthAccount` and `userID`. A truncated
`.claude.json` would cost the user far more than a failed switch.

`.credentials.json` is written verbatim rather than re-serialised, so no field
a future Claude Code release adds is silently dropped. The `replace` also means
a symlink planted at the destination is overwritten rather than followed.

## Testing approach

The suite runs entirely against `InMemoryKeychain` and `tmp_path`. No test
touches the real login keychain or the user's own `~/.claude.json`.

`FileKeychain` is tested against `tmp_path`, including a full adopt, stash and
switch through the store.

`MacOsKeychain` is the exception, and it is tested at the subprocess boundary
rather than against a live keychain: the class always targets the user's
default keychain, so a real test would write to the same store Claude Code
reads. What the tests pin there is the command line itself, because that is the
security-relevant contract. Payloads are hex-encoded and passed on stdin via
`security -i`, so a token never appears in `argv` where a process monitor could
read it. The argv fallback exists only for payloads that would exceed the
4096-byte buffer `security -i` reads with, where the alternative is a silent
mid-argument truncation.

`InMemoryKeychain` records the order of its operations, which is what lets the
store tests assert the move-not-copy invariant directly rather than inferring
it.

## Known limitations

- **macOS and Linux only.** Other platforms get `FileKeychain`, which is
  correct only where Claude Code keeps credentials in `~/.claude/.credentials.json`.
  The `KeychainBackend` protocol is the seam a libsecret or Windows Credential
  Manager backend would slot into.
- **Linux credentials are plain files.** `FileKeychain` protects them with file
  permissions only, as Claude Code does.
- **`pgrep -x claude` is a heuristic.** It misses a session started under a
  different process name and cannot see one on another machine sharing the
  account.
- **Presence is not validity.** Nothing here can tell a live credential from a
  revoked one without spending a token, which rule 2 forbids. `status` says so
  every time it runs.
- **The `import` guard against the default profile is defensive only.** It
  triggers when the config dir hashes to the live slot, which the CLI cannot
  produce because `--from` is required.
