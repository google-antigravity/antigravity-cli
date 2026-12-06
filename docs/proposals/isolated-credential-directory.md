# Proposal: Isolated Credential Directory (`--credential-dir`)

- **Status**: Proposed
- **Related Issues**: [#1610](https://github.com/google-antigravity/antigravity-cli/issues/1610), [#1695](https://github.com/google-antigravity/antigravity-cli/issues/1695), [#1970](https://github.com/google-antigravity/antigravity-cli/issues/1970), [#2234](https://github.com/google-antigravity/antigravity-cli/issues/2234)

## Summary

Add a `--credential-dir <path>` flag and `AGY_CREDENTIAL_DIR` environment variable so a CLI session can store its sign-in credentials in a separate directory without affecting the main account signed in on the machine.

## Problem

Today, every Antigravity session on a machine—across the CLI, IDE, and Desktop app—reads and writes the same entry in the operating system credential store (`gemini:antigravity`).

As a result:

1. **Signing into a second account logs out or switches the first.** Users who have both a work and personal account (or multiple plans) cannot run a parallel terminal session on a second account without overwriting their primary session.
2. **Background token refreshes overwrite each other.** When two sessions are open under different accounts, periodic token refreshes write each process's account back to the shared store, silently switching active accounts mid-session.
3. **`/logout` is global.** Signing out in one terminal clears the saved login for the Desktop app, IDE, and all other terminals.

## Proposed Solution

Provide an explicit, opt-in way to keep a session's credentials inside a dedicated directory:

- **Flag**: `agy --credential-dir <path>`
- **Environment variable**: `AGY_CREDENTIAL_DIR=<path>` (`--credential-dir` takes precedence if both are provided)

### Behavior

1. **No shared keyring reads or writes**: When `--credential-dir` (or `AGY_CREDENTIAL_DIR`) is set, `agy` reads, writes, and refreshes authentication tokens exclusively inside `<path>`, completely bypassing the shared OS keyring entry.
2. **First-run sign-in**: If `<path>` does not yet contain valid credentials, `agy` prompts for standard browser or URL sign-in and saves the resulting token to `<path>`, even if another account is already signed in globally.
3. **Scoped `/logout`**: Running `/logout` in an isolated session deletes only the credentials inside `<path>`, leaving the global login untouched.
4. **File permissions**: The directory and credential file are created with current-user-only permissions (`0700` / `0600` on macOS and Linux; current-user ACL on Windows).
5. **Default unchanged**: When neither the flag nor the environment variable is set, `agy` continues using the operating system credential store as it does today.

## Usage Examples

### Run a parallel session with a second account (macOS / Linux)

```bash
# Terminal 1 continues using the default machine login
agy

# Terminal 2 signs into and uses a separate account
agy --credential-dir ~/.gemini/accounts/secondary
```

### Set per-terminal via environment variable (Windows PowerShell)

```powershell
$env:AGY_CREDENTIAL_DIR = "$HOME\.gemini\accounts\secondary"
agy
```

### Non-interactive / scripted runs

```bash
agy --credential-dir ~/.gemini/accounts/work -p "Summarize recent test failures"
```

## Alternatives Considered

- **Switching accounts with `/logout` and signing in again**: Works for occasional switches, but interrupts active IDE/Desktop sessions and cannot support two accounts running side by side.
- **Separate OS user accounts, VMs, or containers**: Isolates the credential store today, but adds heavy setup overhead for running a second terminal in the same project folder.
- **Scoping credentials automatically to `--app-data-dir`**: Also reasonable and complementary (see [#1610](https://github.com/google-antigravity/antigravity-cli/issues/1610)), though a dedicated `--credential-dir` flag makes credential isolation explicit even when users want to share general CLI settings and skills.
