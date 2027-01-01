# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Ravi Natarajan
# K9-AIF Framework
"""
Tool-result guard: govern what a tool *returns* before a model reads it.

Tool calls are governed on the way out (Shield egress / the Claude Agent SDK
adapter's ``PreToolUse`` hook). What comes back — a fetched web page, a document,
a record, another agent's reply — is untrusted input to the model, and is
exactly where indirect prompt injection lives: instructions planted in
content the agent retrieves. Zscaler ThreatLabz's 2026 report predicts
"AI agents will phish other AI agents" through crafted inputs and spoofed
interactions; OWASP LLM01 covers the same ground.

``screen_tool_result()`` runs a result through a governance object's
**ingress** stage (``pre_process``: Shield's ingress checks and, when chained,
Granite Guardian), exactly as an incoming user prompt would be. The text is
placed under ``"query"`` so Guardian — which reads that key first — screens
the real content, not a stringified wrapper.

Outgoing calls (1.21): ``screen_tool_call()`` / ``@govern_tool_call(governance)``
check a tool's name and arguments before it runs (ToolArgumentCheck,
ToolAuthorizationCheck); a refused call never runs.

Use it three ways:
  - Claude Agent SDK: ClaudeAgentSDKOrchestratorAdapter wraps every registered
    tool handler with it automatically (``govern_tool_results=True``).
  - CrewAI tools / plain functions: ``@govern_tool_result(governance)`` —
    a blocked result is replaced by a "withheld" notice the model can read.
  - LangGraph nodes: ``@govern_tool_result(governance, on_block="raise")`` —
    a node can't hand back a notice in place of its state, so it raises
    PermissionError, which the LangGraph adapter surfaces to the caller.

A governance pipeline built for user prompts may be stricter than tool output
needs (e.g. InputSizeCheck on a large fetched page, PIIBoundaryCheck on a
record lookup that legitimately returns personal data). Pass a narrower
governance object for tool results when that matters — typically
PromptInjectionCheck + Granite Guardian.
"""

from __future__ import annotations

import asyncio

import contextvars
import concurrent.futures
import functools
import inspect
import json
import logging
from typing import Any, Callable, Dict, Optional

from k9_aif_abb.k9_core.orchestration.hil_signal import RequiresHIL
from k9_aif_abb.k9_utils.trace_events import emit_trace_event

log = logging.getLogger("governance.tool_result_guard")

WITHHELD = "[Tool result withheld by K9-AIF governance: {reason}]"


def result_text(result: Any) -> str:
    """Flatten a tool result to the text a model would actually read.
    MCP/Claude-SDK shape ({"content": [{"type": "text", "text": ...}]}) is
    unwrapped; anything else is JSON-serialized (or str()-ed)."""
    if isinstance(result, str):
        return result
    if isinstance(result, dict) and isinstance(result.get("content"), list):
        parts = [c.get("text", "") for c in result["content"] if isinstance(c, dict)]
        if any(parts):
            return "\n".join(p for p in parts if p)
    try:
        return json.dumps(result, default=str, ensure_ascii=False)
    except (TypeError, ValueError):
        return str(result)


def _require_governed(governance: Any, tool_name: str) -> None:
    """No governance configured (``NoopGovernance`` or ``None``) is refused outside
    development/test, as for agents and ``llm_invoke()`` (1.22). Before, a tool guarded
    with no governance passed every call and result unchecked."""
    from k9_aif_abb.k9_core.governance.pipeline import NoopGovernance, assert_governed
    assert_governed(governance if governance is not None else NoopGovernance(), f"tool:{tool_name}", log)


async def screen_tool_result(governance: Any, tool_name: str, result: Any,
                             ctx: Optional[Dict[str, Any]] = None) -> None:
    """Raise PermissionError when governance refuses this tool result."""
    _require_governed(governance, tool_name)
    payload = {"query": result_text(result), "source": "tool_result", "source_tool": tool_name}
    context = {"component": f"tool:{tool_name}", **(ctx or {})}
    try:
        outcome = governance.pre_process(payload, context)
        if inspect.isawaitable(outcome):
            await outcome
    except (PermissionError, RequiresHIL) as exc:
        log.warning("[ToolResultGuard] result of tool=%s WITHHELD: %s", tool_name, exc)
        emit_trace_event({"type": "ToolResultScreen", "tool": tool_name, "allowed": False,
                          "reason": str(exc)[:300]})
        if isinstance(exc, RequiresHIL):   # 1.45.0: no resume point inside a tool call, so it is refused
            raise PermissionError(str(exc)) from exc
        raise
    emit_trace_event({"type": "ToolResultScreen", "tool": tool_name, "allowed": True})


def withheld_value(original: Any, reason: str) -> Any:
    """What the model receives instead of a refused result, shaped like the original."""
    notice = WITHHELD.format(reason=reason)
    if isinstance(original, dict) and isinstance(original.get("content"), list):
        return {"content": [{"type": "text", "text": notice}], "is_error": True}
    if isinstance(original, dict):
        return {"error": notice, "withheld_by_governance": True}
    return notice


