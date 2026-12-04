#!/usr/bin/env bash
# bootstrap.sh — idempotent bootstrap of the vibe-acp runtime (M0) + plugin installation (M1).
#
# Usable by the s6 boot of the target Hermes profile (or a verification cron). NEVER
# touches that profile's config.yaml. Non-zero exit on the first failure.
#
# Overridable variables:
#   F                    persistent root (REQUIRED — installation env)
#   PROFILE              name of the Hermes profile that consumes vibe (REQUIRED)
#   VIBE_VENV            path of the mistral-vibe venv
#   VIBE_PINNED_VERSION  pinned version for rebuilding
#   VIBE_HOME            headless vibe config directory
set -euo pipefail

F="${F:?F (persistent root) must be set}"
PROFILE="${PROFILE:?PROFILE (target Hermes profile) must be set}"
VENV="${VIBE_VENV:-$F/profiles/$PROFILE/opt/venv-vibe}"
PINNED_VERSION="${VIBE_PINNED_VERSION:-3.1.4}"
BIN="$F/bin"
PROFILE_BIN="$F/profiles/$PROFILE/bin"
export VIBE_HOME="${VIBE_HOME:-$F/profiles/$PROFILE/.vibe}"

fail() { echo "bootstrap: ERROR: $*" >&2; exit 1; }
log()  { echo "bootstrap: $*"; }

# ── 1. venv + `vibe --version` ───────────────────────────────────────────────
# The venv shebangs point to the image's embedded python
# (/opt/hermes/tools/python-<dated ver>): a toolchain bump breaks them.
# Symptom: the binary exists but no longer runs → we recreate the venv.
VIBE_BIN="$VENV/bin/vibe"
[ -x "$VIBE_BIN" ] || fail "venv missing: $VIBE_BIN (recreate: python3 -m venv $VENV && pip install mistral-vibe==$PINNED_VERSION)"
if ! "$VIBE_BIN" --version >/dev/null 2>&1; then
  log "vibe --version fails (broken shebangs?) → rebuilding the venv (~2-3 min on FUSE)"
  command -v python3 >/dev/null || fail "python3 not found to recreate the venv"
  python3 -m venv --clear "$VENV"
  "$VENV/bin/python" -m pip install --no-input --upgrade pip
  "$VENV/bin/python" -m pip install --no-input "mistral-vibe==$PINNED_VERSION"
  "$VIBE_BIN" --version >/dev/null || fail "venv rebuilt but vibe --version still fails"
fi
log "OK vibe: $("$VIBE_BIN" --version 2>&1)"

# ── 2. PATH symlinks (created/repaired if missing or broken) ────────────────
for bindir in "$BIN" "$PROFILE_BIN"; do
  mkdir -p "$bindir"
  for exe in vibe vibe-acp vibe-app-server; do
    target="$VENV/bin/$exe"
    link="$bindir/$exe"
    [ -f "$target" ] || fail "binary missing from the venv: $target"
    if [ -L "$link" ] && [ -x "$link" ] && [ "$(readlink -f "$link")" = "$(readlink -f "$target")" ]; then
      continue  # already fine
    fi
    rm -f "$link"
    ln -s "$target" "$link"
    log "symlink: $link -> $target"
    [ -x "$link" ] || fail "symlink $link not working"
  done
done

# ── 3. $VIBE_HOME + minimal config.toml (telemetry off) ─────────────────────
mkdir -p "$VIBE_HOME"
CONFIG="$VIBE_HOME/config.toml"
if [ ! -f "$CONFIG" ]; then
  cat > "$CONFIG" <<'TOML'
# Minimal vibe config — hermes-vibe-acp bootstrap (headless, never `vibe --setup`).
# Field verified against the vibe 3.1.4 schema:
#   site-packages/vibe/core/config/vibe_schema.py → enable_telemetry: bool = True
# (and vibe/core/config/_telemetry_off_only.py: a profile config can turn
# telemetry off, never on — so `false` here is honoured).
enable_telemetry = false
TOML
  log "created: $CONFIG"
else
  log "exists: $CONFIG (not overwritten)"
fi

# ── 4. key: MISTRAL_API_KEY from the environment → $VIBE_HOME/.env if present ─
# The key is NEVER displayed. If the env does not carry it, the E2E injects it via the shell.
ENVF="$VIBE_HOME/.env"
if [ -n "${MISTRAL_API_KEY:-}" ]; then
  ( umask 077; touch "$ENVF" )
  chmod 600 "$ENVF" 2>/dev/null || true
  if grep -q '^MISTRAL_API_KEY=' "$ENVF" 2>/dev/null; then
    log "$ENVF already contains MISTRAL_API_KEY (kept)"
  else
    printf 'MISTRAL_API_KEY=%s\n' "$MISTRAL_API_KEY" >> "$ENVF"
    log "MISTRAL_API_KEY copied from the env to $ENVF (never displayed)"
  fi
else
  log "no MISTRAL_API_KEY in the env → $ENVF not created (the E2E will inject it)"
fi

# ── 5. smoke: vibe-acp --help via the $F/bin PATH ───────────────────────────
PATH="$BIN:$PATH" vibe-acp --help >/dev/null 2>&1 || fail "vibe-acp --help fails via $BIN"
log "OK vibe-acp resolved via $BIN"

# ── 6. plugin installation (idempotent) into every home that scans for it ───
# $F/plugins/model-providers        : HERMES_HOME home at the F root
# $F/profiles/$PROFILE/plugins/…    : target profile on the F side
# $D/profiles/$PROFILE/plugins/…    : target profile on the $D side (live root of
#                                     HERMES_HOME=/opt/data processes; one-way
#                                     FUSE→ext4 sync possible → install there too)
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
D="${D:-/opt/data}"
if [ -f "$REPO/plugin.yaml" ] && [ -f "$REPO/__init__.py" ]; then
  for base in "$F" "$F/profiles/$PROFILE" "$D/profiles/$PROFILE"; do
    DEST="$base/plugins/model-providers/vibe-acp"
    mkdir -p "$DEST"
    for f in plugin.yaml __init__.py; do
      if ! cmp -s "$REPO/$f" "$DEST/$f" 2>/dev/null; then
        cp "$REPO/$f" "$DEST/$f"
        log "plugin installed: $DEST/$f"
      fi
    done
  done
else
  log "WARNING: plugin.yaml/__init__.py missing from $REPO — plugin not installed"
fi

log "bootstrap finished."
