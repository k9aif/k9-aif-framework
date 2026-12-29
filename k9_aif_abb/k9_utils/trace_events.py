# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Ravi Natarajan
# K9-AIF Framework
"""
trace_events — shared observability event bus.

Every LLM call, Shield chain run, Guardian check, Zero Trust decision and
filter across the framework is emitted here. Nothing is captured or retained
anywhere unless an application attaches something to receive it:

- ``register_trace_callback(fn)``: the default callback, one per process
  (e.g. a per-request UI trace). Registering again replaces it; ``None``
  clears it. It receives the event types it received before 1.40.0, not the
  Lifecycle, HIL, ToolCall (1.50.0) and Decision (unreleased 1.51.0) events (``SINK_ONLY_TYPES``), so an existing callback
  sees no new traffic.
- ``add_trace_sink(fn, name)`` (1.40.0): any number of named sinks (K9X
  Signals, a file, OTel), each receiving every event, Lifecycle, HIL and ToolCall
  included. ``remove_trace_sink(name)`` detaches one.

A callback or sink that raises is logged and counted
(``trace_sink_failures()``) and never breaks the request. Every event carries
``ts`` (UTC, ISO 8601), ``seq`` (order of emission in the process) and, when the application is named (``set_trace_app()``
or ``$K9_APP_NAME``), ``app`` (1.40.0), and the labels the application declared (``set_trace_labels()``:
``project``, ``team``, ``env``; 1.42.0) so a store can group applications by project and environment.

llm_invoke.py originally had a private, LLM-call-only version of this
(``register_trace_callback`` there). This module generalizes it so
ShieldGovernance/GuardianGovernance/apply_zero_trust can emit through the
same bus — llm_invoke.py now re-exports these two functions for backward
compatibility with existing callers.

Event shapes (``type`` discriminates):
    {"type": "LLMCall",    "agent", "task_type", "model", "provider",
                            "latency_ms", "tokens_in"?, "tokens_out"?,
                            1.41.0 (llm_invoke): "attempts", "total_ms", "finish_reason"?, "sensitivity"?,
                            "images"? (count), "router", "route_strategy"?, "route_score"?,
                            "route_rationale"?, "route_required_capabilities"?, "route_eligible"?,
                            "route_rule_scores"?, "route_predicted_quality"?, "route_predictions"?,
                            "cost"?, "currency"? (only with catalog pricing and the counts it needs)}
    {"type": "ShieldChain", "gate": "ingress"|"egress", "agent",
                            "checks": [{"check", "status", "message", "severity"}, ...],
                            "blocked_by": str|None}
    {"type": "ZeroTrust",  "agent", "decision", "allowed", "risk", "reason"}
    {"type": "Lifecycle",  "level": "router"|"orchestrator"|"squad"|"agent", "name",
                            "phase": "start"|"end"|"error", "duration_ms"? (end, error),
                            "kind"? (error: "failure"|"blocked"|"hil"), "error_type"?, "error"?,
                            unreleased 1.51.0: "stopped_by"?, "stopped_rule"? (what blocked or held it, by name)}
    {"type": "Decision",   "agent", "decision", "rule"? (unreleased 1.51.0: a rules agent's decision, by
                            the rule's name; never the facts it decided on)}
    {"type": "HIL",        "phase": "raised"|"resumed", "correlation_id", "queue"?,
                            "reason"? (raised), "decision"?, "actor"?, "wait_ms"? (resumed)}
    {"type": "ToolCall",   "tool", "connector", "latency_ms", "ok", "error_type"? (1.50.0: every
                            connector call_tool() that runs; sinks only; no arguments, no answer)}

Every event emitted inside a ``trace_scope()`` also carries ``trace_id`` (1.18.6), so a sink can
stitch one request's model calls, Shield/Guardian checks, tool-result screens, Zero Trust
decisions and Origin answers into one execution path. Orchestrators open the scope in
``execute_squads()`` (and the orchestration adapters in ``execute_flow()``), taking the id from
the payload's ``trace_id``, ``correlation_id`` or ``job_id`` so the path continues across
processes; an application entry point (an API handler) may open its own. Parallel squads run in a
copy of the caller's context, so they share the id.
"""

from __future__ import annotations

import contextvars
import itertools
import functools
import inspect
import logging
import os
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Iterator, List, Optional

