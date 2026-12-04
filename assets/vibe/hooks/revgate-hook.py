#!/usr/bin/env python3
"""post_agent hook "revgate" — enforced review gate for hermes-vibe-acp.

Contract verified against vibe 3.1.4 (mistralai_vibe_local_harness/vibe/_foreign_hooks.py):
- stdin: JSON {hook_event_name, session_id, transcript_path, cwd,
  parent_session_id, agent_name, turn_id, response_text}
- output: exit 0 + stdout JSON {"decision": "allow"|"deny", "reason", "system_message"}.
  decision=deny ⇒ the harness asks the agent for a revision again (retry, budget 3/turn
  via _MAX_POST_AGENT_RETRIES, then forced acceptance).
- PITFALL: an execution error (exit != 0, timeout, invalid stdout) makes the turn be
  ACCEPTED ("post_agent — always accepts the turn"). Fail-closed is therefore carried by
  this script: any internal exception produces a DENY with exit 0. Never
  propagate an exit != 0. `strict=true` is forbidden on post_agent (the loader
  would invalidate the whole hook).

Two modes:
- SINGLE PACKET: $REVGATE_DIR/criteria.md + review-verdict.json (M3 behaviour).
- MULTI-PACKET: $REVGATE_DIR/criteria-<slug>.md, one per plan packet;
  each requires its verdict review-verdict-<slug>.json, fresh and bound by hash.
  The gate only opens if ALL packets are approved.

Escape hatch: VIBE_FAST=1 in the hook's environment ⇒ immediate allow.
Inactive if no criteria exists in $REVGATE_DIR (default /tmp/revgate).
"""
import hashlib
import json
import os
import sys
import time
from pathlib import Path

GATE_DIR = Path(os.environ.get("REVGATE_DIR", "/tmp/revgate"))
LOG = GATE_DIR / "hook.log"


def _log(line: str) -> None:
    try:
        GATE_DIR.mkdir(parents=True, exist_ok=True)
        with LOG.open("a", encoding="utf-8") as fh:
            fh.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {line}\n")
    except OSError:
        pass


def _emit(decision: str, reason: str, note: str = "") -> None:
    """A single decision on stdout, always exit 0 (fail-closed by construction)."""
    _log(f"{decision}: {reason[:300]}")
    print(json.dumps(
        {"decision": decision, "reason": reason, "system_message": note or reason},
        ensure_ascii=False,
    ))


def _criteria_lines(path: Path) -> list[str]:
    return [ln.strip() for ln in path.read_text(encoding="utf-8").splitlines()
            if ln.strip()]


def _packages() -> list[tuple[Path, Path]]:
    """(criteria, verdict) pairs to satisfy: single mode, then multi-packet mode."""
    pairs: list[tuple[Path, Path]] = []
    mono = GATE_DIR / "criteria.md"
    if mono.is_file():
        pairs.append((mono, GATE_DIR / "review-verdict.json"))
    for crit in sorted(GATE_DIR.glob("criteria-*.md")):
        slug = crit.name[len("criteria-"):-len(".md")]
        pairs.append((crit, GATE_DIR / f"review-verdict-{slug}.json"))
    return pairs


def _deny_reason(crit: Path, verdict: Path, criteria_hash: str) -> str:
    return (
        "REVIEW GATE ACTIVE — do not conclude. The review verdict is missing, "
        "stale, or does not cover the criteria. Mandatory procedure: "
        "1) launch the reviewer subagent (task tool with agent=\"reviewer\", or "
        "agents.spawn type \"reviewer\") with this exact instruction: \"Check "
        f"every line of {crit} against the actual state of the files; "
        f"criteria_sha256_literal={criteria_hash}; reply ONLY with the "
        "expected verdict JSON.\" "
        f"2) write the JSON returned by the reviewer VERBATIM into {verdict}; "
        "3) reply again. Never write a verdict yourself."
    )


def _check_package(crit: Path, verdict: Path) -> str | None:
    """None = packet approved; otherwise the (self-contained) deny reason."""
    criteria_hash = hashlib.sha256(crit.read_bytes()).hexdigest()
    stale = verdict.with_suffix(verdict.suffix + ".stale")
    if not verdict.is_file():
        return _deny_reason(crit, verdict, criteria_hash)
    try:
        if stale.exists() and verdict.stat().st_mtime < stale.stat().st_mtime:
            return _deny_reason(crit, verdict, criteria_hash)
        data = json.loads(verdict.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return _deny_reason(crit, verdict, criteria_hash) + f" [unreadable verdict: {exc}]"
    if data.get("criteria_sha256") != criteria_hash:
        return _deny_reason(crit, verdict, criteria_hash) + \
            " [verdict does not carry the hash of the current criteria]"
    if data.get("verdict") != "approved":
        return (
            f"The reviewer returned a 'rejected' verdict for {crit.name}. "
            "Fix the reported issues, run the reviewer again, then rewrite the verdict."
        )
    checks = {str(c.get("criterion", "")).strip(): bool(c.get("pass"))
              for c in data.get("checks", []) if isinstance(c, dict)}
    missing = [c for c in _criteria_lines(crit) if c not in checks]
    failed = [c for c, ok in checks.items() if not ok]
    if missing or failed:
        return _deny_reason(crit, verdict, criteria_hash) + (
            f" [criteria not covered: {missing[:3]}]" if missing else
            f" [failed checks: {failed[:3]}]"
        )
    return None


def evaluate(payload: dict) -> tuple[str, str]:
    event = payload.get("hook_event_name", "?")
    if os.environ.get("VIBE_FAST") == "1":
        return "allow", f"VIBE_FAST=1 — gate bypassed ({event})"
    packages = _packages()
    if not packages:
        return "allow", f"gate inactive — no criteria in {GATE_DIR} ({event})"
    for crit, verdict in packages:
        reason = _check_package(crit, verdict)
        if reason:
            tag = f"[{crit.name}] " if crit.name != "criteria.md" else ""
            return "deny", tag + reason
    return "allow", f"review approved and up to date ({len(packages)} packet(s))"


def main() -> None:
    raw = ""
    try:
        raw = sys.stdin.read()
    except OSError:
        pass
    try:
        payload = json.loads(raw) if raw.strip() else {}
    except json.JSONDecodeError:
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    try:
        decision, reason = evaluate(payload)
    except Exception as exc:  # fail-closed: any internal error ⇒ deny
        decision, reason = "deny", (
            f"[hook error: {exc!r}] — do not conclude, retry the reviewer procedure."
        )
    _emit(decision, reason, note=(
        f"[revgate] session={payload.get('session_id')} cwd={payload.get('cwd')}"
    ))


if __name__ == "__main__":
    main()
