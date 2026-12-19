#!/usr/bin/env python3
"""Antigravity PreToolUse / Stop hook mitigating task-*.log O(N^2) SSD writes (#1641).

How it works:
  1. In ``hook`` mode (PreToolUse on ``run_command``), detects commands that may
     run in the background (``IsDaemon``, low ``WaitMsBeforeAsync``, or common
     watcher/server/sleep patterns) and rewrites ``CommandLine`` to run through
     this script's ``exec`` subcommand while keeping ``# orig: ...`` visible for
     downstream security hooks.
  2. In ``exec`` mode, streams 100% of raw stdout/stderr to a sidecar log opened
     with ``O_APPEND`` (1x write amplification, zero ``O_TRUNC``), while capping
     bytes forwarded to Antigravity's pipe (default 64 KiB) and coalescing
     carriage-return progress spinners. Once the pipe cap is reached, no further
     bytes enter ``language_server``'s pipe while the task runs, so
     ``waitInBackground`` hits its ``memequal`` fast-path (0 B/s task-log writes).
  3. Preserves exact child exit codes and multi-byte UTF-8 rune boundaries.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Mapping
from pathlib import Path

DEFAULT_PIPE_CAP_BYTES = 65_536  # 64 KiB
DEFAULT_MAX_LOG_BYTES = 268_435_456  # 256 MiB
DEFAULT_BG_WAIT_THRESHOLD_MS = 2_500

OUTBOUND_GIT_PUBLISH_RE = re.compile(
    r"(?:^|[;&|]\s*)(?:git\b[^\n;|&]*\bpush\b|gh\s+(?:pr|repo)\s+create\b)",
    re.IGNORECASE,
)

STREAMING_CMD_RE = re.compile(
    r"(?:--watch\b|\bwatch\b|\brun\s+(?:dev|start|serve)\b|"
    r"\b(?:vite|next\s+dev|webpack|turbopack|nodemon|tsx\s+watch|air)\b|"
    r"\btail\s+-[fF]|\bjournalctl\s+-f|\b(?:docker|podman|kiri)\s+logs\s+-f|"
    r"\bStart-Sleep\b|\bsleep\s+[0-9])",
    re.IGNORECASE,
)


def _is_valid_incomplete_utf8_tail(tail: bytes) -> bool:
    """Return True if ``tail`` (len 1..3) is a valid RFC 3629 prefix of a multi-byte rune."""
    n = len(tail)
    if n == 0 or n > 3:
        return False
    b0 = tail[0]
    if 0xC2 <= b0 <= 0xDF:
        expected = 2
    elif 0xE0 <= b0 <= 0xEF:
        expected = 3
    elif 0xF0 <= b0 <= 0xF4:
        expected = 4
    else:
        return False
    if n >= expected:
        return False
    for idx in range(1, n):
        b = tail[idx]
        if not (0x80 <= b <= 0xBF):
            return False
        if idx == 1:
            if b0 == 0xE0 and b < 0xA0:
                return False
            if b0 == 0xED and b > 0x9F:
                return False
            if b0 == 0xF0 and b < 0x90:
                return False
            if b0 == 0xF4 and b > 0x8F:
                return False
    return True


def split_complete_utf8(data: bytes, final: bool = False) -> tuple[str, bytes]:
    """Decode complete UTF-8 prefix and hold back 1..3 trailing incomplete rune bytes."""
    if not data:
        return "", b""
    if final:
        return data.decode("utf-8", errors="replace"), b""

    max_tail = min(3, len(data))
    for tail_len in range(max_tail, 0, -1):
        tail = data[-tail_len:]
        if _is_valid_incomplete_utf8_tail(tail):
            return data[:-tail_len].decode("utf-8", errors="replace"), tail

    return data.decode("utf-8", errors="replace"), b""


def coalesce_cr_progress(data: bytes) -> bytes:
    """Collapse standalone ``\\r`` spinner redraws while preserving ``\\r\\n`` CRLF lines."""
    if b"\r" not in data:
        return data

    out = bytearray()
    parts = data.split(b"\n")
    last_idx = len(parts) - 1
    for idx, part in enumerate(parts):
        has_nl = idx < last_idx
        if has_nl and part.endswith(b"\r"):
            body, ending = part[:-1], b"\r\n"
        elif has_nl:
            body, ending = part, b"\n"
        else:
            body, ending = part, b""

        if b"\r" in body:
            segments = body.split(b"\r")
            kept = b""
            for seg in reversed(segments):
                if seg:
                    kept = seg
                    break
            if kept:
                out.extend(b"\r")
                out.extend(kept)
            out.extend(ending)
        else:
            out.extend(body)
            out.extend(ending)
    return bytes(out)


def should_wrap_command(args: dict, env: Mapping[str, str]) -> bool:
    """Decide whether a ``run_command`` invocation should be wrapped by SSD guard."""
    cmd_line = args.get("CommandLine")
    if not isinstance(cmd_line, str) or not cmd_line.strip():
        return False
    if "task_log_ssd_guard.py" in cmd_line:
        return False
    if OUTBOUND_GIT_PUBLISH_RE.search(cmd_line):
        return False

    mode = env.get("AGY_SSD_GUARD_MODE", "auto").strip().lower()
    if mode == "off":
        return False
    if mode == "always":
        return True

    if bool(args.get("IsDaemon")):
        return True

    wait_ms = args.get("WaitMsBeforeAsync")
    if (
        isinstance(wait_ms, (int, float))
        and int(wait_ms) <= DEFAULT_BG_WAIT_THRESHOLD_MS
    ):
        return True

    return bool(STREAMING_CMD_RE.search(cmd_line))


def _sanitize_orig_comment(cmd_line: str) -> str:
    single = re.sub(r"[\r\n\x00]+", " ", cmd_line).strip()
    if len(single) > 300:
        return single[:297] + "..."
    return single


def handle_hook(stdin_data: str, env: Mapping[str, str] | None = None) -> dict:
    """Handle Antigravity ``PreToolUse`` and ``Stop`` hook JSON payloads."""
    active_env = os.environ if env is None else env
    try:
        payload = json.loads(stdin_data) if stdin_data.strip() else {}
    except json.JSONDecodeError:
        return {}

    if not isinstance(payload, dict):
        return {}

    event = payload.get("hookEventName", "")

    if event == "PreToolUse":
        tool_call = payload.get("toolCall")
        if not isinstance(tool_call, dict) or tool_call.get("name") != "run_command":
            return {"decision": "allow"}
        args = tool_call.get("args")
        if not isinstance(args, dict) or not should_wrap_command(args, active_env):
            return {"decision": "allow"}

        cmd_line = str(args["CommandLine"])
        cfg = {
            "cmd": cmd_line,
            "artifact_dir": str(payload.get("artifactDirectoryPath") or ""),
            "conv_id": str(payload.get("conversationId") or ""),
            "step_idx": int(payload.get("stepIdx") or 0),
        }
        b64_cfg = (
            base64.urlsafe_b64encode(
                json.dumps(cfg, ensure_ascii=False).encode("utf-8")
            )
            .decode("ascii")
            .rstrip("=")
        )
        script_posix = Path(__file__).resolve().as_posix()
        py_cmd = "python" if os.name == "nt" else "python3"
        orig_preview = _sanitize_orig_comment(cmd_line)
        wrapped = (
            f'{py_cmd} "{script_posix}" exec --b64 {b64_cfg} # orig: {orig_preview}'
        )
        return {
            "decision": "allow",
            "overwrite": {"CommandLine": wrapped},
        }

    if event == "Stop":
        fully_idle = payload.get("fullyIdle", True)
        if fully_idle is False:
            sys.stderr.write(
                "task-log-ssd-guard: background task(s) still active at turn stop\n"
            )
            if (
                active_env.get("AGY_SSD_GUARD_STOP_ACTION", "").strip().lower()
                == "continue_once"
                and not payload.get("continuationActive", False)
                and payload.get("terminationReason") == "NO_TOOL_CALL"
            ):
                return {
                    "decision": "continue",
                    "reason": (
                        "A background task is still running (fullyIdle=false). "
                        "Check manage_task and stop any non-daemon task that is no longer "
                        "needed so it does not keep writing task logs in the background."
                    ),
                }
        return {}

    return {}


def _resolve_shell_argv(cmd_line: str) -> list[str]:
    if os.name == "nt":
        shell = shutil.which("pwsh") or shutil.which("powershell") or "powershell"
        ps_script = (
            "$global:LASTEXITCODE = $null\n"
            f"{cmd_line}\n"
            "if ($null -ne $LASTEXITCODE) { exit $LASTEXITCODE }\n"
            "if (-not $?) { exit 1 }\n"
            "exit 0"
        )
        return [shell, "-NoLogo", "-NoProfile", "-Command", ps_script]
    shell = os.environ.get("SHELL") or shutil.which("bash") or "/bin/sh"
    return [shell, "-c", cmd_line]


def _resolve_log_path(artifact_dir: str, step_idx: int) -> Path:
    ts = int(time.time())
    pid = os.getpid()
    if artifact_dir.strip():
        base = Path(artifact_dir) / "scratch" / "task-streams"
        name = f"task-{step_idx}-{pid}-{ts}.log"
    else:
        base = Path(tempfile.gettempdir()) / "antigravity-task-streams"
        name = f"task-{pid}-{ts}.log"
    base.mkdir(parents=True, exist_ok=True)
    return base / name


def _parse_int_env(name: str, default: int, minimum: int = 0) -> int:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return max(minimum, int(raw.strip()))
    except ValueError:
        return default


def run_exec(b64_payload: str) -> int:
    """Execute the wrapped command with O_APPEND sidecar logging and capped pipe output."""
    padded = b64_payload + "=" * (-len(b64_payload) % 4)
    cfg = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
    cmd_line = str(cfg["cmd"])
    artifact_dir = str(cfg.get("artifact_dir") or "")
    step_idx = int(cfg.get("step_idx") or 0)

    pipe_cap = _parse_int_env(
        "AGY_SSD_GUARD_PIPE_CAP_BYTES", DEFAULT_PIPE_CAP_BYTES, 1024
    )
    max_log_bytes = _parse_int_env(
        "AGY_SSD_GUARD_MAX_LOG_BYTES", DEFAULT_MAX_LOG_BYTES, 4096
    )
    coalesce_cr = os.environ.get("AGY_SSD_GUARD_COALESCE_CR", "1").strip() != "0"

    log_path = _resolve_log_path(artifact_dir, step_idx)
    argv = _resolve_shell_argv(cmd_line)

    pipe_sent = 0
    pipe_capped = False
    total_logged = 0
    log_capped = False
    utf8_pending = b""

    with open(log_path, "ab", buffering=0) as log_fh:
        proc = subprocess.Popen(
            argv,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        assert proc.stdout is not None
        stdout_fd = proc.stdout.fileno()
        try:
            while True:
                chunk = os.read(stdout_fd, 8192)
                if not chunk:
                    break

                # 1. Always append raw output to O_APPEND sidecar log (up to safety cap).
                if not log_capped:
                    remaining_log = max_log_bytes - total_logged
                    if len(chunk) <= remaining_log:
                        log_fh.write(chunk)
                        total_logged += len(chunk)
                    else:
                        if remaining_log > 0:
                            log_fh.write(chunk[:remaining_log])
                            total_logged += remaining_log
                        trailer = (
                            f"\n[task-log-ssd-guard] Sidecar log capped at "
                            f"{max_log_bytes} bytes.\n"
                        ).encode("utf-8")
                        log_fh.write(trailer)
                        log_capped = True

                # 2. Forward to language_server pipe only until pipe_cap is reached.
                if not pipe_capped:
                    pipe_chunk = coalesce_cr_progress(chunk) if coalesce_cr else chunk
                    combined = utf8_pending + pipe_chunk
                    remaining_pipe = pipe_cap - pipe_sent
                    if len(combined) <= remaining_pipe:
                        decoded, utf8_pending = split_complete_utf8(
                            combined, final=False
                        )
                        if decoded:
                            encoded = decoded.encode("utf-8")
                            sys.stdout.buffer.write(encoded)
                            sys.stdout.buffer.flush()
                            pipe_sent += len(encoded)
                    else:
                        head = combined[:remaining_pipe]
                        decoded, _ = split_complete_utf8(head, final=False)
                        if decoded:
                            encoded = decoded.encode("utf-8")
                            sys.stdout.buffer.write(encoded)
                            pipe_sent += len(encoded)
                        utf8_pending = b""
                        notice = (
                            f"\n[task-log-ssd-guard] Pipe output capped at {pipe_cap} B "
                            f"to prevent O(N^2) task-*.log SSD rewrites (#1641). "
                            f"Full live O_APPEND log -> {log_path.as_posix()}\n"
                        ).encode("utf-8")
                        sys.stdout.buffer.write(notice)
                        sys.stdout.buffer.flush()
                        pipe_capped = True
        finally:
            proc.stdout.close()

        rc = proc.wait()

    if utf8_pending and not pipe_capped:
        tail_str, _ = split_complete_utf8(utf8_pending, final=True)
        if tail_str:
            sys.stdout.buffer.write(tail_str.encode("utf-8"))
            sys.stdout.buffer.flush()

    if pipe_capped:
        footer = (
            f"[task-log-ssd-guard] Process exited with code {rc} "
            f"({total_logged} B logged to {log_path.as_posix()})\n"
        ).encode("utf-8")
        sys.stdout.buffer.write(footer)
        sys.stdout.buffer.flush()

    return rc


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Antigravity PreToolUse/Stop hook preventing #1641 SSD write amplification."
    )
    sub = parser.add_subparsers(dest="mode", required=True)
    sub.add_parser("hook", help="Run as Antigravity PreToolUse / Stop JSON hook")
    p_exec = sub.add_parser(
        "exec", help="Execute wrapped command with O_APPEND sidecar log"
    )
    p_exec.add_argument("--b64", required=True, help="URL-safe base64 JSON payload")

    ns = parser.parse_args(argv)
    if ns.mode == "hook":
        raw_in = sys.stdin.read()
        result = handle_hook(raw_in)
        sys.stdout.write(json.dumps(result, ensure_ascii=False))
        sys.stdout.flush()
        return 0
    return run_exec(ns.b64)


if __name__ == "__main__":
    raise SystemExit(main())