log = logging.getLogger(__name__)

TraceSink = Callable[[Dict[str, Any]], None]

# The default callback (register_trace_callback). Tests and older code set this attribute directly.
_trace_callback: Optional[TraceSink] = None
# Named sinks (add_trace_sink, 1.40.0), in the order they were added.
_sinks: Dict[str, TraceSink] = {}
_failures: Dict[str, int] = {}
_lock = threading.Lock()
_app: Optional[str] = None

DEFAULT_CALLBACK = "default"
# Event types only named sinks receive: the default callback gets what it got before 1.40.0.
SINK_ONLY_TYPES = frozenset({"Lifecycle", "HIL", "ToolCall", "Decision"})
_ERROR_TEXT_MAX = 300
# Order of emission in this process (``seq``): events in the same millisecond keep their order.
_SEQ = itertools.count(1)

_TRACE_ID: contextvars.ContextVar = contextvars.ContextVar("k9_trace_id", default=None)

_PAYLOAD_ID_KEYS = ("trace_id", "correlation_id", "job_id")


def current_trace_id() -> Optional[str]:
    """The trace id of the request this code is running for, or None outside any trace_scope()."""
    return _TRACE_ID.get()


def trace_id_from(payload: Any) -> Optional[str]:
    """The id a payload already carries (``trace_id``, ``correlation_id`` or ``job_id``), if any."""
    if isinstance(payload, dict):
        for key in _PAYLOAD_ID_KEYS:
            if payload.get(key):
                return str(payload[key])
    return None


@contextmanager
def trace_scope(trace_id: Optional[str] = None) -> Iterator[str]:
    """Run the block under one trace id. Inside an existing scope the outer id is kept (one request,
    one id), unless the caller passes a different id explicitly. Outside any scope: ``trace_id`` or a
    new random id."""
    outer = _TRACE_ID.get()
    tid = trace_id or outer or uuid.uuid4().hex
    if tid == outer:
        yield tid
        return
    token = _TRACE_ID.set(tid)
    try:
        yield tid
    finally:
        _TRACE_ID.reset(token)


def register_trace_callback(fn: Optional[TraceSink]) -> None:
    """Set the default callback: one per process, replaced by a second call, cleared by ``None``.
    It receives every event except ``SINK_ONLY_TYPES`` (Lifecycle, HIL, ToolCall, Decision), as before 1.40.0. To
    receive those, or to attach more than one receiver, use ``add_trace_sink()``. A failing
    callback is logged and counted, and never breaks the caller."""
    global _trace_callback
    _trace_callback = fn
    log.info("[trace_events] default callback %s: %s", "registered" if fn else "cleared", fn)


def add_trace_sink(fn: TraceSink, name: Optional[str] = None) -> str:
    """Attach a sink that receives every event, Lifecycle, HIL and ToolCall included (1.40.0). Returns its
    name (``name``, or one made from ``fn``). A name already attached is refused: remove it first.
    The default callback is separate and unaffected."""
    if not callable(fn):
        raise TypeError(f"trace sink must be callable, got {type(fn).__name__}")
    name = name or getattr(fn, "__qualname__", None) or repr(fn)
    if name == DEFAULT_CALLBACK:
        raise ValueError(f"{DEFAULT_CALLBACK!r} names the default callback (register_trace_callback)")
    with _lock:
        if name in _sinks:
            raise ValueError(f"a trace sink named {name!r} is already attached; remove_trace_sink() it first")
        _sinks[name] = fn
    log.info("[trace_events] sink added: %s", name)
    return name


def remove_trace_sink(name: str) -> bool:
    """Detach a named sink. Returns whether one was attached under that name."""
    with _lock:
        removed = _sinks.pop(name, None) is not None
    if removed:
        log.info("[trace_events] sink removed: %s", name)
    return removed


def clear_trace_sinks() -> None:
    """Detach every named sink and forget failure counts (tests, shutdown). The default callback stays."""
    with _lock:
        _sinks.clear()
        _failures.clear()


def trace_sinks() -> List[str]:
    """Names of the attached sinks, in order (the default callback not included)."""
    return list(_sinks)


def has_trace_sinks() -> bool:
    """Whether any named sink is attached: emitters of sink-only events skip the work when not."""
    return bool(_sinks)


