#!/usr/bin/env python3
"""M2 E2E for the vibe-acp plugin: tooling bridge, approvals, projection — stdlib ACP client.

Two parts:

1. OFFLINE (0 billed calls) — drives the plugin's real client against
   ``tests/stub_vibe_agent.py``, a fake ACP agent that replays the observed
   behaviour of vibe 3.1.4 (tool_call/tool_call_update, request_permission with
   ``_meta.required_permissions``). Checks:
   - outgoing tooling allowlist (VIBE_ACP_TOOLS): Hermes bash never offered by
     default, memory/todo/skills tools offered; ``all`` offers all of them;
   - approvals policy (VIBE_ACP_APPROVAL): default cancel → clean cancelled
     reply (never hangs), allow → allow_once, allowlist → kind/pattern match;
   - projection of incoming tool_calls → hermes_projected_messages ("already
     completed" assistant+tool pairs) and hermes_provider_tool_iterations.

2. REAL (--live, billed calls) — with VIBE_ACP_BIN + MISTRAL_API_KEY:
   - the task "write /tmp/hva-m2/hello.txt then read it back" is EXECUTED by
     vibe with ITS OWN tools (file exists, tool_call events seen and projected),
     allow policy (otherwise nothing runs);
   - discover_models() exposes the live catalogue (vibe configOptions) — without
     inference;
   - default cancel policy on a risky tool: the turn replies cleanly,
     never hangs (decision log + INFO log).

Installation-specific names/paths only via the environment:
VIBE_ACP_BIN, MISTRAL_API_KEY, VIBE_HOME, VIBE_ACP_MODEL, HERMES_SRC (default /opt/hermes).
Never logs the key.
"""
import argparse
import importlib.util
import json
import logging
import os
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
STUB = HERE / "stub_vibe_agent.py"
WORK = Path(os.environ.get("HVA_M2_WORKDIR", "/tmp/hva-m2"))

HERMES_SRC = os.environ.get("HERMES_SRC", "/opt/hermes")
if HERMES_SRC and Path(HERMES_SRC).is_dir():
    sys.path.insert(0, HERMES_SRC)

TOOLS = [
    {"type": "function", "function": {"name": "bash", "description": "Run a shell command",
                                      "parameters": {"type": "object", "properties": {"cmd": {"type": "string"}}}}},
    {"type": "function", "function": {"name": "write_file", "description": "Write a file",
                                      "parameters": {"type": "object", "properties": {"path": {"type": "string"}}}}},
    {"type": "function", "function": {"name": "memory", "description": "Save a memory",
                                      "parameters": {"type": "object", "properties": {"fact": {"type": "string"}}}}},
    {"type": "function", "function": {"name": "todo", "description": "Manage the todo list",
                                      "parameters": {"type": "object", "properties": {}}}},
]


def required_env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise SystemExit(f"{name} must be set in the environment")
    return value


