# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Ravi Natarajan
# K9-AIF Framework

import functools
import inspect
import logging
import uuid
from abc import ABC, abstractmethod
from typing import Any, Dict, Optional

from k9_aif_abb.k9_core.governance.pipeline import NoopGovernance, is_permissive_env, require_governance
from k9_aif_abb.k9_utils.config_flags import config_flag
from k9_aif_abb.k9_utils.trace_events import trace_id_from, trace_scope, traced

try:
    from k9_aif_abb.k9_security.zero_trust.context import (
        ExecutionContext,
        IdentityContext,
        AttributeContext,
        DestinationContext,
    )
    from k9_aif_abb.k9_security.zero_trust.guards import (
        DefaultZeroTrustGuard,
    )
    from k9_aif_abb.k9_security.zero_trust.enforcers import (
        RuntimePolicyEnforcer,
    )

    from k9_aif_abb.k9_security.zero_trust.identity import (
        CLAIM_FIELDS,
        CREDENTIALS_FIELD,
        SECRET_ENV,
        STAMP_FIELD,
        BaseIdentityResolver,
        build_authenticator,
        build_identity_resolver,
        sign_identity,
    )

    ZERO_TRUST_AVAILABLE = True
    ZERO_TRUST_IMPORT_ERROR = None
except ImportError as _zt_import_error:
    ZERO_TRUST_AVAILABLE = False
    ZERO_TRUST_IMPORT_ERROR = repr(_zt_import_error)

# Written only by the framework when a paused flow resumes; admit() removes them from what a caller sends (1.45.0)
HIL_REPLY_FIELDS = ("hil_decision", "_k9_resume")


def _event_type_of(router, payload=None, *args, **kwargs):
    payload = payload if payload is not None else kwargs.get("payload")
    return {"event_type": payload.get("event_type")} if isinstance(payload, dict) else {}


def _traced_route(fn):
    """Lifecycle trace events (1.40.0) around a Router's route(), under the request's trace id (taken
    from the payload's trace_id, correlation_id or job_id, as the orchestrators do), so the Router's
    events join the rest of the request's path. Lifecycle events are emitted only when a trace sink is
    attached; the trace scope is always opened."""
    if getattr(fn, "_k9_traced", False):
        return fn
    inner = traced("router", lambda r: r.layer, _event_type_of)(fn)
    if inspect.iscoroutinefunction(fn):
        @functools.wraps(fn)
        async def wrapper(self, *args, **kwargs):
            with trace_scope(trace_id_from(args[0] if args else kwargs.get("payload"))):
                return await inner(self, *args, **kwargs)
    else:
        @functools.wraps(fn)
        def wrapper(self, *args, **kwargs):
            with trace_scope(trace_id_from(args[0] if args else kwargs.get("payload"))):
                return inner(self, *args, **kwargs)
    wrapper._k9_traced = True
    return wrapper


