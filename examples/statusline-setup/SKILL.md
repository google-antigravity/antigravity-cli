---
name: statusline-setup
description: >-
  Configure, create, customize, or troubleshoot the Antigravity CLI (`agy`)
  status line from natural-language instructions. Use when the user invokes
  `/statusline-setup` or asks in natural language to create, add, remove,
  restyle, or debug status line indicators such as 5h/weekly quota, reset
  countdown, context window, model/effort, git branch, cost, vim mode,
  approval badge, subagents, sandbox, or built-in `usageIndicators`.
---

# Antigravity CLI Status Line Setup (`/statusline-setup`)

Use this skill to create, configure, or update the user's Antigravity CLI
(`agy`) status line from natural-language requests.

> [!NOTE]
> `agy`'s built-in `/statusline <arg>` command treats `<arg>` as a literal shell
> command (not a natural-language prompt). Use `/statusline on|off|delete` only
> to toggle or reset the configured script; use this skill (`/statusline-setup`)
> to generate or edit the script from natural language.

## Files & Locations

- **CLI settings**: `~/.gemini/antigravity-cli/settings.json`
  - `statusLine`:
    ```json
    {
      "type": "command",
      "command": "node \"<HOME>/.gemini/antigravity-cli/statusline.js\"",
      "padding": 0,
      "enabled": true,
      "stack_with_default": false
    }
    ```
    **Important**: `agy` only expands a leading `~` in `command` (not `~` inside
    arguments such as `node ~/.gemini/...`). Always resolve `<HOME>` to the
    current user's actual home directory (for example via `os.homedir()` or
    `$HOME`) when writing `settings.json`.
  - `usageIndicators`: optional built-in array (`["context", "quota", "reset"]`)
    when the user prefers zero-script built-in indicators.
- **Active status line script**: `~/.gemini/antigravity-cli/statusline.js`
- **Last live stdin payload**: `~/.gemini/antigravity-cli/statusline-last.json`
  (written on every render; inspect when debugging real fields on the user's
  installed `agy` version, and never echo private fields like `email` in output)
- **Background quota cache**: `~/.gemini/antigravity-cli/statusline-usage.json`
  (2-minute TTL fallback populated via detached `agy usage --json` when stdin
  `quota` omits a bucket)

## Verified `agy` Stdin JSON Schema

`agy` executes `statusLine.command` via `sh -c` (`cmd /c` on Windows), at most
once every 300 ms with a 5 s timeout (30 consecutive failures auto-disable the
status line for the session), and pipes JSON to `stdin`:

| Field | Notes |
| :--- | :--- |
| `model` | `{ id, display_name, effort }`. `display_name` may already include `(XHigh)` / `(Medium)` — strip any duplicate suffix before appending `effort`. |
| `context_window` | `{ used_percentage, remaining_percentage, total_input_tokens, total_output_tokens, context_window_size, current_usage: { input_tokens, output_tokens, cache_creation_input_tokens, cache_read_input_tokens } }`. `current_usage` is `null` before the first response. |
| `exceeds_200k_tokens` | Boolean (`null` before the first response). |
| `quota` | Map of bucket ID → `{ remaining_fraction, remaining_amount, reset_time, reset_in_seconds, disabled }`. Known IDs: `gemini-5h`, `gemini-weekly`, `3p-5h`, `3p-weekly`. **Important**: `remaining_fraction` is *remaining* (`0..1`), so `used_pct = (1 - remaining_fraction) * 100`. May be omitted on Workspace/PAYG/API-key plans. |
| `cost` | `{ total_usd, subagent_usd, estimated }` (omitted until reported or in `GEMINI_API_KEY` mode). |
| `vcs` | `{ type, branch, dirty }` (`git`/`jj`/`hg`). `branch`/`dirty` may be omitted by `agy`; fall back to `git -C <dir> --no-optional-locks` with a short timeout (`<= 500 ms`). |
| `agent_state` | `idle`, `working`, `tool_use`, `reviewing`, `authenticating`, `initializing`, `error`. |
| `tool_confirmation_pending` | Boolean (`true` when waiting on user approval). |
| `cycle_mode` | `accept-edits`, `auto`, or `plan` (omitted in `default` mode). |
| `vim` | `{ mode }` (`NORMAL`, `INSERT`, `VISUAL`, `VISUAL LINE`), present only when Vim mode is enabled. |
| `sandbox` | `{ enabled }`. |
| `agent` | `{ name }` (omitted for default agent). |
| `subagents` | Array of `{ name, role, status }` (`running` / `completed`). |
| `artifact_count`, `task_count`, `pending_input_count` | Integers (omitted when 0). |
| `workspace`, `cwd` | `workspace.{current_dir, project_dir}`, `cwd`. |
| `conversation_id`, `session_id`, `conversation_title`, `transcript_path` | Session metadata. |
| `plan_tier`, `email`, `version`, `product`, `terminal_width` | Account, CLI version, and live terminal width. |

