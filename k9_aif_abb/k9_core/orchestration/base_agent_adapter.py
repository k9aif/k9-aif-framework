# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Ravi Natarajan
# K9-AIF Framework
"""
BaseAgentAdapter: connects an external agent framework to K9-AIF, in the place of an Orchestrator.

One governed flow for every agent framework, in this order::

    governance configured -> Zero Trust -> request checked -> run_agent() -> answer checked -> result

A subclass writes only what is specific to its framework: ``run_agent()``, and the connection from the
framework's tool calls to ``approve_tool_call()``. ``run_agent()`` refuses to start outside that flow, so an
adapter cannot skip a check by overriding ``execute_flow()``.

What the base class cannot do is make an outside SDK ask. Each adapter connects its own SDK, says in
``coverage`` what it covers, and proves it with ``AgentAdapterContract`` (``k9_aif_abb/tests/agent_adapter_contract.py``).
"""

from __future__ import annotations

import asyncio
import contextvars
import functools
import inspect
from abc import abstractmethod
from contextlib import contextmanager
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, ClassVar, Dict, List, Mapping, Optional

from k9_aif_abb.k9_core.base_adapter import BaseAdapter
from k9_aif_abb.k9_core.governance.call_context import governed_call
from k9_aif_abb.k9_core.governance.pipeline import assert_governed
from k9_aif_abb.k9_core.orchestration.base_orchestrator import BaseOrchestrator
from k9_aif_abb.k9_core.orchestration.hil_resume import resumed_flow
from k9_aif_abb.k9_core.tools.base_tool_dispatcher import BaseToolDispatcher, gate_enabled
from k9_aif_abb.k9_core.tools.tool_gate_context import GateSession, gate_session
from k9_aif_abb.k9_security.tool_result_guard import check_tool_call
from k9_aif_abb.k9_security.vulnerability.review_state import approved_reviews
from k9_aif_abb.k9_utils.async_bridge import run_sync
from k9_aif_abb.k9_utils.trace_events import trace_id_from, trace_scope

# Who is asking, as Zero Trust reads it.
IDENTITY_KEYS = ("principal_id", "roles", "tenant_id", "trust_zone", "request_id", "session_id",
                 "data_sensitivity", "_k9_identity")


class Coverage(str, Enum):
    """How far an adapter covers one point."""
    COVERED = "covered"
    MARKED_TOOLS = "marked tools only"      # with @govern_tool_call / @govern_tool_result on the tool
    NOT_COVERED = "not covered"


# Covered for every adapter, by the flow below.
ALWAYS_COVERED = ("zero_trust", "request", "final_answer")
# Each adapter states these.
COVERAGE_POINTS = ("tool_calls", "tool_results", "built_in_tools", "model_choice", "model_calls", "human_review")


class MappedPayload(dict):
    """What a payload mapper hands to the adapter when it reshapes the caller's payload. ``caller`` is that payload,
    so that Zero Trust and the trace id still come from it. Identity is never read from a nested field of the
    request: the Router's edge strips identity claims at the top level only."""

    def __init__(self, mapped: Dict[str, Any], caller: Optional[Dict[str, Any]]) -> None:
        super().__init__(mapped)
        self.caller = caller or {}


@dataclass
class _AgentRun:
    """One run in progress."""
    adapter: "BaseAgentAdapter"
    caller: Dict[str, Any]                                  # the payload as the caller sent it
    admitted: bool = False                                  # Zero Trust and the request check have passed
    errors: List[BaseException] = field(default_factory=list)   # raised in a tool, kept for the caller


_RUN: contextvars.ContextVar = contextvars.ContextVar("k9_agent_adapter_run", default=None)


def _only_in_governed_flow(fn):
    """``run_agent()`` starts only from ``execute_flow()``, after the request was admitted."""
    def check(self) -> None:
        run = _RUN.get()
        if run is None or run.adapter is not self or not run.admitted:
            raise PermissionError(f"[{type(self).__name__}] run_agent() runs only inside execute_flow(), after "
                                  "Zero Trust and the request check")

    if inspect.iscoroutinefunction(fn):
        @functools.wraps(fn)
        async def run_agent(self, *args, **kwargs):
            check(self)
            return await fn(self, *args, **kwargs)
    else:
        @functools.wraps(fn)
        def run_agent(self, *args, **kwargs):
            check(self)
            return fn(self, *args, **kwargs)
    return run_agent