class BaseRouter(ABC):
    """
    BaseRouter
    ==========
    Abstract foundation for routing logic in the K9-AIF framework.

    Supports:
    - intent-based routing
    - governance pre/post hooks
    - optional Zero Trust execution enforcement
    - optional session management (K9SessionManager)

    Every subclass's ``route()`` emits Lifecycle trace events (1.40.0) when a trace sink is attached.
    """

    layer: str = "Router Base"

    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)
        fn = cls.__dict__.get("route")
        if fn is not None and not getattr(fn, "__isabstractmethod__", False):
            cls.route = _traced_route(fn)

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
        authenticator=None,
        session_manager=None,
        object_store=None,
    ):
        self.config = config or {}
        self.monitor = monitor
        self.message_bus = message_bus
        self.governance = require_governance(governance, self.config.get("k9_env"))
        self.registry: Dict[str, Any] = {}
        self._session_manager = session_manager or self._bootstrap_session(self.config)
        self.object_store = object_store or self._bootstrap_object_store(self.config)

        # K9X Signals (1.40.0, opt-in): signals.enabled attaches the process's trace sink.
        from k9_aif_abb.k9_factories.signal_sink_factory import SignalSinkFactory
        SignalSinkFactory.configure(self.config)

        # Where Zero Trust gets caller identity from (None -> security.identity.mode,
        # default 'payload' in 1.x). See k9_security/zero_trust/identity.py.
        self.identity_resolver = identity_resolver
        # Verifies credentials in admit(); None -> security.auth.api_keys (if configured).
        self.authenticator = authenticator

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

    def admit(
        self,
        payload: Dict[str, Any],
        credentials: Optional[Dict[str, Any]] = None,
        trust_zone: str = "internal",
        ttl_seconds: int = 3600,
    ) -> Dict[str, Any]:
        """The trusted edge: authenticate the caller and stamp a signed identity.

        Call this where a request enters the system (an API handler, a
        consumer of an external topic) before route(). It

        1. authenticates ``credentials`` (or ``payload["_k9_credentials"]``)
           with the configured BaseAuthenticator;
        2. removes everything a caller could use to self-declare identity or
           trust (principal_id, principal_type, roles, tenant_id, trust_zone,
           any inbound stamp, the credentials themselves), and a person's decision
           (hil_decision, _k9_resume: only the framework's resume writes them, 1.45.0);
        3. adds an HMAC-signed identity stamp (``$K9_IDENTITY_SECRET``) that
           SignedIdentityResolver verifies in every Router/Orchestrator
           downstream, in this process or another.

        Failed or missing authentication returns the cleaned payload with no
        stamp: downstream it resolves as anonymous (high Zero Trust risk).
        """
        import os

        creds = credentials if credentials is not None else payload.get(CREDENTIALS_FIELD) or {}
        cleaned = {k: v for k, v in payload.items()
                   if k not in CLAIM_FIELDS and k not in (STAMP_FIELD, CREDENTIALS_FIELD, *HIL_REPLY_FIELDS)}
        if self.authenticator is None:
            self.authenticator = build_authenticator(self.config)
        identity = self.authenticator.authenticate(creds) if (self.authenticator and creds) else None
        if identity is None:
            self.logger.warning("[%s] admit: caller not authenticated; continuing as anonymous", self.layer)
            return cleaned
        secret = os.environ.get(SECRET_ENV, "")
        if not secret:
            raise ValueError(f"BaseRouter.admit() needs ${SECRET_ENV} to sign the identity")
        cleaned[STAMP_FIELD] = sign_identity(identity, secret, trust_zone=trust_zone, ttl_seconds=ttl_seconds,
                                             token_ref=self._keep_subject_token(creds, ttl_seconds))
        self.logger.info("[%s] admit: %s (%s) roles=%s", self.layer, identity.principal_id,
                         identity.principal_type, identity.roles)
        return cleaned

    def _keep_subject_token(self, creds: Dict[str, Any], ttl_seconds: int) -> Optional[str]:
        """on_behalf_of (1.36.0): keep the caller's bearer token server side and return
        the reference the stamp carries. None when on_behalf_of is off or the caller
        presented no bearer token (an API key cannot be exchanged)."""
        from k9_aif_abb.k9_factories.credential_broker_factory import CredentialBrokerFactory
        if not CredentialBrokerFactory.configure(self.config):
            return None
        from k9_aif_abb.k9_security.zero_trust.oidc_authenticator import _bearer
        token = _bearer(creds)
        if not token:
            return None
        return CredentialBrokerFactory.token_store().put(token, ttl_seconds)

    def register_orchestrator(self, intent: str, orchestrator: Any):
        self.registry[intent] = orchestrator
        self.logger.info(f"[{self.layer}] Registered orchestrator for intent: {intent}")

    # ------------------------------------------------------------------
    # 1.38.0: messaging on/off, routes from YAML
    #
    # Why: an application whose Router, Orchestrators, Squads and Agents all run in one process has
    # no reason to put Kafka between the Router and its Orchestrators. With ``router.messaging: off``
    # the Router calls the Orchestrator the route names, in the same process, and returns its result:
    # the workflow is driven by YAML (event_type -> orchestrator), and no broker is needed. With
    # ``messaging: on`` (the default, unchanged behaviour) events travel over the message bus, for
    # Routers and Orchestrators running in separate processes. Same code either way; only config changes.
    #
    # ``messaging`` covers only the Router -> Orchestrator hop. Human review is separate: an orchestrator
    # that raises for HIL still publishes its request to the app's HIL topic (hil.requests.<queue>, K9X HIL's
    # k9x.hil.task/v1) over its own message bus, and the reply comes back on hil.replies.*. check_routes()
    # refuses to start a HIL orchestrator without a message bus, so a review is never silently lost.
    #
    #   router:
    #     messaging: off               # off: direct call in this process | on (default): message bus
    #     routes:                      # event_type -> orchestrator (registered with register_orchestrator)
    #       docs.intake:  IntakeOrchestrator
    #       docs.search:  {orchestrator: SearchOrchestrator, topic: docs.search.in}
    #     default: IntakeOrchestrator  # optional: any event_type not listed
    #     file: router.yaml            # optional: read the block above from its own file
    #
    # 1.39.0, messaging on: a route's topic is its ``topic:`` here, else ``routing.table[event_type]``
    # (config.yaml), else ``router.default``'s ``topic`` (topic_for). check_messaging() refuses to start
    # when a declared route has none, or when the Router has no message bus.
    # ------------------------------------------------------------------

    def router_settings(self) -> Dict[str, Any]:
        """The ``router:`` block, merged with ``router.file`` when given (the file's keys win).
        Read once; raises when the file is named but missing (no silent default)."""
        if getattr(self, "_router_settings_cache", None) is not None:
            return self._router_settings_cache
        block = dict((self.config or {}).get("router") or {})
        path = block.get("file")
        if path:
            import os
            import yaml
            if not os.path.isfile(path):
                raise FileNotFoundError(f"[{self.layer}] router.file {path!r} not found")
            with open(path, "r", encoding="utf-8") as f:
                data = yaml.safe_load(f) or {}
            block.update(data.get("router", data))
        self._router_settings_cache = block
        return block

    def messaging_enabled(self) -> bool:
        """``router.messaging`` (YAML ``off`` reads as False). Default True: unchanged behaviour."""
        value = self.router_settings().get("messaging", True)
        if isinstance(value, str):
            return value.strip().lower() not in ("off", "false", "no", "0", "direct")
        return bool(value)

    def resolve_route(self, event_type: str) -> Dict[str, Any]:
        """The route for ``event_type``: ``{"orchestrator": name, "topic": ...}``. Falls back to
        ``router.default``; raises ``LookupError`` when neither matches (an event is never dropped)."""
        settings = self.router_settings()
        routes = settings.get("routes") or {}
        entry = routes.get(event_type, settings.get("default"))
        if entry is None:
            raise LookupError(f"[{self.layer}] no route for event_type={event_type!r} and no router.default")
        return dict(entry) if isinstance(entry, dict) else {"orchestrator": entry}

    def topic_for(self, event_type: str) -> Optional[str]:
        """1.39.0: the topic an event is published to when ``router.messaging`` is on, in this order:
        the route's ``topic`` in the ``router:`` block (router.yaml), then ``routing.table[event_type]``
        (config.yaml, the pre-1.38 table), then ``router.default``'s ``topic``. None when none names one
        (K9EventRouter then sends the event to ``routing.intent_topic``)."""
        settings = self.router_settings()
        entry = (settings.get("routes") or {}).get(event_type)
        if isinstance(entry, dict) and entry.get("topic"):
            return entry["topic"]
        table = ((self.config or {}).get("routing") or {}).get("table") or {}
        if table.get(event_type):
            return table[event_type]
        default = settings.get("default")
        if isinstance(default, dict) and default.get("topic"):
            return default["topic"]
        return None

    def check_messaging(self) -> None:
        """1.39.0 start-up check for ``router.messaging: on`` (K9EventRouter runs it when it is built):
        every route declared in the ``router:`` block (and ``router.default``) must resolve to a topic
        (``topic_for``), and a Router with declared routes must have a ``message_bus``. Raises instead of
        failing on the first event. Nothing declared (only ``routing.table``, the pre-1.38 form): nothing to
        check here; a missing bus still raises on the first publish, as before."""
        if not self.messaging_enabled():
            return
        settings = self.router_settings()
        routes = settings.get("routes") or {}
        missing = [et for et in routes if not self.topic_for(et)]
        default = settings.get("default")
        if default is not None and not (isinstance(default, dict) and default.get("topic")):
            missing.append("router.default")
        if missing:
            raise LookupError(
                f"[{self.layer}] router.messaging is on but these routes name no topic: {', '.join(missing)}. "
                "Give each a topic in the router: block (docs.search: {orchestrator: Search, topic: docs.search.in}) "
                "or in routing.table, or set router.messaging: off to call the orchestrators in this process.")
        if (routes or default is not None) and not self.message_bus:
            raise RuntimeError(f"[{self.layer}] router.messaging is on but no message_bus was given: the routes "
                               "publish to topics. Pass message_bus= (K9EventBus or MessageFactory.create(config)), "
                               "or set router.messaging: off.")

    def check_routes(self) -> None:
        """Start-up check (call it once the orchestrators are registered): with messaging off, every
        route's orchestrator must be registered, and none may need the message bus (a HIL orchestrator
        publishes review requests over it). With messaging on, runs ``check_messaging()`` (every route has a
        topic, a bus is given). Raises instead of failing on the first event. 1.39.0: K9EventRouter also runs
        it once, on its first ``route()``, for an application that does not call it."""
        self._routes_checked = True
        if self.messaging_enabled():
            self.check_messaging()
            return
        from k9_aif_abb.k9_core.orchestration.base_hil_orchestrator import BaseHILOrchestrator
        settings = self.router_settings()
        targets = [e.get("orchestrator") if isinstance(e, dict) else e
                   for e in list((settings.get("routes") or {}).values()) + [settings.get("default")] if e]
        for name in targets:
            orch = self.registry.get(name)
            if orch is None:
                raise LookupError(f"[{self.layer}] router.messaging is off but orchestrator {name!r} "
                                  "is not registered (register_orchestrator)")
            if isinstance(orch, BaseHILOrchestrator) and not getattr(orch, "message_bus", None):
                raise RuntimeError(f"[{self.layer}] {name} is a HIL orchestrator: it publishes review requests "
                                   "over the message bus. Give it a message_bus, or set router.messaging: on.")

    def deliver(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """Deliver an event by its route. Messaging off: call the route's orchestrator here
        (``execute_flow``) and return its result. Messaging on: publish to the route's ``topic``
        and return an acknowledgement; the orchestrator consumes it in its own process."""
        event_type = payload.get("event_type", "")
        route = self.resolve_route(event_type)
        if self.messaging_enabled():
            topic = self.topic_for(event_type)        # 1.39.0: router.yaml, then routing.table, then default
            if not topic:
                raise LookupError(f"[{self.layer}] router.messaging is on but the route for "
                                  f"{event_type!r} names no topic (router: block or routing.table)")
            if not self.message_bus:
                raise RuntimeError(f"[{self.layer}] router.messaging is on but no message_bus was given")
            if hasattr(self.message_bus, "publish_to"):
                self.message_bus.publish_to(topic, payload)
            else:
                self.message_bus.publish(payload)
            return {"routed": True, "topic": topic, "event_type": event_type, "strategy": "messaging"}
        name = route["orchestrator"]
        orch = self.registry.get(name)
        if orch is None:
            raise LookupError(f"[{self.layer}] orchestrator {name!r} for event_type={event_type!r} "
                              "is not registered (register_orchestrator)")
        self.logger.info("[%s] direct: event_type=%r -> %s (messaging off)", self.layer, event_type, name)
        result = orch.execute_flow(payload)
        if inspect.isawaitable(result):
            from k9_aif_abb.k9_utils.async_bridge import run_sync
            result = run_sync(result)
        return result

    @abstractmethod
    def route(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        raise NotImplementedError("Subclasses must implement route()")

    @staticmethod
    def _bootstrap_session(config: Dict[str, Any]):
        """Auto-create session manager from config when session.enabled: true. Returns None otherwise.
        Enabled but failing to build raises (1.19.0; before, any error silently meant "no sessions")."""
        from k9_aif_abb.k9_factories.session_factory import SessionFactory
        return SessionFactory.create_manager(config)

    @staticmethod
    def _bootstrap_object_store(config: Dict[str, Any]):
        """Auto-create object store from config.  Returns None when object_storage block is absent."""
        if not config.get("object_storage"):
            return None
        # Configured but failing to build raises (1.19.0): before, it became None and the first store_document()
        # said "No object_store configured", pointing at the wrong cause.
        from k9_aif_abb.k9_factories.object_storage_factory import ObjectStorageFactory
        return ObjectStorageFactory.create(config)

    def store_document(
        self,
        bucket: str,
        key: str,
        data: bytes,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> str:
        """
        Store a document in the object store and return its URI.

        Raises RuntimeError if no object_store is configured.
        """
        if self.object_store is None:
            raise RuntimeError(
                "No object_store configured — add an object_storage block to config.yaml"
            )
        return self.object_store.upload(bucket, key, data, metadata)

    def normalize(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        return self._enrich_with_session(payload)

    def _enrich_with_session(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """
        Attach session context to inbound payload.

        No-op when no session_manager is configured — existing behaviour preserved.
        Called automatically from normalize(). Subclasses that override normalize()
        without calling super() can call this explicitly.
        """
        if self._session_manager is None:
            return payload
        session_id = self._session_manager.extract_session_id(payload)
        if session_id:
            session = self._session_manager.on_session_get(session_id)
        else:
            user_id = payload.get("user_id", "anonymous")
            session = self._session_manager.on_session_start(user_id)
        return self._session_manager.enrich_payload(session, payload)

    def _update_session(self, session_id: str, context_delta: Dict[str, Any]) -> None:
        """Persist result context back to session. No-op when no session_manager."""
        if self._session_manager is not None and session_id:
            self._session_manager.on_session_update(session_id, context_delta)

    def apply_zero_trust(
        self,
        payload: Dict[str, Any],
        ctx: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """
        Applies the K9 Zero Trust Execution Layer before routing.
        """

        if not self.enable_zero_trust:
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
            "[ZeroTrust][Router] decision=%s allowed=%s risk=%s reason=%s",
            decision.decision.value,
            decision.allowed,
            decision.risk_score,
            decision.reason,
        )

        return {
            "allowed": decision.allowed,
            "decision": decision.decision.value,
            "reason": decision.reason,
            "risk_score": decision.risk_score,
            "obligations": decision.obligations,
            "payload": execution_context.payload,
        }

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
        resolved = self._resolve_identity(payload, ctx, "router")

        return ExecutionContext(
            request_id=payload.get("request_id")
            or ctx.get("request_id")
            or str(uuid.uuid4()),
            session_id=payload.get("session_id") or ctx.get("session_id"),
            workflow_id=payload.get("workflow_id") or ctx.get("workflow_id"),
            source_type=payload.get("source_type", "router"),
            action_type=payload.get("action_type", "route"),
            identity=resolved.identity,
            attributes=AttributeContext(
                data_sensitivity=payload.get("data_sensitivity", "low"),
                environment=payload.get(
                    "environment",
                    self.config.get("environment", "dev"),
                ),
                trust_zone=resolved.trust_zone,
                labels=payload.get("labels", {}),
            ),
            destination=DestinationContext(
                destination_type=payload.get("destination_type", "orchestrator"),
                destination_name=payload.get("destination_name", "routing_registry"),
                destination_uri=payload.get("destination_uri"),
                is_external=payload.get("is_external", False),
            ),
            payload=payload,
        )

    async def apply_pre_governance(
        self,
        payload: Dict[str, Any],
        ctx: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        result = self.governance.pre_process(payload, ctx or self._governance_context())
        if inspect.isawaitable(result):
            result = await result
        return result

    async def apply_post_governance(
        self,
        payload: Dict[str, Any],
        ctx: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        result = self.governance.post_process(payload, ctx or self._governance_context())
        if inspect.isawaitable(result):
            result = await result
        return result

    def _governance_context(self) -> Dict[str, Any]:
        return {
            "layer": self.layer,
            "component": self.__class__.__name__,
            "component_type": "router",
        }