def trace_sink_failures() -> Dict[str, int]:
    """How many times each receiver raised, by name (``default`` for the default callback)."""
    return dict(_failures)


def set_trace_app(name: Optional[str]) -> None:
    """Name the application on every event (``app``). ``None`` falls back to ``$K9_APP_NAME``."""
    global _app
    _app = name or None


# Labels an application may declare in its signals: block (1.42.0). The framework defines the keys; the values are
# the application's (SBB config): which project it belongs to, which team owns it, which environment it runs in.
LABEL_KEYS = ("project", "team", "env")
_labels: Dict[str, str] = {}


def set_trace_labels(labels: Optional[Dict[str, Any]]) -> None:
    """Stamp ``project``, ``team`` and ``env`` on every event (1.42.0). ``None`` or ``{}`` clears them.
    Only those keys; a value must be a short single-line string (it names a group, it is not content)."""
    global _labels
    clean: Dict[str, str] = {}
    for key, value in (labels or {}).items():
        if key not in LABEL_KEYS:
            raise ValueError(f"signals label {key!r} is not one of {LABEL_KEYS}")
        if value is None or value == "":
            continue
        if not isinstance(value, (str, int)) or isinstance(value, bool):
            raise ValueError(f"signals.{key} must be a string, got {value!r}")
        text = str(value).strip()
        if not text or len(text) > 120 or "\n" in text:
            raise ValueError(f"signals.{key} must be a single line of at most 120 characters")
        clean[key] = text
    _labels = clean


def trace_labels() -> Dict[str, str]:
    """The labels stamped on every event (1.42.0)."""
    return dict(_labels)


def _app_name() -> Optional[str]:
    return _app or os.environ.get("K9_APP_NAME") or None


def _deliver(name: str, fn: TraceSink, event: Dict[str, Any]) -> None:
    try:
        fn(event)
    except Exception as exc:
        with _lock:
            _failures[name] = _failures.get(name, 0) + 1
            count = _failures[name]
        log.warning("[trace_events] %s failed on a %s event (%d failures so far): %s",
                    name, event.get("type"), count, exc)


def emit_trace_event(event: Dict[str, Any]) -> None:
    """Push one event to the default callback and every attached sink. Never raises.
    Each receiver gets its own copy, stamped with ``trace_id`` (inside a trace_scope()), ``ts``, ``seq``
    and ``app``; a value the emitter set is kept."""
    callback = _trace_callback
    sinks = tuple(_sinks.items())
    to_default = callback is not None and event.get("type") not in SINK_ONLY_TYPES
    if not to_default and not sinks:
        return
    stamped = dict(event)
    tid = _TRACE_ID.get()
    if tid:
        stamped.setdefault("trace_id", tid)
    stamped.setdefault("ts", datetime.now(timezone.utc).isoformat(timespec="milliseconds"))
    stamped.setdefault("seq", next(_SEQ))
    app = _app_name()
    if app:
        stamped.setdefault("app", app)
    for key, value in _labels.items():
        stamped.setdefault(key, value)
    if to_default:
        _deliver(DEFAULT_CALLBACK, callback, dict(stamped))
    for name, fn in sinks:
        _deliver(name, fn, dict(stamped))


# ── Lifecycle and HIL events (1.40.0): emitted only when a named sink is attached ─────────────

def stopped(exc: BaseException, by: str, rule: Optional[str] = None) -> BaseException:
    """Name what blocked or held a request on the exception that says so: ``by`` the component (a Shield check's
    class, ``GraniteGuardian``, ``VisionGovernance``, a rules agent's name), ``rule`` the rule it applied, if any.
    The Lifecycle error events the exception passes through carry both (``stopped_by``, ``stopped_rule``), so a
    record names what stopped a request even where its message, which can quote the document, is not kept.
    Unreleased (1.51.0): before, a sink had only the exception's class (``PermissionError``) to go by.
    Returns ``exc``: ``raise stopped(PermissionError(...), "PromptInjectionCheck")``."""
    try:
        exc.k9_stopped_by = by
        exc.k9_stopped_rule = rule
    except AttributeError:            # an exception type that takes no attributes: named nowhere, still raised
        pass
    return exc


