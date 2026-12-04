# =============================================================================
# hermes-vibe — vibe runtime image (CLI `mistral-vibe` 3.2.0 + `vibe-acp`)
# consumed by this repository's `vibe-acp` model-provider plugin.
# -----------------------------------------------------------------------------
# SELF-CONTAINED image, not coupled to a Hermes image: `FROM python:3.12-slim`,
# dedicated venv under /opt/hermes-vibe. It contains ONLY the runtime and the
# repository's versioned assets — no key, no profile-specific config.
#
# Published reference: marty314/hermes-vibe:v3.2.0 (Docker Hub). It is
# dropped onto a PVC by a `seed-vibe` initContainer (seed-if-missing) on the
# infra k8s.git side (hermes/values-agent.yaml); this repository does not duplicate
# those manifests. Upstream build (kaniko): hermes/vibe-image/ in the same infra repo.
#
# Build context = repository ROOT (the COPYs read assets/ and the plugin):
#   docker build -f image/Dockerfile -t marty314/hermes-vibe:v3.2.0 .
#   bash image/build-local.sh          # same thing, tag derived from the pin below
#
# No `ENV VIBE_HOME`: the config and the key belong to the consumer's
# volume (the profile's $VIBE_HOME). A value here would trap logs, sessions
# and plugins in the image layer (root, not writable at runtime).
# No key-selection wrapper: this repository does not version one
# (the infra image ships its `vibe-acp-keymap`) — nothing is invented here.
# =============================================================================
FROM python:3.12-slim

# 1) Dedicated venv + EXACT pin of the CLI. The wheel publishes three console_scripts:
#    vibe, vibe-acp, vibe-app-server — `vibe-acp` is the binary launched as a
#    subprocess by the provider, its absence must break the build, not the
#    first session.
RUN set -eux; \
    python -m venv /opt/hermes-vibe/venv; \
    /opt/hermes-vibe/venv/bin/python -m pip install --no-cache-dir --no-input --upgrade pip; \
    /opt/hermes-vibe/venv/bin/python -m pip install --no-cache-dir --no-input "mistral-vibe==3.2.0"; \
    test -x /opt/hermes-vibe/venv/bin/vibe-acp; \
    test -x /opt/hermes-vibe/venv/bin/vibe; \
    /opt/hermes-vibe/venv/bin/vibe --version

# 2) Minimal vibe config usable as-is (telemetry off), identical
#    to the default of scripts/bootstrap.sh §3: vibe starts without `vibe --setup`.
#    The rich config (models, agents, gate hooks) remains a TEMPLATE rendered
#    at install time by scripts/install-vibe-config.sh: the files in
#    assets/vibe/ contain __VIBE_*__ placeholders, so they are never
#    activated as-is by the image.
RUN set -eux; \
    printf '%s\n' \
      '# Minimal vibe config — telemetry off (see scripts/bootstrap.sh §3).' \
      '# The rest (models, agents, hooks) comes from the $VIBE_HOME of the profile.' \
      'enable_telemetry = false' \
      > /opt/hermes-vibe/vibe-config.toml

# 3) Versioned repository assets — the only sources, never rewritten here:
#    - assets/vibe/: templates config.toml, agents/, hooks.toml, hooks/;
#    - plugin.yaml + __init__.py: the Hermes provider itself, so that a
#      seed can install the plugin without cloning the repository.
COPY assets/vibe/ /opt/hermes-vibe/assets/vibe/
COPY plugin.yaml __init__.py /opt/hermes-vibe/plugin/vibe-acp/

# 4) End-of-build safeguards: executable binaries, pin actually
#    installed, assets present, and NO hard-coded key (neither an sk-* literal nor
#    an api_key = "…" assignment in the embedded files).
RUN set -eux; \
    test -x /opt/hermes-vibe/venv/bin/vibe-acp; \
    test -f /opt/hermes-vibe/vibe-config.toml; \
    test -f /opt/hermes-vibe/assets/vibe/config.toml; \
    test -f /opt/hermes-vibe/plugin/vibe-acp/plugin.yaml; \
    test -f /opt/hermes-vibe/plugin/vibe-acp/__init__.py; \
    v="$(/opt/hermes-vibe/venv/bin/vibe --version 2>&1 | head -1)"; \
    case "$v" in *3.2.0*) ;; *) echo "unexpected vibe --version: $v" >&2; exit 1 ;; esac; \
    if grep -REqi '(sk-[A-Za-z0-9_-]{16,}|(api_key|MISTRAL_API_KEY)[[:space:]]*=[[:space:]]*"[^"$])' \
         /opt/hermes-vibe/vibe-config.toml /opt/hermes-vibe/assets /opt/hermes-vibe/plugin; then \
      echo "hard-coded secret detected in the image" >&2; exit 1; \
    fi

# No WORKDIR outside the venv, no ENTRYPOINT: the image is a binary
# provider (the consumer chooses its executable and its $VIBE_HOME).
