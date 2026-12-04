# M3 review gate — builder / reviewer / post_agent hook

## Actual mechanics, verified (vibe 3.1.4)

- **Config** (`$VIBE_HOME/config.toml`, installed by `scripts/install-vibe-config.sh`
  from the `assets/vibe/` templates, model ids supplied via the env
  `VIBE_ACP_MODEL` / `VIBE_REVIEW_MODEL`): `[[providers]]`/`[[models]]`,
  `active_model`, `default_agent`, `default_approval_policy`, `enable_telemetry`.
- **Builder**: main agent (`default_agent = "builder"`,
  `$VIBE_HOME/agents/builder.toml`); its `instructions` carry the
  end-of-task protocol (mandatory review, including waiting for the subagent to finish).
- **Reviewer**: `$VIBE_HOME/agents/reviewer.toml` with `agent_type = "subagent"`
  → exposed to the parent as a subagent type (`vibe/app_server/_agent_types.py`),
  launched via the spawn tool (`task`/`agents.spawn`). Read-only:
  `enabled_tools = ["read_file", "grep"]` → the ceiling (`rust_agent_tool_ceiling`)
  denies write/edit/bash/subagents to the child. There is no standalone `ls` tool
  in 3.1.4 (`ls` is a bash command); exploration goes through read_file/grep.
- **Gate**: `$VIBE_HOME/hooks.toml`, `post_agent` hook, `match = "main"`
  (the root agent, never subagents). stdin = JSON `{hook_event_name,
  session_id, transcript_path, cwd, agent_name, turn_id, response_text}`;
  reply = exit 0 + stdout `{"decision": "allow"|"deny", "reason", …}`.
  `deny` ⇒ the harness requests a revision (retry, budget of **3 per turn**,
  `_MAX_POST_AGENT_RETRIES`, then forced acceptance).

## Pitfalls verified in the 3.1.4 code

1. **`strict = true` is forbidden on `post_agent`** (`STRICT_HOOK_TYPES` in
   `vibe/core/hooks/models.py`: pre_tool/post_tool/pre_agent/pre_llm/post_llm).
   A post_agent hook marked strict is **invalidated and ignored** by the loader.
2. **post_agent cannot fail in blocking mode**: any execution error of the
   hook (exit≠0, timeout, non-JSON stdout) makes the turn be **accepted**.
   Fail-closed is therefore carried by `hooks/revgate-hook.py`: any internal
   exception produces `deny` with exit 0; the script never exits non-zero.
3. After 3 retries of the same turn, the turn is **forced**: the gate blocks the
   conclusion but cannot wedge a session. A model can therefore exhaust the
   budget by refusing to call the reviewer (tested case); any further
   hardening goes through a strict `post_llm` hook or a control outside vibe.

## Usage

```bash
VIBE_HOME=… VIBE_ACP_MODEL=<model-id> VIBE_REVIEW_MODEL=<model-id> \
  scripts/install-vibe-config.sh          # idempotent (TOML validation included)
scripts/revgate-init.sh "criterion 1" "criterion 2"   # (re)arms the gate (REVGATE_DIR, default /tmp/revgate)
VIBE_ACP_BIN=<vibe-acp> MISTRAL_API_KEY=*** python3 tests/e2e_review_gate.py --scenario A
# scenarios: A (hostile, gate closed) | A2 (cooperative, full path) | B (VIBE_FAST=1)
```

Evidence: `$REVGATE_DIR/hook.log` (timestamped decisions), `review-verdict.json`
(sha256 of the criteria + per-criterion checks + verdict), raw ACP frames
(`tests/frames-m3-*.jsonl`, outside git).

## Escape hatch

`VIBE_FAST=1` in the environment of `vibe-acp` (and hence of the hook) ⇒ immediate allow,
0 reviewer calls. For one-shots where review is not wanted.

## Known limitation

The verdict is written by the parent (the read-only reviewer cannot write):
the hook checks freshness, coverage and the criteria hash, not the identity of
the author of the JSON. A procedural control, not cryptographic security.
