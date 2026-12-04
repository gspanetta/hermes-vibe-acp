#!/usr/bin/env bash
# Initialises (or re-initialises) the M3 review gate in REVGATE_DIR (default /tmp/revgate).
# Usage:
#   scripts/revgate-init.sh                       # default criteria (hello.txt demo)
#   scripts/revgate-init.sh "criterion line 1" "criterion line 2"
#   CRITERIA_FILE=/path/criteria.md scripts/revgate-init.sh
# Effects: writes criteria.md, deletes review-verdict.json, (re)creates the marker
# review-verdict.json.stale → any older verdict is rejected by the hook.
set -euo pipefail
GATE_DIR="${REVGATE_DIR:-/tmp/revgate}"
mkdir -p "$GATE_DIR"

if [ -n "${CRITERIA_FILE:-}" ]; then
  cp "$CRITERIA_FILE" "$GATE_DIR/criteria.md"
elif [ "$#" -gt 0 ]; then
  printf '%s\n' "$@" > "$GATE_DIR/criteria.md"
else
  printf '%s\n' "the file /tmp/revgate/hello.txt exists and contains the word hello" > "$GATE_DIR/criteria.md"
fi

rm -f "$GATE_DIR/review-verdict.json"
date -u +%Y-%m-%dT%H:%M:%SZ > "$GATE_DIR/review-verdict.json.stale"
echo "revgate initialised in $GATE_DIR:"
sed 's/^/  - /' "$GATE_DIR/criteria.md"
