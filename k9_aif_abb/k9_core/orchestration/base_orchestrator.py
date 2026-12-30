# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Ravi Natarajan
# K9-AIF Framework

# K9-AIF - Base Orchestrator
# Abstract orchestrator foundation for coordinating multiple agents.

import asyncio
import concurrent.futures
import contextvars
import functools
import inspect
import logging
from abc import ABC, abstractmethod
from typing import Any, Coroutine, Dict, Optional

from k9_aif_abb.k9_core.governance.pipeline import NoopGovernance, is_permissive_env, require_governance
from k9_aif_abb.k9_core.identity.caller_context import CallerContext, caller_scope
from k9_aif_abb.k9_core.orchestration.hil_resume import resumed_flow
from k9_aif_abb.k9_core.orchestration.hil_signal import RequiresHIL
from k9_aif_abb.k9_security.vulnerability.review_state import approved_reviews, carried_state
from k9_aif_abb.k9_utils.trace_events import emit_trace_event, lifecycle, trace_id_from, trace_scope
from k9_aif_abb.k9_utils.config_flags import config_flag


def resume_payload_with_state(payload: Dict[str, Any], resume_state: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """The payload to resume with (1.29.0): the original payload, plus the raiser's ``resume_state`` under
    ``_k9_resume`` when there is one. Kept out of the reviewer's ``context``."""
    # reviews already approved in this flow stay approved across a later pause (1.45.0)
    state = {**carried_state(payload), **(resume_state or {})}
    if not state:
        return payload
    return {**payload, "_k9_resume": state}


from k9_aif_abb.k9_utils.async_bridge import run_sync as _run_coro_sync  # noqa: E402  (one bridge, 1.31.0)
from k9_aif_abb.k9_utils.async_bridge import resolve as _run_coro_sync_if_needed  # noqa: E402

# Optional Zero Trust runtime enforcement layer
try:
    from k9_aif_abb.k9_security.zero_trust.context import (
        ExecutionContext,
        IdentityContext,
        AttributeContext,
        DestinationContext,
    )
    from k9_aif_abb.k9_security.zero_trust.guards import (
        BaseZeroTrustGuard,
        DefaultZeroTrustGuard,
    )
    from k9_aif_abb.k9_security.zero_trust.enforcers import (
        BasePolicyEnforcer,
        RuntimePolicyEnforcer,
    )

    from k9_aif_abb.k9_security.zero_trust.identity import (
        BaseIdentityResolver,
        build_identity_resolver,
    )

    ZERO_TRUST_AVAILABLE = True
    ZERO_TRUST_IMPORT_ERROR = None
except ImportError as _zt_import_error:
    ZERO_TRUST_AVAILABLE = False
    ZERO_TRUST_IMPORT_ERROR = repr(_zt_import_error)
    ExecutionContext = None
    IdentityContext = None
    AttributeContext = None
    DestinationContext = None
    BaseZeroTrustGuard = None
    DefaultZeroTrustGuard = None
    BasePolicyEnforcer = None
    RuntimePolicyEnforcer = None


def _checked_flow(fn):
    """``execute_flow()`` inside ``resumed_flow()``, sync or async."""
    def _with(payload, args, kwargs):
        return ((payload,) + tuple(args[1:]), kwargs) if args else (args, {**kwargs, "payload": payload})

    def _payload(args, kwargs):
        return args[0] if args else kwargs.get("payload")

    if inspect.iscoroutinefunction(fn):
        @functools.wraps(fn)
        async def flow(self, *args, **kwargs):
            with resumed_flow(self, _payload(args, kwargs)) as payload:
                args, kwargs = _with(payload, args, kwargs)
                return await fn(self, *args, **kwargs)
    else:
        @functools.wraps(fn)
        def flow(self, *args, **kwargs):
            with resumed_flow(self, _payload(args, kwargs)) as payload:
                args, kwargs = _with(payload, args, kwargs)
                return fn(self, *args, **kwargs)
    flow._k9_checked = True
    return flow


class BaseOrchestrator(ABC):
    """
    BaseOrchestrator
    =================
    Abstract base class for all orchestrators in the K9-AIF framework.

    Cardinality: Router 1→N Orchestrators, Orchestrator 1→N Squads, Squad 1→N Agents.
    Use ``execute_squads()`` for multi-squad execution with optional parallelism.

    Supports:
    - 1 or more squads (sequential or parallel via execute_squads)
    - monitoring
    - message bus publishing
    - governance pre/post processing
    - optional Zero Trust execution enforcement
    """

    layer: str = "Orchestrator Base"

    def __init_subclass__(cls, **kwargs):
        """Every ``execute_flow()`` starts from a checked payload (1.53.0): a person's decision in it must be the
        one recorded for a case that was waiting (``hil_resume``), or the request is refused."""
        super().__init_subclass__(**kwargs)
        fn = cls.__dict__.get("execute_flow")
        if fn is not None and not getattr(fn, "__isabstractmethod__", False) and not getattr(fn, "_k9_checked", False):
            cls.execute_flow = _checked_flow(fn)

    # ------------------------------------------------------------------
    def __init__(
        self,
        config: Optional[Dict[str, Any]] = None,
        monitor=None,
        message_bus=None,
        governance=None,
        zero_trust_guard=None,
        policy_enforcer=None,
        enable_zero_trust: Optional[bool] = None,
        identity_resolver=None,
        session_manager=None,
        hil_state_store=None,
        context_state=None,
        origin=None,
        squads=None,
    ):
        self.config = config or {}
        # The squad layer (1.18.1): a SquadLoader built at the application entry
        # point (SquadLoader.from_agents). The orchestrator loads squads by file
        # and id through it and never names, imports or registers an agent.
        self.squads = squads
        self.monitor = monitor
        self.message_bus = message_bus
        self.governance = require_governance(governance, self.config.get("k9_env"))
        self._session_manager = session_manager or self._bootstrap_session(self.config)
        # Shared with whichever Router resolves this Orchestrator's HIL
        # replies -- must be the *same* store instance/backing DB on both
        # sides, or a reply can never find the pending row it resolves.
        # None is a legitimate default (BaseHILOrchestrator bootstraps its
        # own); pass this explicitly whenever a Router elsewhere shares
        # persistence with this Orchestrator's HIL requests.
        self.hil_state_store = hil_state_store

        # Live enterprise context (1.17): a BaseContextState kept current by the
        # context fabric (ContextIngest). When set, execute_squads() adds the
        # current value of every entity named in payload["live_context_refs"]
        # as payload["live_context"]. None (default) changes nothing.
        self.context_state = context_state
        # k9x Origin (1.18): each squad gets the live_context it declares in origin.yaml,
        # resolved before it runs. Supersedes context_state when both are given.
        self.origin = origin

        # Where Zero Trust gets caller identity from (None -> security.identity.mode,
        # default 'payload' in 1.x). See k9_security/zero_trust/identity.py.
        self.identity_resolver = identity_resolver

        self.enable_zero_trust = (
            enable_zero_trust
            if enable_zero_trust is not None
            else bool(config_flag(self.config.get("enable_zero_trust"), False))
        )

        # Zero Trust enabled but its package failed to import (1.26): production refuses to
        # start; development/test keep the logged allow. Before 1.26 every environment allowed.
        if (
            self.enable_zero_trust
            and not ZERO_TRUST_AVAILABLE
            and not is_permissive_env(self.config.get("k9_env"))
        ):
            raise RuntimeError(
                "Zero Trust is enabled but the zero trust package could not be imported "
                f"({ZERO_TRUST_IMPORT_ERROR}). Production refuses to run without it; fix the "
                "import, disable enable_zero_trust, or set K9_ENV=development."
            )

        if self.enable_zero_trust and ZERO_TRUST_AVAILABLE:
            self.zero_trust_guard = zero_trust_guard or DefaultZeroTrustGuard()
            self.policy_enforcer = policy_enforcer or RuntimePolicyEnforcer()
        else:
            self.zero_trust_guard = None
            self.policy_enforcer = None

        self.logger = logging.getLogger(self.__class__.__name__)
        self.logger.debug(f"[{self.layer}] Initialized with config: {self.config}")

        # Acting for the caller on outbound calls (1.36.0, opt-in): see k9_core/identity/.
        from k9_aif_abb.k9_factories.credential_broker_factory import CredentialBrokerFactory
        self._on_behalf_of = CredentialBrokerFactory.configure(self.config)

        # K9X Signals (1.40.0, opt-in): signals.enabled attaches the process's trace sink.
        from k9_aif_abb.k9_factories.signal_sink_factory import SignalSinkFactory
        SignalSinkFactory.configure(self.config)

    # ------------------------------------------------------------------
    @abstractmethod
    def execute_flow(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        raise NotImplementedError("Subclasses must implement execute_flow()")

    # ------------------------------------------------------------------
    def execute_squads(
        self,
        squads,
        payload: Dict[str, Any],
        parallel: bool = False,
    ) -> Dict[str, Dict[str, Any]]:
        """
        Execute one or more squads owned by this orchestrator.

        An Orchestrator owns 1 or more Squads, each with its own team of
        Agents. When ``parallel=True``, squads execute concurrently via a
        thread pool; results are namespaced by squad_id to prevent collision.

        Returns ``{squad_id: squad_result, ...}`` — one entry per squad.

        Sequential (default) is appropriate when squads feed into each other.
        Parallel is appropriate for cross-cutting or independent squads.
        """
        if not squads:
            return {}
        with resumed_flow(self, payload) as payload:    # also when called from an entry point of its own
            return self._execute_squads_traced(squads, payload, parallel)

    def _execute_squads_traced(self, squads, payload: Dict[str, Any], parallel: bool) -> Dict[str, Dict[str, Any]]:
        with trace_scope(trace_id_from(payload)), approved_reviews(payload):   # one id across this whole run
            # Lifecycle events (1.40.0): one orchestrator run per execute_squads() call
            with lifecycle("orchestrator", self.layer, squads=[getattr(s, "squad_id", None) for s in squads],
                           parallel=bool(parallel and len(squads) > 1)):
                with caller_scope(self._acting_for(payload)):   # on_behalf_of (1.36.0); None when off
                    return self._execute_squads(squads, payload, parallel)

    def _acting_for(self, payload: Dict[str, Any]):
        """The verified caller this flow acts for (on_behalf_of, 1.36.0), or None.

        Only a signed identity counts (``security.identity.mode: signed`` is required
        when on_behalf_of is on). Unverified -> None, and a connector configured with
        ``on_behalf_of`` then refuses the call instead of using a shared key."""
        if not getattr(self, "_on_behalf_of", False) or not isinstance(payload, dict):
            return None
        resolved = self._resolve_identity(payload, None, "orchestrator")
        if not resolved.verified:
            self.logger.warning("[%s] on_behalf_of: no verified caller for this flow; calls that act "
                                "for the caller will be refused", self.layer)
            return None
        ident = resolved.identity
        return CallerContext(principal_id=ident.principal_id, principal_type=ident.principal_type,
                             roles=list(ident.roles or []), tenant_id=ident.tenant_id,
                             subject_token_ref=resolved.token_ref,
                             request_id=payload.get("request_id") or payload.get("correlation_id"))

    def _execute_squads(self, squads, payload: Dict[str, Any], parallel: bool) -> Dict[str, Dict[str, Any]]:
        if self.origin is None:
            payload = self.enrich_with_live_context(payload)

        if not parallel or len(squads) <= 1:
            results = {}
            for squad in squads:
                self.logger.info(
                    "[%s] Executing squad: %s (sequential)", self.layer, squad.squad_id,
                )
                result = _run_coro_sync_if_needed(squad.execute(self._with_origin(squad, payload)))
                results[squad.squad_id] = result
            return results

        from concurrent.futures import ThreadPoolExecutor, as_completed

        self.logger.info(
            "[%s] Executing %d squads in parallel: %s",
            self.layer, len(squads), [s.squad_id for s in squads],
        )
        results = {}
        failures = []
        with ThreadPoolExecutor(max_workers=len(squads)) as executor:
            futures = {
                executor.submit(contextvars.copy_context().run, squad.execute,   # same trace id per thread
                                self._with_origin(squad, {**payload})): squad
                for squad in squads
            }
            for future in as_completed(futures):
                squad = futures[future]
                try:
                    results[squad.squad_id] = _run_coro_sync_if_needed(future.result())
                except RequiresHIL:
                    # Never swallow a HIL signal into a generic failure --
                    # cancel remaining futures and propagate immediately so
                    # the caller's own `except RequiresHIL` catches it, same
                    # as the sequential path already does for free.
                    for other in futures:
                        other.cancel()
                    raise
                except Exception as exc:
                    self.logger.error(
                        "[%s] Squad %s failed: %s", self.layer, squad.squad_id, exc,
                    )
                    failures.append((squad.squad_id, exc))
        # Failures propagate (as on the sequential path): the squads still running were let finish, then the
        # first failure is raised, so the orchestrator records it instead of reporting a completed run. Before
        # 1.19.0 a failed squad became {"status": "failed"} in the results and execute_squads() returned normally.
        if failures:
            squad_id, exc = failures[0]
            others = [s for s, _ in failures[1:]]
            if others:
                exc.add_note(f"other failed squads in the same parallel run: {', '.join(others)}")
            exc.add_note(f"raised by squad {squad_id} (parallel run; completed: {', '.join(results) or 'none'})")
            raise exc
        return results

    # ------------------------------------------------------------------
    def _with_origin(self, squad, payload: Dict[str, Any]) -> Dict[str, Any]:
        """The squad's declared live_context from k9x Origin (plus any live_context_refs)."""
        if self.origin is None or not isinstance(payload, dict):
            return payload
        live = self.origin.resolve_for_squad(getattr(squad, "squad_id", ""), payload)
        if not live:
            return payload
        emit_trace_event({
            "type": "LiveContext", "agent": self.layer, "squad": getattr(squad, "squad_id", ""),
            "refs": list(live), "ages": {k: v.get("age_seconds") for k, v in live.items()},
            "flagged": [k for k, v in live.items()
                        if any((v.get("flags") or {}).get(f) for f in ("quarantined", "in_review", "conflict", "verification_failed"))],
        })
        return {**payload, "live_context": {**(payload.get("live_context") or {}), **live}}

    # ------------------------------------------------------------------
    def enrich_with_live_context(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """
        Add live enterprise state to the payload before squads run.

        ``payload["live_context_refs"]`` names the entities the flow is about, as
        ``"invoice:INV-1001"`` strings or ``{"entity": ..., "id": ...}`` dicts.
        Each becomes an entry in ``payload["live_context"]`` with the value,
        ``as_of``, ``age_seconds``, ``stale`` and source event — what is true now,
        not what was true when the request was made. Agents read it like any
        other payload key; one that must re-check just before acting asks the
        context MCP server (``ContextMCPServer``) instead.

        Unchanged payload when no context_state is configured or no refs are given.
        """
        refs = payload.get("live_context_refs") if isinstance(payload, dict) else None
        if self.context_state is None or not refs:
            return payload
        live: Dict[str, Any] = {}
        for ref in refs:
            if isinstance(ref, dict):
                entity, entity_id = ref.get("entity"), ref.get("id")
            else:
                entity, _, entity_id = str(ref).partition(":")
            if not entity or not entity_id:
                continue
            live[f"{entity}:{entity_id}"] = self.context_state.get_current(entity, entity_id)
        emit_trace_event({
            "type": "LiveContext", "agent": self.layer, "refs": list(live),
            "ages": {k: v.get("age_seconds") for k, v in live.items()},
            "stale": [k for k, v in live.items() if v.get("stale")],
        })
        return {**payload, "live_context": {**(payload.get("live_context") or {}), **live}}

    # ------------------------------------------------------------------
    def publish_status(self, status: str, context: Dict[str, Any]):
        event = {"status": status, **context}
        if self.message_bus:
            self.message_bus.publish(event)
        if self.monitor:
            self.monitor.record_event(event)
        self.logger.info(f"[{self.layer}] Status event: {event}")

    # ------------------------------------------------------------------
    async def apply_pre_governance(
        self,
        payload: Dict[str, Any],
        ctx: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:

        result = self.governance.pre_process(
            payload,
            ctx or self._governance_context(),
        )
        if inspect.isawaitable(result):
            result = await result
        return result

    # ------------------------------------------------------------------
    async def apply_post_governance(
        self,
        payload: Dict[str, Any],
        ctx: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:

        result = self.governance.post_process(
            payload,
            ctx or self._governance_context(),
        )
        if inspect.isawaitable(result):
            result = await result
        return result

    # ------------------------------------------------------------------
    def apply_zero_trust(
        self,
        payload: Dict[str, Any],
        ctx: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """
        Applies the K9 Zero Trust Execution Layer.

        This is intentionally separate from governance:
        - governance defines policy intent
        - zero trust enforces execution-time control
        """

        if not self.enable_zero_trust:
            emit_trace_event({
                "type": "ZeroTrust", "agent": self.layer, "decision": "BYPASSED",
                "allowed": True, "risk": 0.0, "reason": "Zero Trust disabled",
            })
            return {
                "allowed": True,
                "decision": "BYPASSED",
                "reason": "Zero Trust disabled",
                "risk_score": 0.0,
                "obligations": [],
                "payload": payload,
            }

        if not ZERO_TRUST_AVAILABLE:
            # Normally unreachable in production (the constructor refuses); kept for a flag
            # switched on after construction. Fail closed outside development/test (1.26).
            permissive = is_permissive_env(self.config.get("k9_env"))
            decision = "UNAVAILABLE_BYPASS" if permissive else "UNAVAILABLE_DENY"
            reason = "Zero Trust package unavailable"
            self.logger.warning(
                "[ZeroTrust] Enabled but zero trust package is unavailable (%s). %s.",
                ZERO_TRUST_IMPORT_ERROR,
                "Allowing (development/test)" if permissive else "Denying",
            )
            emit_trace_event({
                "type": "ZeroTrust", "agent": self.layer, "decision": decision,
                "allowed": permissive, "risk": 0.0 if permissive else 1.0, "reason": reason,
            })
            return {
                "allowed": permissive,
                "decision": decision,
                "reason": reason,
                "risk_score": 0.0 if permissive else 1.0,
                "obligations": [],
                "payload": payload,
            }

        execution_context = self._zero_trust_context(payload, ctx)

        decision = self.zero_trust_guard.evaluate(execution_context)
        decision = self.policy_enforcer.enforce(execution_context, decision)

        self.logger.info(
            "[ZeroTrust] decision=%s allowed=%s risk=%s reason=%s",
            decision.decision.value,
            decision.allowed,
            decision.risk_score,
            decision.reason,
        )
        emit_trace_event({
            "type": "ZeroTrust", "agent": self.layer, "decision": decision.decision.value,
            "allowed": decision.allowed, "risk": decision.risk_score, "reason": decision.reason,
        })

        return {
            "allowed": decision.allowed,
            "decision": decision.decision.value,
            "reason": decision.reason,
            "risk_score": decision.risk_score,
            "obligations": decision.obligations,
            "payload": execution_context.payload,
        }

    # ------------------------------------------------------------------
    def apply_shield(
        self,
        payload: Dict[str, Any],
        ctx: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """
        Applies k9x_Shield (whatever `self.governance` resolves to — e.g.
        ShieldGovernance) at the Orchestrator boundary, ingress-style: this
        is the outermost gate in an app with no Router layer (most
        generated scaffolds — see CLAUDE.md's Security / Vulnerability
        section). Mirrors apply_zero_trust()'s ergonomics deliberately —
        same {"allowed", "payload", "reason"} shape — so a generated
        orchestrator's execute_flow() can call both the same way:

            sh = self.apply_shield(payload)
            if not sh["allowed"]:
                return {"status": "denied", "reason": sh["reason"]}
            payload = sh["payload"]

        Sync wrapper around the async apply_pre_governance() — execute_flow()
        is a sync contract. NoopGovernance makes this a true no-op (always
        allowed); a governance backend that can't BLOCK (only annotates)
        never raises here and is silently treated as always-allowed, same
        caveat as apply_pre_governance() itself.
        """
        try:
            checked_payload = _run_coro_sync(self.apply_pre_governance(payload, ctx))
        except PermissionError as exc:
            self.logger.warning("[%s] Shield DENIED reason=%s", self.layer, exc)
            return {"allowed": False, "reason": str(exc), "payload": payload}
        except RequiresHIL as exc:
            # 1.45.0: not allowed until a person decides; the caller returns self.handle_requires_hil(
            # sh["requires_hil"], payload). A caller that only reads "allowed" denies it, which is safe.
            self.logger.warning("[%s] Shield REQUIRES HIL reason=%s", self.layer, exc.reason)
            return {"allowed": False, "reason": exc.reason, "payload": payload, "requires_hil": exc}

        return {"allowed": True, "reason": "Shield check passed", "payload": checked_payload}

    # ------------------------------------------------------------------
    def handle_requires_hil(
        self,
        exc: "RequiresHIL",
        payload: Dict[str, Any],
    ) -> Dict[str, Any]:
        """
        Catch point for ``RequiresHIL`` raised by an Agent or Squad this
        Orchestrator owns. Delegates the actual publish + persist to a
        ``BaseHILOrchestrator`` (or subclass) -- this Orchestrator never
        touches Kafka itself for this; it hands off.

        SBB usage, in a concrete ``execute_flow()``::

            from k9_aif_abb.k9_core.orchestration.hil_signal import RequiresHIL

            def execute_flow(self, payload):
                try:
                    results = self.execute_squads([self.fraud_squad], payload)
                except RequiresHIL as exc:
                    return self.handle_requires_hil(exc, payload)
                return {"status": "completed", **results}

        ``resume_module``/``resume_class`` default to *this* Orchestrator
        (the one that caught the exception) -- the common case is
        "re-invoke the same flow with the human decision merged in", not
        handing off to a different orchestrator on resume.
        """
        hil_orchestrator = self._get_hil_orchestrator()

        hil_payload = {
            # BaseHILOrchestrator generates one unless the raiser fixed it (the tool gate does)
            "correlation_id": getattr(exc, "correlation_id", None),
            "source_orchestrator": self.layer,
            "reason": exc.reason,
            "priority": exc.priority,
            "queue": exc.queue,
            "context": exc.context,
            "resume_module": type(self).__module__,
            "resume_class": type(self).__name__,
            "resume_payload": resume_payload_with_state(payload, getattr(exc, "resume_state", None)),
            # 1.30.0: K9X HIL task fields (title, task_type, artifacts, required_role, ...)
            "task": exc.task_fields() if hasattr(exc, "task_fields") else {},
        }
        with trace_scope(trace_id_from(payload)):   # the HIL trace event joins the run's path (1.40.0)
            return hil_orchestrator.execute_flow(hil_payload)

    def resume_tool_call(self, payload: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Resume branch for a tool call the tool gate held for review (1.25.0).

        Returns None when ``payload`` is not a reply to a held tool call; otherwise the
        outcome: the stored call ran once on a valid approval (``executed``), or never
        (``not_executed`` / ``already_decided`` / ``not_found``). Agents are not re-run.
        Put it first in ``execute_flow()``::

            def execute_flow(self, payload):
                resumed = self.resume_tool_call(payload)
                if resumed is not None:
                    return resumed
                ...
        """
        from k9_aif_abb.k9_core.tools.base_tool_dispatcher import BaseToolDispatcher, gate_enabled
        reply = payload.get("hil_decision") if isinstance(payload, dict) else None
        if not isinstance(reply, dict) or not gate_enabled(self.config):
            return None
        dispatcher = getattr(self, "_tool_dispatcher", None)
        if dispatcher is None:
            dispatcher = BaseToolDispatcher.from_config(self.config, governance=self.governance)
            self._tool_dispatcher = dispatcher
        if not dispatcher.is_tool_call(reply.get("correlation_id")):
            return None
        return dispatcher.resume(reply)

    def _get_hil_orchestrator(self):
        """Lazily construct a BaseHILOrchestrator sharing this Orchestrator's
        config/message_bus/monitor. Cached on the instance -- constructing
        one per RequiresHIL would re-bootstrap the state store every time."""
        if getattr(self, "_hil_orchestrator", None) is None:
            from k9_aif_abb.k9_core.orchestration.base_hil_orchestrator import BaseHILOrchestrator
            self._hil_orchestrator = BaseHILOrchestrator(
                config=self.config,
                monitor=self.monitor,
                message_bus=self.message_bus,
                governance=self.governance,
                state_store=self.hil_state_store,
            )
        return self._hil_orchestrator

    # ------------------------------------------------------------------
    def _resolve_identity(self, payload: Dict[str, Any], ctx: Optional[Dict[str, Any]], component_type: str):
        """Caller identity + trust zone, from the configured identity resolver
        (``identity_resolver=`` or ``security.identity.mode``). Built lazily so a
        signed-mode resolver only needs its secret where Zero Trust actually runs."""
        if self.identity_resolver is None:
            self.identity_resolver = build_identity_resolver(self.config)
        return self.identity_resolver.resolve(payload, ctx or {}, self.__class__.__name__, component_type)

    def _zero_trust_context(
        self,
        payload: Dict[str, Any],
        ctx: Optional[Dict[str, Any]] = None,
    ):
        ctx = ctx or {}
        resolved = self._resolve_identity(payload, ctx, "orchestrator")

        return ExecutionContext(
            request_id=payload.get("request_id") or ctx.get("request_id") or "unknown",
            session_id=payload.get("session_id") or ctx.get("session_id"),
            workflow_id=payload.get("workflow_id") or ctx.get("workflow_id"),
            source_type=payload.get("source_type", "orchestrator"),
            action_type=payload.get("action_type", "execute_flow"),
            identity=resolved.identity,
            attributes=AttributeContext(
                data_sensitivity=payload.get("data_sensitivity", "low"),
                environment=payload.get("environment", self.config.get("environment", "dev")),
                trust_zone=resolved.trust_zone,
                labels=payload.get("labels", {}),
            ),
            destination=DestinationContext(
                destination_type=payload.get("destination_type", "internal_component"),
                destination_name=payload.get("destination_name", self.__class__.__name__),
                destination_uri=payload.get("destination_uri"),
                is_external=payload.get("is_external", False),
            ),
            payload=payload,
        )

    # ------------------------------------------------------------------
    @staticmethod
    def _bootstrap_session(config: Dict[str, Any]):
        """Auto-create session manager from config when session.enabled: true. Returns None otherwise.
        Enabled but failing to build raises (1.19.0; before, any error silently meant "no sessions")."""
        from k9_aif_abb.k9_factories.session_factory import SessionFactory
        return SessionFactory.create_manager(config)

    def _governance_context(self) -> Dict[str, Any]:
        return {
            "layer": self.layer,
            "component": self.__class__.__name__,
            "component_type": "orchestrator",
        }

    def _update_session(self, session_id: str, context_delta: Dict[str, Any]) -> None:
        """
        Persist squad result context back to session after execution.

        Call this at the end of the SBB orchestrator's run() method.
        No-op when no session_manager is configured — existing behaviour preserved.
        """
        if self._session_manager is not None and session_id:
            self._session_manager.on_session_update(session_id, context_delta)