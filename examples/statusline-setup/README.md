# Natural-Language Statusline Setup Skill (`/statusline-setup`)

A zero-dependency Node.js status line script paired with a reusable
`/statusline-setup` Agent Skill that lets users create, tweak, and troubleshoot
their Antigravity CLI (`agy`) status line using natural language instead of
hand-editing scripts or JSON payloads.

> **Why this example exists:** Several open requests highlight friction with
> manually scripting status lines and surfacing compact quota/git telemetry
> (see #1913, #1879, #2327, #2377). This example demonstrates how a lightweight
> skill + configurable Node.js renderer solves those workflows end-to-end.

## Screenshots

### Before (no custom status line — first natural-language prompt)

![Before: default status line and initial /statusline-setup prompt](images/before-default.png)

### After (`/statusline-setup add emojis to each section` — live TUI status bar)

![After: live emoji status line with context, git branch, and 5hr/weekly quota bars](images/after-emoji.png)

## Rendered Preview

Default (plain ASCII):

```text
Gemini Neon (xhigh)  [auto]  ctx: [####------] 42%  main  5hr [####------] 38.0% (3h24m)  week [##--------] 15.0% (5d)
```

After prompting `/statusline-setup add emojis to each section`:

```text
✨ Gemini Neon (xhigh)  [⚡ auto]  🧠 ctx: [#---------] 11%  🌿 main  ⏳ 5hr [###-------] 30.7% (3h4m)  📅 week [#---------] 9.2% (6d22h)
```

Narrow terminal (`terminal_width: 80`) with approval prompt and `>= 90%` usage:

```text
🚨 APPROVAL  ✨ Gemini Neon (xhigh)  [✅ accept-edits]  🧠 ctx: [#########-] 93%  🌿 main
⏳ 5hr [##########] 95.0% (30m)  📅 week [#########-] 92.0% (2d)
```

## Files

| File | Purpose |
| :--- | :--- |
| `SKILL.md` | `/statusline-setup` skill instructing `agy` how to create, modify, and verify `~/.gemini/antigravity-cli/statusline.js` and `settings.json` from natural-language prompts. |
| `statusline.js` | Zero-dependency Node.js renderer (macOS/Linux/Windows) with `CONFIG` toggles, bracketed progress bars (`ctx`, `5hr`, `week`), reset countdowns, `git --no-optional-locks` fallback, approval badge, and narrow-terminal wrapping. |
| `verify.js` | Hermetic offline test runner covering typical, emoji, 3p-model, startup (`{}`), narrow/high-usage, disabled-quota, and malformed-JSON payloads without modifying `~/.gemini/antigravity-cli/`. |
| `images/` | Before/after terminal screenshots (`before-default.png`, `after-emoji.png`). |

## Quick Reproduce (No Config Changes)

### 1. Offline smoke test (5 seconds)

```bash
node examples/statusline-setup/verify.js
```

### 2. Live preview inside `agy` without touching `settings.json`

Use `--settings` to try the renderer for a single session only:

```bash
agy --settings "{\"statusLine\":{\"type\":\"command\",\"command\":\"node \\\"$(pwd)/examples/statusline-setup/statusline.js\\\"\",\"enabled\":true}}"
```

## Try the `/statusline-setup` Natural-Language Workflow

Install the skill (alongside the starter `statusline.js` template):

```bash
mkdir -p ~/.gemini/config/skills/statusline-setup
cp examples/statusline-setup/SKILL.md examples/statusline-setup/statusline.js \
  ~/.gemini/config/skills/statusline-setup/
```

Then start `agy` and customize your status line in plain English (or any language):

- **From scratch (no custom status line yet):**
  > `/statusline-setup create a statusline with model, context bar, 5hr and weekly quota bars with reset countdown, and git branch`
- **Iterative tweak (e.g., add emojis):**
  > `/statusline-setup add emojis to each section`
- **Switch back to built-in indicators:**
  > `/statusline-setup switch to built-in usageIndicators only`

## Highlights & Reliability Guardrails

- **Zero external dependencies**: Uses only Node.js built-ins (no `jq` required, works across macOS, Linux, and Windows).
- **Fast & non-blocking**: Typical render time is ~20–40 ms; optional quota cache refreshes run detached (`--refresh-usage`, 2-minute TTL) so the render path never blocks.
- **Defensive parsing**: Handles empty `{}`, CRLF, malformed JSON, disabled buckets, missing `vcs.branch` (falls back to `git --no-optional-locks` with a 500 ms timeout), and narrow terminals cleanly.
- **Hermetic dry-runs**: Setting `AGY_STATUSLINE_NO_WRITE=1` prevents writing `statusline-last.json` or spawning background refreshes during tests.
