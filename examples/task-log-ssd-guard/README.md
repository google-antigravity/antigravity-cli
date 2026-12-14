# Task Log SSD Guard (`PreToolUse` / `Stop` Hook)

This directory contains a zero-dependency Python 3 hook (`task_log_ssd_guard.py`) that mitigates the quadratic `O(N^2)` SSD write amplification in background task logs (`task-*.log`) tracked in [#1641](https://github.com/google-antigravity/antigravity-cli/issues/1641).

For more details on Antigravity hooks, see the official documentation: [https://antigravity.google/docs/hooks](https://antigravity.google/docs/hooks).

## How it works

In `agy` (`1.5.30`) and Antigravity Desktop (`2.40.0`), the background command poller (`waitInBackground`) checks `cmd.Output()` once per second. When output has changed since the previous tick, it truncates and rewrites `.system_generated/tasks/task-*.log` from byte 0. However, when `cmd.Output()` is unchanged, `memequal` returns early and performs **0 bytes** of disk writes.

`task_log_ssd_guard.py` uses that property cleanly via the official `PreToolUse` `overwrite` contract:

1. **Selective wrapping**: In default `auto` mode, fast synchronous commands (e.g. `git status` with `WaitMsBeforeAsync: 5000`) pass straight through untouched. Background tasks (`WaitMsBeforeAsync <= 2500`), daemons (`IsDaemon: true`), and common watcher/dev-server/sleep-loop commands are wrapped via `overwrite.CommandLine` (while keeping `# orig: <command>` visible for downstream security hooks).
2. **True `O_APPEND` sidecar log**: 100% of raw stdout/stderr is streamed verbatim to `<artifactDirectoryPath>/scratch/task-streams/task-<step>-<pid>-<ts>.log` opened with `O_APPEND` (`1.0x` write amplification, zero `O_TRUNC`, with a 256 MiB safety cap).
3. **Pipe cap (`64 KiB` default) + `\r` spinner coalescing**: Standalone `\r` progress-bar redraws are collapsed (preserving Windows `\r\n` CRLF lines), and output forwarded to `language_server`'s pipe is capped cleanly at a valid UTF-8 rune boundary. Once capped, the guard emits one notice line pointing to the live `O_APPEND` log and stops writing to the pipe while the command runs, dropping `task-*.log` rewrites to **0 B/s**.
4. **Exit code & `Stop` diagnostics**: Exact child exit codes are preserved. At `Stop`, if `fullyIdle` is `false`, a diagnostic line is written to hook `stderr` (and optional `AGY_SSD_GUARD_STOP_ACTION=continue_once` can remind the agent once to clean up non-daemon background tasks).

## Setup

Requires Python 3.10+ (stdlib only, no third-party packages).

### macOS / Linux

1. Copy `task_log_ssd_guard.py` into `~/.gemini/config/` and make it executable:

   ```bash
   mkdir -p ~/.gemini/config
   cp task_log_ssd_guard.py ~/.gemini/config/task_log_ssd_guard.py
   chmod +x ~/.gemini/config/task_log_ssd_guard.py
   ```

2. Add `task-log-ssd-guard` to `~/.gemini/config/hooks.json` (all sessions) or `<workspace>/.agents/hooks.json` (one project):

   ```json
   {
     "task-log-ssd-guard": {
       "PreToolUse": [
         {
           "matcher": "run_command",
           "hooks": [
             {
               "type": "command",
               "command": "python3 ~/.gemini/config/task_log_ssd_guard.py hook",
               "timeout": 10
             }
           ]
         }
       ],
       "Stop": [
         {
           "type": "command",
           "command": "python3 ~/.gemini/config/task_log_ssd_guard.py hook",
           "timeout": 10
         }
       ]
     }
   }
   ```

### Windows (PowerShell)

1. Copy `task_log_ssd_guard.py` into `$HOME\.gemini\config\task_log_ssd_guard.py`.
2. Use `python ~/.gemini/config/task_log_ssd_guard.py hook` in `$HOME\.gemini\config\hooks.json` (same JSON structure as above, replacing `python3` with `python`).

Restart `agy` / Antigravity and verify that `task-log-ssd-guard` appears under `/hooks`.

## Configuration

| Variable | Default | Meaning |
| :--- | :--- | :--- |
| `AGY_SSD_GUARD_MODE` | `auto` | `auto` (background/daemon/streaming commands), `always` (all `run_command` calls except outbound git/gh publish), or `off`. |
| `AGY_SSD_GUARD_PIPE_CAP_BYTES` | `65536` (64 KiB) | Max bytes forwarded to Antigravity's pipe before switching to silent `O_APPEND` sidecar logging. |
| `AGY_SSD_GUARD_MAX_LOG_BYTES` | `268435456` (256 MiB) | Hard safety cap on the sidecar `O_APPEND` log file. |
| `AGY_SSD_GUARD_COALESCE_CR` | `1` | Collapse standalone `\r` progress-bar redraws before forwarding to the pipe (`0` disables). |
| `AGY_SSD_GUARD_STOP_ACTION` | `""` (log only) | Set to `continue_once` to prompt the agent once at `Stop` when `fullyIdle` is `false`. |

## Known limitations

- This is a hook-level workaround until native append-only `task-*.log` persistence ships in `language_server` / `agy`.
- Once a wrapped command exceeds `AGY_SSD_GUARD_PIPE_CAP_BYTES`, live output beyond the cap is read from the sidecar `O_APPEND` log path printed in the notice rather than from `task-*.log`.
- Wrapped commands show Antigravity's standard hook-rewrite notice (`CommandLine`) in the tool result.
