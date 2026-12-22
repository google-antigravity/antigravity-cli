# Changelog Issue Bot

Automates matching open issues against new releases in `CHANGELOG.md` and
optionally closing bot-labeled issues that receive no follow-up.

## Workflows

- [`.github/workflows/changelog-issue-bot.yml`](../../workflows/changelog-issue-bot.yml)
  runs on pushes to `main` touching `CHANGELOG.md` (when
  `ISSUE_BOT_ENABLED=true`) and on manual `workflow_dispatch`.
  - **`match` job (`issues: read`):** embeds the release's bullets and eligible
    open issues, verifies each top `(bullet, issue)` candidate pair in
    isolation with Gemini structured output, and uploads `matches.json` (only
    numeric issue numbers, bullet indices, and confidence scores) plus a
    human-readable audit report (`report.md`, `report.json`).
  - **`apply` job (`issues: write`, no LLM, stdlib only):** runs only when mode
    is `soft-close` or `close` and at least one match was found. Re-parses
    `CHANGELOG.md`, verifies the section SHA-256 digest, re-checks live issue
    state and labels, posts a fixed-template comment quoting the exact
    changelog bullet, and applies `stat:fixed-in:v<version>` (plus
    `stat:awaiting response` in `soft-close` mode, or closes the issue as
    `completed` in `close` mode).
- [`.github/workflows/close-stale-fixed-issues.yml`](../../workflows/close-stale-fixed-issues.yml)
  runs daily (when `ISSUE_BOT_SWEEP_MODE` is `dry-run` or `close`) and on
  manual `workflow_dispatch`. It only closes issues that carry both
  `stat:awaiting response` and `stat:fixed-in:v<version>`, contain this bot's
  hidden `fixed-in` marker comment, have not been previously auto-closed for
  that version, and have had no non-bot reply for `ISSUE_BOT_STALE_DAYS` days.

## Configuration

Set under **Settings → Secrets and variables → Actions**.

### Bot identity (GitHub App)

| Name | Kind | Notes |
| :--- | :--- | :--- |
| `BOT_APP_CLIENT_ID` | Variable | Client ID of the `antigravity-cli-bot` GitHub App (installed on this repo with `Issues: Read and write`). If unset, falls back to `GITHUB_TOKEN` (`github-actions[bot]`). |
| `BOT_APP_PRIVATE_KEY` | Secret | PEM private key for the GitHub App (required when `BOT_APP_CLIENT_ID` is set). |

### Gemini authentication (choose one)

**Option 1 — GCP Workload Identity Federation (recommended):**

| Name | Kind | Notes |
| :--- | :--- | :--- |
| `GCP_WIF_PROVIDER` | Variable | Full Workload Identity Provider resource name (`projects/.../providers/...`). |
| `GOOGLE_CLOUD_PROJECT` | Variable | GCP project ID with Vertex AI enabled. |
| `GCP_SERVICE_ACCOUNT` | Variable | Optional service account email (omit for direct WIF). |
| `GCP_LOCATION` | Variable | Optional; defaults to `global`. |
| `GCP_EMBEDDING_LOCATION` | Variable | Optional; defaults to `us-central1`. |

**Option 2 — Gemini API key:**

| Name | Kind | Notes |
| :--- | :--- | :--- |
| `GEMINI_API_KEY` | Secret | Used when `GCP_WIF_PROVIDER` is not set. |

### Behavior & tuning

| Variable | Default | Description |
| :--- | :--- | :--- |
| `ISSUE_BOT_ENABLED` | unset (off) | Set to `true` to run automatically on `CHANGELOG.md` pushes. |
| `ISSUE_BOT_MODE` | `dry-run` | `dry-run`, `soft-close`, or `close` for push-triggered runs. |
| `ISSUE_BOT_SWEEP_MODE` | `off` | `off`, `dry-run`, or `close` for the daily stale-issue sweep. |
| `ISSUE_BOT_GEMINI_MODEL` | `gemini-3.8-flash` | Model used for per-issue verification. |
| `ISSUE_BOT_EMBEDDING_MODEL` | `gemini-embedding-001` | Model used for candidate retrieval. |
| `ISSUE_BOT_MIN_CONFIDENCE` | `0.90` | Minimum confidence (`0.0`–`1.0`) to accept a match. |
| `ISSUE_BOT_MAX_ACTIONS` | `25` | Maximum issues modified per `apply` or `sweep` run. |
| `ISSUE_BOT_STALE_DAYS` | `7` | Days without a non-bot reply before `sweep` closes a soft-closed issue. |

Add the `bot:ignore` label to any issue to exclude it from both workflows.

## Running tests locally

```bash
python3 -m unittest discover -s .github/scripts/issue_bot -v
```
