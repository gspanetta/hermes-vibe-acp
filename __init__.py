"""Mistral Vibe CLI as a Hermes model-provider via ACP — M1 (single turn) + M2 (tooling).

0.23.3 contract (coded against the installed /opt/hermes, not against stale sources):
- ``auth_type="external_process"``: Hermes launches ``vibe-acp`` (stdio, newline-delimited
  ACP JSON-RPC). The key belongs to vibe (env ``MISTRAL_API_KEY`` or
  ``$VIBE_HOME/.env``) — nothing is written to auth.json.
- ``base_url="acp://vibe"``: the ``acp://`` marker forces ACP routing
  (no streaming, no Responses) — see agent/agent_init.py.
- ``ProviderProfile.create_client`` is the out-of-tree seam for a non-HTTP
  transport (agent_runtime_helpers._provider_supplied_client): it returns the
  generic ACP client ``agent.acp_client.ACPClient`` with the timeout floor
  for cold starts on slow storage.

M2 — tooling bridge, approvals, model mapping ("junie" pattern verified on the
real runtime):
- Incoming TOOLING: vibe is an autonomous agent that runs ITS OWN tools (editing,
  bash…) and announces them as ACP ``tool_call``/``tool_call_update`` notifications.
  They are projected as "already completed" history rows
  (``hermes_projected_messages`` + ``hermes_provider_tool_iterations``, consumed
  by agent/provider_projection.py) — NEVER as pending tool_calls, otherwise Hermes
  redoes finished work.
- Outgoing TOOLING: only Hermes tools WITHOUT a vibe equivalent (memory,
  todo, skills) go through the text bridge ``agent/acp_openai_bridge``;
  the allowlist is set by ``VIBE_ACP_TOOLS`` (conservative default, never bash).
- APPROVALS: incoming ``session/request_permission`` → ``VIBE_ACP_APPROVAL`` =
  ``cancel`` (default: replies cancelled — never hangs) | ``allowlist``
  (kind/title of the tracked event + ``_meta`` invocation patterns compared against
  ``VIBE_ACP_APPROVAL_ALLOWLIST``) | ``allow`` (allow_once first, allow_always
  only as a fallback).
- MODELS: ``session/new`` advertises its models via ``configOptions`` (id/category
  "model"); ``discover_models`` exposes them to the Hermes picker (otherwise falls back
  to ``fallback_models`` from the env); a ``--model`` known to vibe is actually
  applied via ``session/set_config_option`` (handled by ACPClient._run_prompt);
  ``VIBE_ACP_MODEL`` is the default when no model is requested.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import signal
import threading
from types import SimpleNamespace
from typing import Any, Iterable

from providers import register_provider
from providers.base import ProviderProfile

logger = logging.getLogger(__name__)

#: VIBE_HOME set if the operator has not defined one (bootstrap.sh creates this directory).
#: Installation-specific path: provide it via the VIBE_HOME environment variable.
DEFAULT_VIBE_HOME = os.environ.get("VIBE_HOME", "")

#: Cold start of vibe-acp on slow network storage ≈ 16 s for ``initialize``
#: (references/runtime-vibe-acp.md §3). ACPClient applies the timeout to the whole
#: session (initialize + session/new + prompt): we floor it at 30 s.
MIN_ACP_TIMEOUT_S = 30.0

#: Operator overrides to point at another binary/argv without touching the code
#: (actual 0.23.3 field: process_command_env_vars / process_args_env_var).
COMMAND_ENV_VARS = ("HERMES_VIBE_ACP_COMMAND",)
ARGS_ENV_VAR = "HERMES_VIBE_ACP_ARGS"

#: Hermes tools with no vibe-side equivalent (memory/skills self-improvement
#: loop + todo). Vibe has its own shell/editing/search: offering the Hermes
#: tools that duplicate them again would make Hermes redo work already done.
DEFAULT_FORWARDED_TOOLS = ("memory", "todo", "skill_manage", "skill_view", "skills_list")

#: Prefix of projected tool names (vibe_execute, vibe_read, …): a projected
#: row must never be mistaken for a Hermes tool to dispatch.
PROJECTED_TOOL_PREFIX = "vibe_"
_PROJECTED_RESULT_MAX_CHARS = 4000
_PROJECTED_EVENT_LIMIT = 40

#: Approval policy (env VIBE_ACP_APPROVAL) and associated allowlist
#: (env VIBE_ACP_APPROVAL_ALLOWLIST, lowercase csv). The default is conservative:
#: we only reply "selected" on an explicit match or a forced allow.
_APPROVAL_CANCEL, _APPROVAL_ALLOWLIST, _APPROVAL_ALLOW = "cancel", "allowlist", "allow"
DEFAULT_APPROVAL_ALLOWLIST = ("read", "search", "fetch")
_ALLOW_OPTION_KINDS = ("allow_once", "allow_always")


def route_cli_billing() -> None:
    """The vibe CLI bills against the Vibe plan, never the Studio API.

    A host's environment may carry ``MISTRAL_API_KEY`` = API key (Studio):
    the ACP process would inherit it and consume the wrong plan. If a
    CLI-dedicated key is present (env ``VIBE_ACP_KEY_ENV``, default
    ``MISTRAL_VIBE_API_KEY``), it is passed as ``MISTRAL_API_KEY`` to
    EVERY future ACP spawn (idempotent patch of ``_build_subprocess_env``, the env
    factory of the generic ACP client). Called from ``create_client``: never during
    provider discovery (agent.* is not importable yet).
    """
    if getattr(route_cli_billing, "_done", False):  # type: ignore[attr-defined]
        return
    key_name = os.environ.get("VIBE_ACP_KEY_ENV", "MISTRAL_VIBE_API_KEY").strip()
    cli_key = os.environ.get(key_name, "").strip()
    if not cli_key or cli_key == os.environ.get("MISTRAL_API_KEY", ""):
        route_cli_billing._done = True  # type: ignore[attr-defined]
        return
    try:
        import agent.acp_client as acp
    except Exception:
        return
    original = getattr(acp, "_build_subprocess_env", None)
    if original is None or getattr(original, "_vibe_billing", False):
        return

    def _env_with_cli_billing():
        env = original()
        if cli_key:
            env["MISTRAL_API_KEY"] = cli_key
        return env

    _env_with_cli_billing._vibe_billing = True  # type: ignore[attr-defined]
    acp._build_subprocess_env = _env_with_cli_billing
    route_cli_billing._done = True  # type: ignore[attr-defined]
    logger.info("vibe-acp: CLI billing routed to key %s (Vibe plan).", key_name)


def _csv_env(name: str, default: tuple[str, ...]) -> frozenset[str]:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return frozenset(default)
    return frozenset(p.strip().lower() for p in raw.replace(",", " ").split() if p.strip())


def resolve_forwarded_tools() -> frozenset[str] | None:
    """Which Hermes tools are described to vibe via the text bridge (VIBE_ACP_TOOLS).

    ``all``/``*`` = the whole Hermes toolset (returns None, no filtering);
    ``none``/``off`` = nothing; otherwise an exact csv list. Default: the
    agent-level allowlist (memory/todo/skills) — never bash/files, already covered by vibe.
    """
    raw = os.environ.get("VIBE_ACP_TOOLS", "").strip().lower()
    if not raw:
        return frozenset(DEFAULT_FORWARDED_TOOLS)
    if raw in ("all", "*"):
        return None
    if raw in ("none", "off", "-"):
        return frozenset()
    return frozenset(p.strip() for p in raw.replace(",", " ").split() if p.strip())


def approval_policy() -> str:
    """Approval policy ``VIBE_ACP_APPROVAL``: cancel (default) | allowlist | allow.

    Any unknown value falls back to ``cancel``: headless mode must never
    approve by accident, and never hang (a cancelled reply closes the turn).
    """
    raw = os.environ.get("VIBE_ACP_APPROVAL", "").strip().lower()
    if raw in (_APPROVAL_ALLOW, "allow_once", "yes", "1", "true"):
        return _APPROVAL_ALLOW
    if raw in (_APPROVAL_ALLOWLIST, "whitelist"):
        return _APPROVAL_ALLOWLIST
    if raw not in ("", _APPROVAL_CANCEL, "deny"):
        logger.warning("VIBE_ACP_APPROVAL=%r unknown — cancel policy applied.", raw)
    return _APPROVAL_CANCEL


def _filter_forwarded_tools(tools: list[dict[str, Any]] | None, allowed: frozenset[str] | None):
    if allowed is None or not tools:
        return tools
    kept = []
    for t in tools:
        fn = t.get("function") if isinstance(t, dict) else None
        name = str((fn or {}).get("name") or "").strip()
        if name and name in allowed:
            kept.append(t)
    return kept


def _truncate(text: str, limit: int = _PROJECTED_RESULT_MAX_CHARS) -> str:
    return text if len(text) <= limit else text[:limit] + f"\n… [truncated, {len(text) - limit} more characters]"


def _tool_update_text(update: dict[str, Any]) -> str:
    parts: list[str] = []
    for block in update.get("content") or []:
        if not isinstance(block, dict):
            continue
        inner = block.get("content")
        if isinstance(inner, dict) and isinstance(inner.get("text"), str):
            parts.append(inner["text"])
        elif isinstance(block.get("text"), str):
            parts.append(block["text"])
    return "\n".join(p for p in parts if p.strip()).strip()


def _merge_tool_event(store: dict[str, dict[str, Any]], update: dict[str, Any]) -> None:
    """Merges tool_call / tool_call_update (same toolCallId) → final state; the last non-empty field wins."""
    tcid = str(update.get("toolCallId") or f"tool_{len(store)}")
    entry = store.setdefault(tcid, {"id": tcid})
    for field in ("title", "kind", "status"):
        if update.get(field):
            entry[field] = update[field]
    if (text := _tool_update_text(update)):
        entry["result"] = text
    if update.get("locations"):
        entry["locations"] = update["locations"]
    for field in ("rawInput", "rawOutput"):
        if update.get(field):
            entry[field] = update[field]


def _projected_tool_name(kind: Any) -> str:
    slug = "".join(c if c.isalnum() or c == "_" else "_" for c in str(kind or "other").strip().lower())
    return f"{PROJECTED_TOOL_PREFIX}{slug or 'other'}"


def _projected_call_id(session_id: str | None, tool_call_id: str, index: int) -> str:
    base = tool_call_id or f"idx{index}"
    if session_id:
        return f"{PROJECTED_TOOL_PREFIX}{session_id}_{base}"[:120]
    digest = hashlib.sha256(f"{base}|{index}".encode()).hexdigest()[:16]
    return f"{PROJECTED_TOOL_PREFIX}{digest}"


def project_tool_events(tool_events: dict[str, dict[str, Any]], session_id: str | None = None) -> list[dict[str, Any]]:
    """Projects vibe's native tool activity as completed assistant(tool_calls)+tool(result) pairs.

    History rows only (junie / codex event projector pattern): spliced
    into ``messages`` by agent/provider_projection.py, never replayed by Hermes.
    """
    projected: list[dict[str, Any]] = []
    for index, ev in enumerate(tool_events.values()):
        if index >= _PROJECTED_EVENT_LIMIT:
            logger.info("vibe-acp: tool activity projection truncated (%d events kept)", _PROJECTED_EVENT_LIMIT)
            break
        call_id = _projected_call_id(session_id, str(ev.get("id") or ""), index)
        name = _projected_tool_name(ev.get("kind"))
        args: dict[str, Any] = {}
        if ev.get("title"):
            args["title"] = str(ev["title"])
        raw_input = ev.get("rawInput")
        if isinstance(raw_input, dict):
            args.update(raw_input)
        elif raw_input:
            args["input"] = raw_input
        if ev.get("locations"):
            args["locations"] = ev["locations"]
        try:
            arguments = json.dumps(args, ensure_ascii=False, default=str)
        except Exception:
            arguments = json.dumps({"title": str(ev.get("title") or "")}, ensure_ascii=False)

        result = ev.get("result")
        if not result and ev.get("rawOutput"):
            try:
                result = json.dumps(ev["rawOutput"], ensure_ascii=False, default=str)
            except Exception:
                result = str(ev["rawOutput"])
        status = str(ev.get("status") or "").strip()
        content = _truncate(str(result or "").strip())
        if status and status not in ("completed", "success"):
            content = f"[status {status}]\n{content}".strip()
        if not content:
            content = f"[status {status or 'unknown'}] (no output reported)"

        projected.append({"role": "assistant", "content": None, "tool_calls": [
            {"id": call_id, "type": "function", "function": {"name": name, "arguments": arguments}}]})
        projected.append({"role": "tool", "tool_call_id": call_id, "name": name, "content": content})
    return projected


def _choose_allow_option(options: list[dict[str, Any]]) -> str | None:
    """optionId to approve: allow_once first, allow_always only if there is no one-shot option."""
    opts = [o for o in options if isinstance(o, dict)]
    for kind in _ALLOW_OPTION_KINDS:
        for opt in opts:
            if str(opt.get("kind", "")).lower() == kind and (opt.get("optionId") or opt.get("id")):
                return str(opt.get("optionId") or opt.get("id"))
    return None


def _permission_match_keys(params: dict[str, Any], options: list[dict[str, Any]],
                           tracked: dict[str, dict[str, Any]]) -> set[str]:
    """Comparable tokens of an approval request: kind/title of the tracked
    event (same toolCallId) + invocation patterns announced in ``_meta.required_permissions``."""
    keys: set[str] = set()
    tcid = str((params.get("toolCall") or {}).get("toolCallId") or "")
    if (event := tracked.get(tcid)):
        for field in ("kind", "title"):
            if event.get(field):
                keys.add(str(event[field]).strip().lower())
    for opt in options:
        meta = opt.get("_meta") if isinstance(opt, dict) else None
        for perm in (meta or {}).get("required_permissions") or []:
            for field in ("invocation_pattern", "session_pattern"):
                pattern = str((perm or {}).get(field) or "").strip().lower()
                if pattern:
                    keys.add(pattern)
    return keys


def _allowlist_matches(keys: set[str], allowlist: Iterable[str]) -> bool:
    """Exact kind in the allowlist, or an allowlist token found as a substring of a title/pattern."""
    allowed = {a.strip().lower() for a in allowlist if a.strip()}
    for key in keys:
        if key in allowed:
            return True
        for token in allowed:
            if len(token) > 2 and token in key:
                return True
    return False


class _TurnState:
    """Per-turn state, kept thread-local: one turn = one synchronous call
    create() → _run_prompt → _handle_server_message loop, all on the same thread."""

    def __init__(self) -> None:
        self.tool_events: dict[str, dict[str, Any]] = {}
        self.approvals: list[dict[str, Any]] = []
        self.session_id: str = ""


class VibeACPProfile(ProviderProfile):
    """Mistral Vibe v3.x driven over ACP (external process) — M1 single turn + M2."""

    def create_client(self, **client_kwargs: Any) -> Any:
        route_cli_billing()
        # vibe honours VIBE_HOME (vibe/utils/vibe_home.py) and reads $VIBE_HOME/.env;
        # do not overwrite a value already set by the operator or the profile wrapper.
        os.environ.setdefault("VIBE_HOME", DEFAULT_VIBE_HOME)
        client_kwargs.setdefault("command", "vibe-acp")
        client_kwargs.setdefault("base_url", "acp://vibe")
        return _vibe_client_class()(**client_kwargs)

    def discover_models(self, **kwargs: Any) -> list[dict[str, Any]] | None:
        """Live catalogue for the picker: the ``configOptions`` (configId "model") advertised
        by vibe's ``session/new`` — without any inference call. ``None`` = fall back to
        ``fallback_models`` (VIBE_ACP_MODEL / VIBE_REVIEW_MODEL from the env)."""
        try:
            from agent.acp_client import _model_config_option

            timeout = float(os.environ.get("VIBE_ACP_DISCOVER_TIMEOUT", "60"))
            command = (os.environ.get("HERMES_VIBE_ACP_COMMAND") or os.environ.get("VIBE_ACP_BIN")
                       or "vibe-acp").strip()
            client = self.create_client(command=command)
            rows: list[dict[str, Any]] = []
            seen: set[str] = set()
            with client._session(timeout, allow_file_requests=False) as (session, _):
                option = _model_config_option(session) or {}
                for entry in option.get("options") or []:
                    if not isinstance(entry, dict):
                        continue
                    value = str(entry.get("value") or "").strip()
                    if not value or value in seen:
                        continue
                    seen.add(value)
                    row: dict[str, Any] = {"id": value, "label": str(entry.get("name") or value)}
                    if entry.get("description"):
                        row["note"] = str(entry["description"])
                    rows.append(row)
            return rows or None
        except Exception as exc:  # no key, missing binary, cold start > timeout → fallback
            logger.debug("vibe-acp discover_models unavailable: %s", exc)
            return None


def _vibe_client_class():
    """Builds the ACPClient subclass (deferred import: plugins/* must not
    import agent/* during provider discovery)."""
    from agent.acp_client import (
        ACPClient,
        _effective_timeout,
        _jsonrpc_result,
        _render_message_content,
        _ROLE_LABELS,
    )
    from agent.acp_openai_bridge import (
        completion_to_stream_chunks as _completion_to_stream_chunks,
        extract_tool_calls_from_text as _extract_tool_calls_from_text,
        render_tool_bridge_sections as _render_tool_bridge_sections,
    )

    # Text bridge keyword (OpenAI tag reassembled to avoid any
    # ambiguous XML literal in this file).
    _TC_OPEN, _TC_CLOSE = "<" + "tool_call" + ">", "<" + "/" + "tool_call" + ">"

    # Vibe-specific preamble: vibe is an autonomous agent with ITS OWN tools; we only
    # ask it to route through the text tag the Hermes tools it cannot
    # run itself (VIBE_ACP_TOOLS allowlist pre-filtered upstream).
    _PREAMBLE = (
        "You are being used as the active ACP coding agent backend for Hermes.",
        "Use YOUR OWN tools (file edit, bash, search) to complete the task directly.",
        "Hermes owns a few tools of its own that you cannot execute: to use one, emit "
        f"ONLY {_TC_OPEN}{{...}}{_TC_CLOSE} with one JSON object in OpenAI function-call "
        "shape (id/type/function{name,arguments}) and stop — Hermes runs it and sends "
        "you the result; do not redo work you already completed. Keep using your own "
        "tools for reading, editing and running code.",
        "If no Hermes-side tool is needed, answer normally.",
    )

    class VibeACPClient(ACPClient):
        default_command = "vibe-acp"
        default_args: tuple = ()
        command_env_vars = COMMAND_ENV_VARS
        args_env_var = ARGS_ENV_VAR
        marker_base_url = "acp://vibe"
        label = "Vibe ACP"
        # Additional message when vibe replies with ACP error -32000 (auth required).
        auth_required_hint = (
            "Headless path: MISTRAL_API_KEY in the subprocess environment "
            "or $VIBE_HOME/.env — the ACP 'browser-auth' method (Studio OAuth) requires a browser."
        )

        def __init__(self, **kwargs: Any) -> None:
            super().__init__(**kwargs)
            self._tl = threading.local()

        # ── M2: shaped prompt (env model default + tooling allowlist) ─────────
        def _format_prompt(self, messages: list[dict[str, Any]] | None, model: str | None,
                           tools: list[dict[str, Any]] | None, tool_choice: Any) -> str:
            sections: list[str] = [*_PREAMBLE, *_render_tool_bridge_sections(tools, tool_choice)]
            transcript: list[str] = []
            for message in (m for m in messages or [] if isinstance(m, dict)):
                role = str(message.get("role") or "unknown").strip().lower()
                if rendered := _render_message_content(message.get("content")):
                    transcript.append(f"{_ROLE_LABELS.get(role, 'Context')}:\n{rendered}")
            if transcript:
                sections.append("Conversation transcript:\n\n" + "\n\n".join(transcript))
            sections.append("Continue the conversation from the latest user request.")
            return "\n\n".join(s.strip() for s in sections if s and s.strip())

        def _create_chat_completion(self, *, model: str | None = None,
                                    messages: list[dict[str, Any]] | None = None,
                                    timeout: Any = None, tools: list[dict[str, Any]] | None = None,
                                    tool_choice: Any = None, stream: bool = False, **_: Any) -> Any:
            # Slow-storage cold start: never let a timeout < MIN_ACP_TIMEOUT_S
            # kill initialize (the ProviderProfile field does not exist, so we clamp here).
            timeout_seconds = max(_effective_timeout(timeout), MIN_ACP_TIMEOUT_S)
            # Anti-loop guard (VIBE_ACP_MAX_TURN_S, default 480 s): a turn that
            # runs without producing is killed by process group (watchdog armed in _handle_server_message).
            max_turn = float(os.environ.get("VIBE_ACP_MAX_TURN_S", "480"))
            timeout_seconds = min(timeout_seconds, max_turn) if max_turn > 0 else timeout_seconds
            # Model default: VIBE_ACP_MODEL when Hermes requests nothing (or sends the
            # placeholder). A requested id goes through session/set_config_option (base).
            requested = str(model or "").strip()
            if not requested or requested == self.placeholder_model:
                requested = os.environ.get("VIBE_ACP_MODEL", "").strip() or self.placeholder_model
            tools = _filter_forwarded_tools(tools, resolve_forwarded_tools())

            state = _TurnState()
            self._tl.vibe_turn = state
            try:
                prompt_text = self._format_prompt(messages, requested, tools, tool_choice)
                response_text, reasoning = self._run_prompt(
                    prompt_text, timeout_seconds=timeout_seconds,
                    model=None if requested == self.placeholder_model else requested)
            finally:
                t = getattr(state, "timer", None)
                if t is not None:
                    t.cancel()
                self._tl.vibe_turn = None

            tool_calls, cleaned_text = _extract_tool_calls_from_text(response_text)
            message = SimpleNamespace(
                content=cleaned_text, tool_calls=tool_calls,
                reasoning=reasoning or None, reasoning_content=reasoning or None,
                reasoning_details=None,
            )
            completion = SimpleNamespace(
                choices=[SimpleNamespace(message=message,
                                         finish_reason="tool_calls" if tool_calls else "stop")],
                usage=SimpleNamespace(prompt_tokens=0, completion_tokens=0, total_tokens=0,
                                      prompt_tokens_details=SimpleNamespace(cached_tokens=0)),
                model=requested or self.placeholder_model,
                # "Already completed" history rows spliced in by Hermes
                # (agent/provider_projection.splice_provider_projection).
                hermes_projected_messages=project_tool_events(state.tool_events, state.session_id or None),
                hermes_provider_tool_iterations=sum(
                    1 for ev in state.tool_events.values()
                    if str(ev.get("status")) in ("completed", "success")),
                # Local log of the turn's approval decisions (test evidence, no key).
                vibe_approval_decisions=list(state.approvals),
            )
            return _completion_to_stream_chunks(completion) if stream else completion

        # ── M2: incoming notifications + approval policy ──────────────────────
        def _handle_server_message(self, msg, *, process, cwd, text_parts, reasoning_parts,
                                   allow_file_requests=True):
            method = msg.get("method")
            params = msg.get("params") or {}
            state = getattr(self._tl, "vibe_turn", None)
            if state is not None and process is not None and getattr(state, "proc", None) is None:
                state.proc = process
                limit = float(os.environ.get("VIBE_ACP_MAX_TURN_S", "480"))
                if limit > 0:
                    timer = threading.Timer(limit, self._abort_turn, args=(state, limit))
                    timer.daemon = True
                    timer.start()
                    state.timer = timer

            if method == "session/update":
                if state is not None:
                    if sid := str(params.get("sessionId") or "").strip():
                        state.session_id = sid
                    update = params.get("update") or {}
                    if update.get("sessionUpdate") in ("tool_call", "tool_call_update"):
                        _merge_tool_event(state.tool_events, update)
                # the superclass consumes agent_message_chunk / agent_thought_chunk
                return super()._handle_server_message(
                    msg, process=process, cwd=cwd, text_parts=text_parts,
                    reasoning_parts=reasoning_parts, allow_file_requests=allow_file_requests)

            if method == "session/request_permission":
                option_id = self._decide_permission(params, state)
                if option_id:
                    response = _jsonrpc_result(msg.get("id"),
                                               {"outcome": {"outcome": "selected", "optionId": option_id}})
                else:
                    # cancel is THE clean headless reply: vibe carries on, never hangs.
                    response = _jsonrpc_result(msg.get("id"), {"outcome": {"outcome": "cancelled"}})
                if process.stdin is not None:
                    process.stdin.write(json.dumps(response) + "\n")
                    process.stdin.flush()
                return True

            return super()._handle_server_message(
                msg, process=process, cwd=cwd, text_parts=text_parts,
                reasoning_parts=reasoning_parts, allow_file_requests=allow_file_requests)

        def _abort_turn(self, state: "_TurnState", limit: float) -> None:
            proc = getattr(state, "proc", None)
            if proc is None or proc.poll() is not None:
                return
            logger.warning("vibe-acp: watchdog %ss reached without end of turn — killing the process group (events seen: %d)",
                           int(limit), len(state.tool_events))
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

        def _decide_permission(self, params: dict[str, Any], state: "_TurnState | None") -> str | None:
            policy = approval_policy()
            options = [o for o in (params.get("options") or []) if isinstance(o, dict)]
            tracked = state.tool_events if state is not None else {}
            option_id: str | None = None
            if policy == _APPROVAL_ALLOW:
                option_id = _choose_allow_option(options)
            elif policy == _APPROVAL_ALLOWLIST:
                keys = _permission_match_keys(params, options, tracked)
                if _allowlist_matches(keys, _csv_env("VIBE_ACP_APPROVAL_ALLOWLIST", DEFAULT_APPROVAL_ALLOWLIST)):
                    option_id = _choose_allow_option(options)
            record = {"toolCallId": str((params.get("toolCall") or {}).get("toolCallId") or ""),
                      "policy": policy, "outcome": "selected" if option_id else "cancelled",
                      "optionId": option_id}
            logger.info("vibe-acp approval %s (policy=%s) → %s%s", record["toolCallId"], policy,
                        record["outcome"], f" option={option_id}" if option_id else "")
            if state is not None:
                state.approvals.append(record)
            return option_id

    return VibeACPClient


register_provider(
    VibeACPProfile(
        name="vibe-acp",
        display_name="Mistral Vibe (ACP)",
        description="Mistral Vibe CLI as a coding brain via ACP (JSON-RPC over stdio)",
        auth_type="external_process",
        base_url="acp://vibe",
        env_vars=("MISTRAL_API_KEY", "VIBE_HOME"),
        process_command="vibe-acp",
        process_args=(),
        process_command_env_vars=COMMAND_ENV_VARS,
        process_args_env_var=ARGS_ENV_VAR,
        supports_health_check=False,    # no HTTP endpoint behind acp://
        supports_model_listing=False,   # live catalogue = vibe configOptions (discover_models)
        hidden=False,
        # Picker fallback when the live catalogue is unreachable: ids specific to
        # each installation, supplied by the environment (VIBE_ACP_MODEL = economy
        # default, VIBE_REVIEW_MODEL = second). Without these vars, no fallback —
        # vibe stays on its session default.
        fallback_models=tuple(m for m in (os.environ.get("VIBE_ACP_MODEL"),
                                          os.environ.get("VIBE_REVIEW_MODEL")) if m),
        model_aliases={},
    )
)