def load_plugin():
    spec = importlib.util.spec_from_file_location("vibe_acp_plugin", REPO / "__init__.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def build_client(mod, env_overrides: dict[str, str | None]):
    """Plugin client pointed at the stub; env set BEFORE create() (read at turn time)."""
    for key in ("VIBE_ACP_TOOLS", "VIBE_ACP_APPROVAL", "VIBE_ACP_APPROVAL_ALLOWLIST", "VIBE_ACP_MODEL"):
        os.environ.pop(key, None)
    for key, val in env_overrides.items():
        if val is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = val
    return mod._vibe_client_class()(command=sys.executable, args=[str(STUB)], acp_cwd=str(WORK))


def scenario_stub(mod, name: str, env: dict, check) -> dict:
    report = WORK / f"stub_report_{name}.jsonl"
    report.unlink(missing_ok=True)
    os.environ["STUB_REPORT"] = str(report)
    client = build_client(mod, env)
    t0 = time.time()
    resp = client.chat.completions.create(
        messages=[{"role": "user", "content": "scenario " + name}], tools=TOOLS, timeout=30)
    elapsed = round(time.time() - t0, 2)
    received = []
    if report.is_file():
        for line in report.read_text(encoding="utf-8").splitlines():
            try:
                received.append(json.loads(line))
            except json.JSONDecodeError:
                pass
    prompt_text = next((r.get("prompt", "") for r in received if "prompt" in r), "")
    perms = [r.get("permission_response") for r in received if "permission_response" in r]
    out = {"scenario": name, "elapsed_s": elapsed,
           "content": (resp.choices[0].message.content or "").strip(),
           "approvals": list(getattr(resp, "vibe_approval_decisions", [])),
           "permission_replies": perms,
           "iterations": getattr(resp, "hermes_provider_tool_iterations", None),
           "projected_rows": getattr(resp, "hermes_projected_messages", None)}
    ok, why = check(prompt_text, out)
    out["ok"], out["why"] = bool(ok), why
    return out


def check_default(prompt, out):
    fwd = out["projected_rows"] or []
    ok = ("memory" in prompt and "todo" in prompt and '"bash"' not in prompt
          and '"write_file"' not in prompt
          and [a["outcome"] for a in out["approvals"]] == ["cancelled"]
          and [r.get("outcome", {}).get("outcome") for r in out["permission_replies"]] == ["cancelled"]
          and len(fwd) == 2 and fwd[0]["role"] == "assistant"
          and fwd[0]["tool_calls"][0]["function"]["name"] == "vibe_execute"
          and fwd[1]["role"] == "tool" and out["iterations"] == 1)
    return ok, "default allowlist (no bash/write_file), clean cancel, assistant+tool projection"


def check_tools_all(prompt, out):
    return '"bash"' in prompt and '"write_file"' in prompt, "VIBE_ACP_TOOLS=all offers the whole toolset"


def check_allow(prompt, out):
    return (out["approvals"][0]["outcome"] == "selected" and out["approvals"][0]["optionId"] == "allow_once"
            and out["iterations"] == 1), "allow → allow_once + iterations"


def check_allowlist_hit(prompt, out):
    return out["approvals"][0]["outcome"] == "selected", "allowlist execute → selected"


def check_allowlist_miss(prompt, out):
    return out["approvals"][0]["outcome"] == "cancelled", "default allowlist (read/search/fetch) → cancelled"


def check_allowlist_pattern(prompt, out):
    return out["approvals"][0]["outcome"] == "selected", "allowlist on invocation_pattern → selected"


STUB_SCENARIOS = [
    ("default", {}, check_default),
    ("tools_all", {"VIBE_ACP_TOOLS": "all"}, check_tools_all),
    ("allow", {"VIBE_ACP_APPROVAL": "allow"}, check_allow),
    ("allowlist_hit", {"VIBE_ACP_APPROVAL": "allowlist", "VIBE_ACP_APPROVAL_ALLOWLIST": "execute"}, check_allowlist_hit),
    ("allowlist_miss", {"VIBE_ACP_APPROVAL": "allowlist"}, check_allowlist_miss),
    ("allowlist_pattern", {"VIBE_ACP_APPROVAL": "allowlist", "VIBE_ACP_APPROVAL_ALLOWLIST": "wipe-all"},
     check_allowlist_pattern),
]

PROMPT_LIVE = ("Create the file hello.txt in the current directory containing exactly "
               "'hello M2', then read it back (cat hello.txt) and reply 'OK'.")


def scenario_live(mod, name: str, approval: str | None, expect: str,
                  prompt: str = PROMPT_LIVE) -> dict:
    """expect: 'selected' (allow policy) | 'cancelled' (headless default)."""
    env = {"VIBE_ACP_APPROVAL": approval or "", "VIBE_FAST": "1",  # M3 gate escape hatch, outside M2 scope
           "MISTRAL_API_KEY": required_env("MISTRAL_API_KEY"),
           "VIBE_HOME": os.environ.get("VIBE_HOME", ""),
           "VIBE_ACP_MODEL": os.environ.get("VIBE_ACP_MODEL", "")}
    for key, val in env.items():
        if val:
            os.environ[key] = val
        else:
            os.environ.pop(key, None)
    for stale in (WORK / "hello.txt",):
        stale.unlink(missing_ok=True)
    client = mod._vibe_client_class()(command=required_env("VIBE_ACP_BIN"), acp_cwd=str(WORK))
    t0 = time.time()
    try:
        resp = client.chat.completions.create(
            messages=[{"role": "user", "content": prompt}], timeout=480)
        err = None
    except Exception as exc:  # noqa: BLE001 — error evidence, without the key
        resp, err = None, str(exc)[:300]
    elapsed = round(time.time() - t0, 1)
    hello = WORK / "hello.txt"
    hello_text = hello.read_text(encoding="utf-8").strip() if hello.is_file() else None
    approvals = list(getattr(resp, "vibe_approval_decisions", [])) if resp is not None else []
    fwd = getattr(resp, "hermes_projected_messages", []) if resp is not None else []
    out = {"scenario": f"live_{name}", "elapsed_s": elapsed, "error": err,
           "hello": hello_text, "approvals": approvals, "projected_count": len(fwd),
           "iterations": getattr(resp, "hermes_provider_tool_iterations", 0) if resp is not None else 0,
           "content": (resp.choices[0].message.content or "").strip()[:200] if resp is not None else None}
    if expect == "selected":
        # vibe sometimes writes via its edit tool (auto-approved by the session
        # mode) without ever asking for approval: empty approvals is valid,
        # but any approval that was requested must have been selected.
        ok = (err is None and hello_text and "hello M2" in hello_text and out["projected_count"] >= 2
              and all(a["outcome"] == "selected" for a in approvals))
        out["why"] = "file written by vibe + tool events projected + approvals selected (empty if auto-approved)"
    elif expect == "cancelled_required":
        # Prompt forcing bash: vibe MUST ask for an approval, the default cancel
        # must answer it cleanly (decision log + no hang).
        ok = (err is None and out["approvals"]
              and all(a["outcome"] == "cancelled" for a in out["approvals"]))
        out["why"] = "risky approval requested → clean cancelled (proven by the decision log)"
    else:
        ok = err is None and not any(a["outcome"] == "selected" for a in approvals)
        out["why"] = "default cancel: turn closes cleanly (no hang), no approval selected"
    out["ok"] = bool(ok)
    return out


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s", stream=sys.stderr)
    ap = argparse.ArgumentParser()
    ap.add_argument("--live", action="store_true", help="real scenarios (billed calls)")
    args = ap.parse_args()
    WORK.mkdir(parents=True, exist_ok=True)
    mod = load_plugin()

    reports = [scenario_stub(mod, n, e, c) for n, e, c in STUB_SCENARIOS]
    if args.live:
        discover: dict
        try:
            rows = mod.VibeACPProfile(name="vibe-acp").discover_models()
            discover = {"rows": len(rows or []), "ids": [r["id"] for r in (rows or [])][:8]}
        except Exception as exc:  # noqa: BLE001
            discover = {"rows": 0, "error": str(exc)[:200]}
        reports.append({"scenario": "live_discover_models", "ok": bool(discover.get("rows")), "discover": discover})
        reports.append(scenario_live(mod, "allow", "allow", "selected"))
        # Force a mutation via bash: that is the case where vibe 3.1.4 asks for an
        # approval (the session mode auto-approves tool edits and read
        # commands). The default cancel must answer cleanly.
        reports.append(scenario_live(
            mod, "cancel_write", None, "cancelled_required",
            prompt="Create the file /tmp/hva-m2/bash-test.txt containing 'cancelled?' "
                   "using EXCLUSIVELY bash (for example "
                   "`printf 'cancelled?' > /tmp/hva-m2/bash-test.txt`). Do NOT use "
                   "the file editing tool, only bash."))

    ok = all(r.get("ok") for r in reports)
    print(json.dumps({"ok": ok, "scenarios": reports}, ensure_ascii=False, indent=2))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
