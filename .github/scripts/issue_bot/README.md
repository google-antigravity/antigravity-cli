# Issue Bot

Applies templated release-fix notices quoting `CHANGELOG.md` and optionally
closes bot-labeled issues that receive no follow-up. Uses only the Python
standard library.

## Workflows

- [`.github/workflows/apply-fixed-issues.yml`](../../workflows/apply-fixed-issues.yml)
  runs only on `workflow_dispatch` (defaults to `dry-run`). Given a `version`,
  the parsed section's `changelog_sha256`, and a JSON array of
  `{"issue_number": int, "bullet_index": int}` entries (no extra keys allowed),
  it parses `CHANGELOG.md`, verifies the SHA-256 digest, re-checks live issue
  state and labels, posts a fixed-template comment quoting the exact changelog
  bullet, and applies `stat:fixed-in:v<version>` (plus `stat:awaiting response`
  in `soft-close` mode, or closes the issue as `completed` in `close` mode).
- [`.github/workflows/close-stale-fixed-issues.yml`](../../workflows/close-stale-fixed-issues.yml)
  runs daily (when `ISSUE_BOT_SWEEP_MODE` is `dry-run` or `close`) and on
  manual `workflow_dispatch` (defaults to `dry-run`). It only closes issues that
  carry both `stat:awaiting response` and `stat:fixed-in:v<version>`, contain
  this bot's hidden `fixed-in` marker comment, have not been previously
  auto-closed for that version, and have had no non-bot reply for
  `ISSUE_BOT_STALE_DAYS` days.

## Configuration

Set under **Settings → Secrets and variables → Actions**.

| Name | Kind | Default | Notes |
| :--- | :--- | :--- | :--- |
| `BOT_APP_CLIENT_ID` | Variable | unset | Client ID of the `antigravity-cli-bot` GitHub App (installed on this repo with `Issues: Read and write`). If unset, falls back to `GITHUB_TOKEN` (`github-actions[bot]`). |
| `BOT_APP_PRIVATE_KEY` | Secret | unset | PEM private key for the GitHub App (required when `BOT_APP_CLIENT_ID` is set). |
| `ISSUE_BOT_SWEEP_MODE` | Variable | `off` | `off`, `dry-run`, or `close` for the daily stale-issue sweep. |
| `ISSUE_BOT_MAX_ACTIONS` | Variable | `25` | Maximum issues modified per `apply` or `sweep` run. |
| `ISSUE_BOT_STALE_DAYS` | Variable | `7` | Days without a non-bot reply before `sweep` closes a soft-closed issue. |

Add the `bot:ignore` label to any issue to exclude it from both workflows.

## Running tests locally

```bash
python3 -m unittest discover -s .github/scripts/issue_bot -v
```
