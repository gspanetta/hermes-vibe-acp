# SPEC — hermes-vibe-acp

Hermes plugin (model-provider) that drives **Mistral Vibe CLI** as its coding brain
via **ACP** (Agent Client Protocol, stdio JSON-RPC).

Invariants: **Hermes** (orchestrator) ↔ **ACP** (transport) ↔ **Vibe** (executor).
Everything else is configurable: models, paths, review policy.

## Architecture

```
Hermes profile                      vibe-acp (subprocess stdio)
  provider `vibe-acp`  ─ JSON-RPC ─►  ACP agent = Vibe CLI
  - system prompt injected               - builder/reviewer agents (TOML)
    into the ACP System block            - hooks.toml (review gate)
  - bridged agent-level tools            - optional skills / MCP
  - model picker <- configOptions        - auth via env (API key)
```

## Configuration interface (environment variables)

| Variable | Default | Role |
|---|---|---|
| `HERMES_VIBE_ACP_COMMAND` / `HERMES_VIBE_ACP_ARGS` | `vibe-acp` / none | command/args override for the ACP subprocess (otherwise `vibe-acp` from `PATH`) |
| `VIBE_ACP_BIN` | — | binary used by `discover_models` when `HERMES_VIBE_ACP_COMMAND` is unset, and by the tests |
| `VIBE_HOME` | `~/.vibe` | Vibe config directory (key: `$VIBE_HOME/.env`) |
| `MISTRAL_API_KEY` | — | API key; optional if vibe already knows one (`$VIBE_HOME/.env` or the OS keychain entry written by vibe's own login). The subprocess's one is authoritative |
| `VIBE_ACP_KEY_ENV` | `MISTRAL_VIBE_API_KEY` | name of an env var holding a CLI-plan key; if set, it is passed to vibe as `MISTRAL_API_KEY` |
| `VIBE_ACP_MODEL` | — | id of the economy model (session default) |
| `VIBE_REVIEW_MODEL` | — | id of the review model |
| `VIBE_ACP_TOOLS` | agent-level allowlist | Hermes tools exposed to vibe via the text bridge: `all`, `none` or a csv list (`memory,todo,…`); never bash by default (vibe has its own shell) |
| `VIBE_ACP_APPROVAL` | `cancel` | policy for incoming `session/request_permission`: `cancel` (replies cancelled, never hangs), `allowlist` (via `VIBE_ACP_APPROVAL_ALLOWLIST`), `allow` (allow_once first) |
| `VIBE_ACP_APPROVAL_ALLOWLIST` | `read,search,fetch` | tokens compared against the kind/title of the tracked event and the `_meta.required_permissions` invocation patterns |
| `VIBE_ACP_DISCOVER_TIMEOUT` | `60` | cap (s) for the picker's live catalogue (`configOptions` via `session/new`, no inference) |
| `VIBE_ACP_MAX_TURN_S` | `480` | watchdog per turn (s); a turn that runs longer is killed (`0` = off) |
| `VIBE_VENV` / `VIBE_PINNED_VERSION` | — | install bootstrap target |
| `VIBE_FAST` | unset | `1` = bypasses the review gate |
| `F` | required | persistent root for `scripts/bootstrap.sh` |

No model name, install path or infra choice is hard-coded:
the `assets/vibe/` templates use `__VIBE_*__` placeholders resolved by
`scripts/install-vibe-config.sh`.

## Provided Vibe configuration (templates)

- `assets/vibe/config.toml`: custom provider + two models (economy / review) via
  `[[providers]]`/`[[models]]`, `enable_telemetry=false`.
- `assets/vibe/agents/builder.toml`: main agent (writes).
- `assets/vibe/agents/reviewer.toml`: **read-only** subagent
  (`enabled_tools = [read_file, grep]`).
- `assets/vibe/hooks.toml` + `assets/vibe/hooks/revgate-hook.py`: `post_agent`
  review gate (see `docs/REVIEW-GATE.md`).
- `scripts/revgate-init.sh`: initialises the criteria/verdicts directory.

## Milestones & acceptance criteria (plugin scope)

- **M1 — Provider & single turn** ✅: `kind: model-provider` plugin
  (`external_process`, `base_url: acp://vibe`) registered and visible in the picker;
  single-turn prompt via ACP answers; without a key → explicit error quoting
  `-32000 Missing API key` in ~5 s (no hang). `tests/e2e_vibe_acp.py`.
- **M2 — Tooling bridge & sessions** ✅: allowlist of agent-level tools
  forwarded to vibe (`VIBE_ACP_TOOLS`, default = memory/todo/skills, never
  bash — vibe has its own shell); projection of incoming `tool_call`/`tool_call_update`
  as "already completed" history rows
  (`hermes_projected_messages` + iteration counter, junie/codex pattern);
  approval policy `VIBE_ACP_APPROVAL` = `cancel` (headless default:
  replies `cancelled`, never hangs) | `allowlist` | `allow`; mapping of
  `configOptions` (configId `model`) → picker via `discover_models` (live, no
  inference), `fallback_models` env fallback, and `session/set_config_option` applied
  when `--model` passes an id known to vibe. `tests/e2e_tools.py` (offline stub
  + real `--live` scenario).
- **M3 — Builder/reviewer templates + gate** ✅: config + agents + hooks shipped as
  templates, validated by the vibe loader (`load_hooks_file`, `AgentProfile.from_toml`),
  ACP test: `VIBE_FAST=1` passes without review; without a verdict, the hook denies and forces
  the review (limit: 3 retries/turn, see pitfalls). `tests/e2e_review_gate.py`.
- **M4 — Docs & packaging** (partial): README/SETUP/REVIEW-GATE ✅; CI + automated
  tests over a matrix of vibe versions = to do.
- **M5 — Compat** (to do): test against ≥2 minor versions of vibe; documented
  upgrade policy.

## Verified facts & pitfalls (vibe 3.1.4, ACP)

- Framing: newline-delimited JSON-RPC over stdio (no Content-Length headers).
- `initialize` succeeds **without a key**; `session/new` without a key → `-32000 Missing API
  key for mistral provider` and the **process survives** (never wait for it to die).
- `authMethods` only advertises `browser-auth` (unsuitable for headless) → the headless path
  is `MISTRAL_API_KEY` (subprocess env, `$VIBE_HOME/.env`, or the OS keychain entry
  `ai.mistral.vibe` that vibe's own login writes — seen in vibe 3.0.2).
- Model selection: only `session/set_config_option` `configId="model"`.
- Hooks: stdin JSON `{hook_event_name, session_id, transcript_path, cwd,
  agent_name, turn_id, response_text}`; reply exit 0 + `{decision, reason,
  system_message}`.
- **`strict=true` is rejected on `post_agent`** by the loader → fail-closed is carried
  by the hook script (any internal exception = deny, never exit≠0 which would make it
  *accept*).
- `post_agent` cannot block indefinitely: **3 retries/turn** then
  forced acceptance (`_MAX_POST_AGENT_RETRIES`). Hardening against bypass
  goes through a `post_llm` hook.
- No `ls` tool in 3.1.4 (bash-only) → reviewer limited to `read_file`+`grep`.
- Cold start on slow network storage: `initialize` timeout ≥ 30 s recommended.
- The plugin targets Hermes >= 0.23.3 (generic `ACPClient`, `create_client` seam
  for external ACP providers).

## Layout

```
plugin.yaml  __init__.py          # Hermes provider (M1)
scripts/bootstrap.sh              # idempotent runtime install (venv + symlinks)
scripts/install-vibe-config.sh    # resolves __VIBE_*__ placeholders -> $VIBE_HOME
scripts/revgate-init.sh           # init gate criteria/verdicts
assets/vibe/                      # vibe config templates (agents, hooks)
docs/REVIEW-GATE.md               # gate contract
tests/acp_probe.py                # stdlib ACP probe (no deps)
tests/stub_vibe_agent.py          # fake ACP agent (offline M2 evidence, no deps)
tests/e2e_vibe_acp.py             # single-turn E2E
tests/e2e_tools.py                # M2 E2E: tooling/approvals/projection (stub + --live)
tests/e2e_review_gate.py          # builder/reviewer gate E2E
```