class BaseAgentAdapter(BaseOrchestrator, BaseAdapter):
    """
    Connects an external agent framework to K9-AIF, in the place of an Orchestrator.

    A subclass defines:

    - ``coverage``: one ``Coverage`` for each of ``COVERAGE_POINTS``. Required on the class that defines
      ``run_agent()``.
    - ``run_agent(request, payload)``: runs the framework on the checked request and returns its result. ``async``
      when the framework is async; a plain method otherwise (it then never runs inside an event loop of ours).
    - ``answer_of(result)``: the final answer, as the payload to check.

    and, for a framework whose tool calls can be intercepted, asks ``approve_tool_call()`` before each one.
    """

    coverage: ClassVar[Mapping[str, Coverage]]
    status_prefix: ClassVar[str] = "AgentRun"       # "<prefix>Started" / "<prefix>Completed"

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        fn = cls.__dict__.get("run_agent")
        if fn is None or getattr(fn, "__isabstractmethod__", False):
            return
        stated = cls.__dict__.get("coverage") or {}
        wrong = set(stated) ^ set(COVERAGE_POINTS)
        if wrong or not all(isinstance(v, Coverage) for v in stated.values()):
            raise TypeError(f"{cls.__name__} defines run_agent(), so it must state a Coverage for each of "
                            f"{list(COVERAGE_POINTS)}; check {sorted(wrong) or 'the values'}")
        cls.run_agent = _only_in_governed_flow(fn)

    def __init__(self, adapter_name: Optional[str] = None, **base_orchestrator_kwargs: Any) -> None:
        BaseAdapter.__init__(self, adapter_name=adapter_name)
        BaseOrchestrator.__init__(self, **base_orchestrator_kwargs)

    @classmethod
    def covers(cls) -> Dict[str, Coverage]:
        """Everything this adapter covers and doesn't."""
        return {**{point: Coverage.COVERED for point in ALWAYS_COVERED}, **cls.coverage}

    # ── what a subclass writes ───────────────────────────────────────────

    @abstractmethod
    def run_agent(self, request: Dict[str, Any], payload: Dict[str, Any]) -> Any:
        """Run the agent framework on the checked request. ``payload`` is what the caller sent."""

    @abstractmethod
    def answer_of(self, result: Any) -> Any:
        """The final answer in ``result``, as the payload governance checks."""

    def with_checked_answer(self, result: Any, checked: Any) -> Any:
        """What the caller gets. ``checked`` is what governance returned for ``answer_of(result)``."""
        return result

    def status_details(self, result: Any = None) -> Dict[str, Any]:
        """Extra fields for the started (``result`` is None) and completed status events."""
        return {}

    def on_checked(self, gate: str) -> None:
        """The request (``ingress``) or the answer (``egress``) passed its check."""

    # ── BaseAdapter contract (thin; the payload mapper normalizes once, at the facade) ──

    def adapt_input(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        return payload or {}

    def adapt_output(self, result: Any) -> Any:
        return result

    # ── the governed flow ────────────────────────────────────────────────

    def execute_flow(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        self._start(payload)
        if not inspect.iscoroutinefunction(self.run_agent):
            return self._flow_sync(payload)
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(self._flow_async(payload))
        raise RuntimeError(f"[{type(self).__name__}] execute_flow() was called inside a running event loop. "
                           "Use 'await adapter.execute_flow_async(payload)' there.")

    async def execute_flow_async(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """``execute_flow()`` for callers already inside an event loop."""
        if not inspect.iscoroutinefunction(self.run_agent):
            return await asyncio.to_thread(self.execute_flow, payload)
        with resumed_flow(self, payload) as checked:       # a person's decision in it must be the recorded one
            self._start(checked)
            return await self._flow_async(checked)

    def _start(self, payload: Dict[str, Any]) -> None:
        assert_governed(self.governance, self.layer, self.logger)
        self.validate_payload(payload)

    @contextmanager
    def _run_scope(self, payload: Dict[str, Any]):
        caller = payload.caller if isinstance(payload, MappedPayload) else (payload or {})
        run = _AgentRun(self, caller)
        token = _RUN.set(run)
        try:
            with governed_call(self), trace_scope(trace_id_from(caller)), approved_reviews(payload):
                yield run
        finally:
            _RUN.reset(token)

    def _flow_sync(self, payload: Dict[str, Any]) -> Any:
        with self._run_scope(payload) as run:
            request = run_sync(self._admit_request(run, payload))
            with self._tool_gate() as session:
                try:
                    result = self.run_agent(request, payload)
                except Exception:
                    self._raise_held(run, session)
                    raise
            self._raise_held(run, session)
            return run_sync(self._check_answer(result))

    async def _flow_async(self, payload: Dict[str, Any]) -> Any:
        with self._run_scope(payload) as run:
            request = await self._admit_request(run, payload)
            with self._tool_gate() as session:
                try:
                    result = await self.run_agent(request, payload)
                except Exception:
                    self._raise_held(run, session)
                    raise
            self._raise_held(run, session)
            return await self._check_answer(result)

    async def _admit_request(self, run: _AgentRun, payload: Dict[str, Any]) -> Dict[str, Any]:
        request = self.adapt_input(payload)
        if isinstance(request, MappedPayload):
            request = dict(request)
        zt = self.apply_zero_trust({**request, **run.caller})       # action_type, roles, ... as the caller sent them
        if not zt["allowed"]:
            raise PermissionError(f"[{type(self).__name__}] Zero Trust denied the run: {zt.get('reason')}")
        request = await self.apply_pre_governance(request, self.checkpoint("ingress")) or request
        run.admitted = True
        self.on_checked("ingress")
        self.publish_status(f"{self.status_prefix}Started", {"adapter": self.adapter_name, **self.status_details()})
        return request

    async def _check_answer(self, result: Any) -> Any:
        checked = await self.apply_post_governance(self.answer_of(result), self.checkpoint("egress"))
        self.on_checked("egress")
        self.publish_status(f"{self.status_prefix}Completed",
                            {"adapter": self.adapter_name, **self.status_details(result)})
        return self.adapt_output(self.with_checked_answer(result, checked))

    @contextmanager
    def _tool_gate(self):
        """With ``security.tool_gate.enabled``, a tool that calls a ``BaseConnector`` is proposed to the
        dispatcher, whichever framework the agent runs on."""
        if not gate_enabled(self.config):
            yield None
            return
        with gate_session(GateSession(BaseToolDispatcher.from_config(self.config, governance=self.governance),
                                      agent_id=self.adapter_name)) as session:
            yield session

    @staticmethod
    def _raise_held(run: _AgentRun, session: Optional[GateSession]) -> None:
        """What a tool raised keeps its own type (``RequiresHIL`` above all), even if the SDK swallowed it."""
        if run.errors:
            raise run.errors[0]
        if session is not None and session.pending:
            raise session.pending[0]

    def checkpoint(self, name: str) -> Dict[str, Any]:
        return {**self._governance_context(), "checkpoint": name}

    # ── tool calls: the one approval point ────────────────────────────────

    async def approve_tool_call(self, tool_name: str, arguments: Dict[str, Any]) -> Optional[str]:
        """
        K9-AIF's decision on one tool call, before it runs: ``None`` when it may, otherwise the reason it may not.

        Zero Trust first, for the action ``agent_tool:<name>`` (one role policy for every framework), then
        governance on the name and arguments. An error in a check is raised: nobody approved the call.
        """
        zt = self.apply_zero_trust({**self.caller_identity, "action_type": f"agent_tool:{tool_name}",
                                    "tool_name": tool_name, "tool_arguments": arguments})
        if not zt["allowed"]:
            reason = f"Tool call refused by Zero Trust: {zt.get('reason')}"
        else:
            try:
                await check_tool_call(self.governance, tool_name, arguments, ctx=self.checkpoint("tool_call"))
                return None
            except PermissionError as exc:
                reason = f"Tool call refused by governance: {exc}"
        self.logger.warning("[%s] tool call REFUSED tool=%s: %s", type(self).__name__, tool_name, reason)
        return reason

    @property
    def caller_identity(self) -> Dict[str, Any]:
        """The ``IDENTITY_KEYS`` the caller's payload holds, during a run."""
        run = _RUN.get()
        if run is None or run.adapter is not self:
            return {}
        return {k: run.caller[k] for k in IDENTITY_KEYS if k in run.caller}

    def hold_tool_error(self, exc: BaseException) -> None:
        """For an SDK that turns a tool's exception into text for the model: the run raises ``exc`` itself."""
        run = _RUN.get()
        if run is not None and run.adapter is self:
            run.errors.append(exc)

    @property
    def tool_error_held(self) -> bool:
        run = _RUN.get()
        return run is not None and run.adapter is self and bool(run.errors)
