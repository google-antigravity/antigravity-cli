#!/bin/bash
set -euo pipefail

# Extract fields from JSON payload on stdin using NUL delimiters (avoiding eval)
STATE="idle"
CWD=""
{
  IFS= read -r -d '' STATE && IFS= read -r -d '' CWD
} < <(
  jq -j '
    (.agent_state // "idle"), "\u0000",
    (.workspace.current_dir // ""), "\u0000"
  ' 2>/dev/null
) || { STATE="idle"; CWD=""; }

# Try to extract CitC workspace name from CWD
if [ -n "$CWD" ]; then
  if [[ "$CWD" =~ /google/src/cloud/[^/]+/([^/]+) ]]; then
    WORKSPACE="${BASH_REMATCH[1]}"
  elif [[ "$CWD" == */ || "$CWD" == *$'\n' ]]; then
    # Preserve basename's handling of trailing slashes and command substitution's
    # removal of trailing newlines.
    WORKSPACE=$(basename -- "$CWD")
  else
    WORKSPACE=${CWD##*/}
  fi
else
  WORKSPACE="unknown"
fi

# Map state to emoji
case "$STATE" in
  initializing) EMOJI="🚀" ;;
  idle)         EMOJI="😴" ;;
  thinking)     EMOJI="🤔" ;;
  working)      EMOJI="🏃" ;;
  tool_use)     EMOJI="🛠️" ;;
  *)            EMOJI="🤖" ;;
esac

TITLE="$EMOJI $STATE | $WORKSPACE"

printf '%s\n' "$TITLE"