def _stopped_fields(exc: BaseException) -> Dict[str, Any]:
    by = getattr(exc, "k9_stopped_by", None)
    if not by:
        return {}
    rule = getattr(exc, "k9_stopped_rule", None)
    return {"stopped_by": by, **({"stopped_rule": rule} if rule else {})}


def _error_kind(exc: BaseException) -> str:
    from k9_aif_abb.k9_core.orchestration.hil_signal import RequiresHIL
    if isinstance(exc, RequiresHIL):
        return "hil"
    if isinstance(exc, PermissionError):
        return "blocked"
    return "failure"


@contextmanager
def lifecycle(level: str, name: str, **fields: Any) -> Iterator[None]:
    """Emit ``Lifecycle`` start, then end or error, around the block (router, orchestrator, squad,
    agent). The error event says how the block ended (``kind``: ``failure``, ``blocked`` by
    governance, or ``hil``, a person needed) and the exception propagates unchanged. Nothing is
    emitted, and nothing timed, when no sink is attached as the block starts."""
    if not _sinks:
        yield
        return
    base = {"type": "Lifecycle", "level": level, "name": name, **fields}
    emit_trace_event({**base, "phase": "start"})
    t0 = time.monotonic()
    try:
        yield
    except BaseException as exc:
        emit_trace_event({**base, "phase": "error", "duration_ms": int((time.monotonic() - t0) * 1000),
                          "kind": _error_kind(exc), "error_type": type(exc).__name__,
                          "error": str(exc)[:_ERROR_TEXT_MAX], **_stopped_fields(exc)})
        raise
    emit_trace_event({**base, "phase": "end", "duration_ms": int((time.monotonic() - t0) * 1000)})


# Objects whose traced method is running on this call path: a subclass calling super() is one run.
_IN_LIFECYCLE: contextvars.ContextVar = contextvars.ContextVar("k9_in_lifecycle", default=frozenset())


def traced(level: str, name_of: Callable[[Any], str],
           fields_of: Optional[Callable[..., Dict[str, Any]]] = None):
    """Decorator for the framework's entry methods (``BaseRouter.route``, ``BaseSquad.execute``,
    the ``BaseAgent`` wrapper): Lifecycle events around each run, sync or async. A call made while
    the same object's traced method is already running (``super().execute()``) is part of that run
    and emits nothing. Applied when a class is defined, so an override is traced too.
    ``fields_of(self, *args, **kwargs)`` adds fields to the events (e.g. the router's ``event_type``)."""
    def _fields(obj, args, kwargs):
        if fields_of is None or not _sinks:
            return {}
        try:
            return fields_of(obj, *args, **kwargs) or {}
        except Exception as exc:          # a field we could not read never stops the call
            log.warning("[trace_events] %s fields not read: %s", level, exc)
            return {}

    def decorate(fn):
        if getattr(fn, "_k9_traced", False):
            return fn

        def _enter(obj):
            running = _IN_LIFECYCLE.get()
            key = (level, id(obj))
            return None if key in running else _IN_LIFECYCLE.set(running | {key})

        if inspect.iscoroutinefunction(fn):
            @functools.wraps(fn)
            async def wrapper(self, *args, **kwargs):
                token = _enter(self)
                if token is None:
                    return await fn(self, *args, **kwargs)
                try:
                    with lifecycle(level, name_of(self), **_fields(self, args, kwargs)):
                        return await fn(self, *args, **kwargs)
                finally:
                    _IN_LIFECYCLE.reset(token)
        else:
            @functools.wraps(fn)
            def wrapper(self, *args, **kwargs):
                token = _enter(self)
                if token is None:
                    return fn(self, *args, **kwargs)
                try:
                    with lifecycle(level, name_of(self), **_fields(self, args, kwargs)):
                        return fn(self, *args, **kwargs)
                finally:
                    _IN_LIFECYCLE.reset(token)
        wrapper._k9_traced = True
        return wrapper
    return decorate


def emit_hil_event(phase: str, correlation_id: Optional[str], **fields: Any) -> None:
    """Emit a ``HIL`` event (``raised``, ``resumed``) when a named sink is attached. Fields that are
    ``None`` are left out."""
    if not _sinks:
        return
    event = {"type": "HIL", "phase": phase, "correlation_id": correlation_id}
    event.update({k: v for k, v in fields.items() if v is not None})
    emit_trace_event(event)
