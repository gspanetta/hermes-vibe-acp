#!/usr/bin/env bash
# Installs (idempotently) the repo's M3 vibe config into $VIBE_HOME.
# Environment variables (no internal path/id hard-coded in the repo):
#   VIBE_HOME          vibe config directory (REQUIRED; vibe default: $HOME/.vibe)
#   VIBE_ACP_MODEL     id of the economy model, session default (REQUIRED)
#   VIBE_REVIEW_MODEL  id of the second model exposed in the picker (REQUIRED)
#   VIBE_REVIEW_AGENT_MODEL  id used by the reviewer agent (default: VIBE_ACP_MODEL)
# Copies: config.toml, agents/{builder,reviewer}.toml, hooks/revgate-hook.py;
# hooks.toml with the placeholders replaced by the env values.
# No restart required: vibe re-reads config/hooks/agents on every session.
set -euo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
: "${VIBE_HOME:?"VIBE_HOME required (vibe config directory)"}"
: "${VIBE_ACP_MODEL:?"VIBE_ACP_MODEL required (economy model, default)"}"
: "${VIBE_REVIEW_MODEL:?"VIBE_REVIEW_MODEL required (reviewer model)"}"
SRC="$REPO/assets/vibe"

[ -d "$VIBE_HOME" ] || { echo "VIBE_HOME not found: $VIBE_HOME" >&2; exit 1; }
mkdir -p "$VIBE_HOME/agents" "$VIBE_HOME/hooks"

RV_MODEL="${VIBE_REVIEW_AGENT_MODEL:-$VIBE_ACP_MODEL}"
sub() { sed -e "s|__VIBE_HOME__|$VIBE_HOME|g" \
           -e "s|__VIBE_ACP_MODEL__|$VIBE_ACP_MODEL|g" \
           -e "s|__VIBE_REVIEW_MODEL__|$VIBE_REVIEW_MODEL|g" \
           -e "s|__VIBE_REVIEW_AGENT_MODEL__|$RV_MODEL|g" "$1"; }

sub "$SRC/config.toml" > "$VIBE_HOME/config.toml"
sub "$SRC/agents/builder.toml" > "$VIBE_HOME/agents/builder.toml"
sub "$SRC/agents/reviewer.toml" > "$VIBE_HOME/agents/reviewer.toml"
sub "$SRC/agents/worker.toml" > "$VIBE_HOME/agents/worker.toml"
cp "$SRC/hooks/revgate-hook.py" "$VIBE_HOME/hooks/revgate-hook.py"
sub "$SRC/hooks.toml" > "$VIBE_HOME/hooks.toml"

# Local TOML validation (tomllib, like vibe) — an invalid repo shows up here,
# not at the first session/new.
python3 - "$VIBE_HOME" <<'PY'
import sys, tomllib
root = sys.argv[1]
for f in (f"{root}/config.toml", f"{root}/hooks.toml",
          f"{root}/agents/builder.toml", f"{root}/agents/reviewer.toml",
          f"{root}/agents/worker.toml"):
    with open(f, "rb") as fh:
        tomllib.load(fh)
    print("TOML OK:", f)
PY
echo "M3 vibe config installed in $VIBE_HOME"
