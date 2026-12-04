# SETUP

## Prerequisites

- Hermes >= 0.23.3 (generic ACP client `ACPClient`).
- Python 3.12+ for the vibe runtime venv.
- A Mistral key that vibe can find. If you already logged in with `vibe` itself,
  nothing else is needed: vibe stores the key in the OS keychain (service
  `ai.mistral.vibe`) and `vibe-acp` reads it from there. Otherwise provide
  `MISTRAL_API_KEY` (environment or `$VIBE_HOME/.env`).

## 1. Install the vibe runtime

```bash
export F=$HOME/.local/share/hermes-vibe-acp   # everything that must persist
export VIBE_PINNED_VERSION=3.1.4
bash scripts/bootstrap.sh
```

Idempotent: recreates the venv (`$VIBE_VENV`), repairs the symlinks, creates
`$VIBE_HOME/config.toml`. Hook it into your boot mechanism (systemd unit,
container entrypoint, verification cron).

## 2. Configure vibe (headless)

```bash
export VIBE_HOME=$F/.vibe
export VIBE_ACP_MODEL=<economy-model-id>
export VIBE_REVIEW_MODEL=<review-model-id>
export MISTRAL_API_KEY=***           # only if vibe has no key yet (keychain or $VIBE_HOME/.env)
bash scripts/install-vibe-config.sh
```

`install-vibe-config.sh` resolves the `__VIBE_*__` placeholders of the
`assets/vibe/` templates into `$VIBE_HOME/`. It **overwrites** an existing
`$VIBE_HOME/config.toml`, so back yours up first. No browser required: ACP reads the key
from the subprocess environment, `$VIBE_HOME/.env` or the OS keychain.

## 3. Register the provider in Hermes

Copy this directory into `$HERMES_HOME/plugins/model-providers/vibe-acp/`
(or `$HERMES_HOME/profiles/<profile>/plugins/model-providers/vibe-acp/` per profile).
The provider shows up in the picker (`--provider vibe-acp`).

Variables consumed by the plugin: `HERMES_VIBE_ACP_COMMAND` +
`HERMES_VIBE_ACP_ARGS` (otherwise `vibe-acp` from `PATH`), `VIBE_HOME`,
`MISTRAL_API_KEY` (optional, see prerequisites); tooling/approvals bridge:
`VIBE_ACP_TOOLS`, `VIBE_ACP_APPROVAL`, `VIBE_ACP_APPROVAL_ALLOWLIST`,
`VIBE_ACP_DISCOVER_TIMEOUT` (full table in SPEC.md).

Approval policy (headless): by default the plugin replies `cancelled` to
every `session/request_permission` request from vibe — a risky tool never runs
without explicit consent, and the turn closes cleanly (never hangs).
To let vibe work unsupervised: `VIBE_ACP_APPROVAL=allow`, or
`allowlist` with targeted tokens (`VIBE_ACP_APPROVAL_ALLOWLIST=read,search`).

## 4. Review gate (optional)

```bash
bash scripts/revgate-init.sh        # creates the criteria/verdicts directory
# edit criteria.md, run vibe via Hermes; VIBE_FAST=1 to bypass
```

Full contract and known limits: docs/REVIEW-GATE.md and the
"Verified facts & pitfalls" section of SPEC.md.