def govern_tool_result(governance: Any, *, tool_name: Optional[str] = None,
                       on_block: str = "withhold") -> Callable:
    """Decorator for a sync or async tool function.

    on_block="withhold" (default): the model gets a withheld notice instead
    of the content. on_block="raise": PermissionError propagates (use for
    graph nodes, whose return value is state rather than text)."""
    if on_block not in ("withhold", "raise"):
        raise ValueError("on_block must be 'withhold' or 'raise'")

    def decorate(fn: Callable) -> Callable:
        name = tool_name or getattr(fn, "__name__", "tool")

        def refused(original: Any, exc: PermissionError) -> Any:
            if on_block == "raise":
                raise exc
            return withheld_value(original, str(exc))

        if inspect.iscoroutinefunction(fn):
            @functools.wraps(fn)
            async def async_wrapper(*args, **kwargs):
                _require_governed(governance, name)
                result = await fn(*args, **kwargs)
                try:
                    await screen_tool_result(governance, name, result)
                except PermissionError as exc:
                    return refused(result, exc)
                return result
            return async_wrapper

        @functools.wraps(fn)
        def sync_wrapper(*args, **kwargs):
            _require_governed(governance, name)
            result = fn(*args, **kwargs)
            try:
                _run_coro_sync(screen_tool_result(governance, name, result))
            except PermissionError as exc:
                return refused(result, exc)
            return result
        return sync_wrapper

    return decorate


async def screen_tool_call(governance: Any, tool_name: str, arguments: Any,
                           ctx: Optional[Dict[str, Any]] = None) -> None:
    """Raise PermissionError when governance refuses an outgoing tool call
    (1.21). The call goes through ingress governance as ``tool_name`` +
    ``tool_arguments``, the fields ToolArgumentCheck / ToolAuthorizationCheck
    read, before the tool runs."""
    _require_governed(governance, tool_name)
    payload = {"tool_name": tool_name, "tool_arguments": arguments, "source": "tool_call"}
    context = {"component": f"tool:{tool_name}", **(ctx or {})}
    try:
        outcome = governance.pre_process(payload, context)
        if inspect.isawaitable(outcome):
            await outcome
    except (PermissionError, RequiresHIL) as exc:
        log.warning("[ToolCallGuard] call to tool=%s REFUSED: %s", tool_name, exc)
        emit_trace_event({"type": "ToolCallScreen", "tool": tool_name, "allowed": False,
                          "reason": str(exc)[:300]})
        if isinstance(exc, RequiresHIL):   # 1.45.0: no resume point inside a tool call, so it is refused
            raise PermissionError(str(exc)) from exc
        raise
    emit_trace_event({"type": "ToolCallScreen", "tool": tool_name, "allowed": True})


async def check_tool_call(governance: Any, tool_name: str, arguments: Any,
                          ctx: Optional[Dict[str, Any]] = None) -> None:
    """Raise PermissionError unless governance approves an agent's tool call. Applications list
    ToolArgumentCheck under ingress or under egress: both stages are run."""
    await screen_tool_call(governance, tool_name, arguments, ctx=ctx)
    try:
        outcome = governance.post_process({"tool_name": tool_name, "tool_arguments": arguments},
                                          {"component": f"tool:{tool_name}", **(ctx or {})})
        if inspect.isawaitable(outcome):
            await outcome
    except (PermissionError, RequiresHIL) as exc:
        emit_trace_event({"type": "ToolCallScreen", "tool": tool_name, "allowed": False, "reason": str(exc)[:300]})
        if isinstance(exc, RequiresHIL):   # no resume point inside a tool call, so it is refused
            raise PermissionError(str(exc)) from exc
        raise


def govern_tool_call(governance: Any, *, tool_name: Optional[str] = None) -> Callable:
    """Decorator for a sync or async tool function: its arguments are checked
    before it runs, and a refused call raises PermissionError without running
    the tool. Pair with @govern_tool_result for what the tool returns."""

    def decorate(fn: Callable) -> Callable:
        name = tool_name or getattr(fn, "__name__", "tool")

        def arguments(args, kwargs):
            return {"args": list(args), **kwargs} if args else dict(kwargs)

        if inspect.iscoroutinefunction(fn):
            @functools.wraps(fn)
            async def async_wrapper(*args, **kwargs):
                await screen_tool_call(governance, name, arguments(args, kwargs))
                return await fn(*args, **kwargs)
            return async_wrapper

        @functools.wraps(fn)
        def sync_wrapper(*args, **kwargs):
            _run_coro_sync(screen_tool_call(governance, name, arguments(args, kwargs)))
            return fn(*args, **kwargs)
        return sync_wrapper

    return decorate


from k9_aif_abb.k9_utils.async_bridge import run_sync as _run_coro_sync  # noqa: E402  (one bridge, 1.31.0)