## Procedure

1. **Inspect current state**:
   - Read `~/.gemini/antigravity-cli/settings.json`.
   - Read `~/.gemini/antigravity-cli/statusline.js` if it exists (and
     `~/.gemini/antigravity-cli/statusline-last.json` if present).
2. **Create or update the status line**:
   - **If the user wants zero-script built-in indicators**: update
     `usageIndicators` and/or `statusLine.enabled` / `statusLine.stack_with_default`
     in `~/.gemini/antigravity-cli/settings.json` (preserving all other keys).
   - **If `statusline.js` does not exist yet (first-time setup)**:
     - If a starter `statusline.js` exists in the same directory as this
       `SKILL.md`, copy it to `~/.gemini/antigravity-cli/statusline.js` and adapt
       its `CONFIG` flags and rendering to match the user's request.
     - Otherwise write a zero-dependency Node.js script at
       `~/.gemini/antigravity-cli/statusline.js` following the schema and
       reliability guardrails below.
     - Make the script executable (`chmod +x` on POSIX) and register it in
       `~/.gemini/antigravity-cli/settings.json` under `statusLine` using the
       resolved absolute path to `statusline.js` (preserving all existing keys).
   - **If `statusline.js` already exists**:
     - Prefer toggling the `CONFIG` flags at the top of `statusline.js` when the
       request matches an existing toggle (`percentMode`, `barWidth`,
       `showEmoji`, `showEffort`, `showContext`, `showFiveHour`, `showWeekly`,
       `showOtherPool`, `showResetTime`, `showGit`, `showCost`, `showMode`,
       `showVim`, `showApprovalBadge`, `showCounts`, `showSandbox`).
     - Otherwise edit the rendering logic cleanly (when adding emojis, prefer
       single-codepoint icons without `FE0F` selectors and account for 2-cell
       terminal width in line-wrap calculations).
   - **Preserve all reliability guardrails**:
     - Never throw on missing/null fields, CRLF input, or invalid JSON.
     - Keep execution fast (`< 100 ms` typical); never run blocking network/CLI
       calls on the render path (use detached `--refresh-usage` cache refresh).
     - Support `AGY_STATUSLINE_NO_WRITE=1` so dry-run verification does not
       overwrite `statusline-last.json` or spawn background processes.
     - Respect `terminal_width` to avoid unintended line wrapping.
3. **Verify before reporting done**:
   - Run `statusline.js` with `AGY_STATUSLINE_NO_WRITE=1` against
     `~/.gemini/antigravity-cli/statusline-last.json` (if present) AND synthetic
     payloads covering:
     1. Typical payload (Gemini + 5h/weekly quota + reset time + mode)
     2. Empty `{}` payload (startup / before first turn)
     3. Narrow terminal (`terminal_width: 80`) with high usage (`>= 90%`) and
        `tool_confirmation_pending: true`
     4. Malformed JSON (`"{bad"`)
   - Confirm exit code `0`, fast runtime, and clean rendered output.
4. **Summarize concisely**:
   - Show a plain-text rendered preview (omit private fields such as `email`).
   - Mention if `agy` will pick up the change automatically on the next UI
     update or needs `/statusline enable`.
