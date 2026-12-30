# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Ravi Natarajan
# K9-AIF Framework

"""
BaseExternalModelRouter: a routing service outside the process picks the model; K9 keeps control (1.53.0).

The order never changes:

1. K9's rules decide which catalog models the request may use (sensitivity, required capabilities).
2. The service is asked to pick among those, and only those (``select()``, the one method a subclass writes).
3. K9 checks the answer is one of them, then makes the model call itself, as K9ModelRouter does.

The service never decides eligibility, never calls a model, and can never stop the application: when it is
down, slow or answers with a model that was not offered, K9's own rules and evidence decide. A confidential
request is not sent to it unless ``send_confidential: true``.

Config (``inference.router.service``)::

    router:
      type: my_service
      class: ServiceModelRouter
      module: my_app.routers.service_router
      service:
        url: http://localhost:9000
        timeout_seconds: 2          # one answer; then K9's rules decide
        cooldown_seconds: 30        # after a failure, don't ask again for this long
        send_confidential: false
        api_key: ${ROUTER_API_KEY}  # optional
        router: <id>                # optional: a router taught with your own graded prompts
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
import weakref
from abc import abstractmethod
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from ..models.inference_request import InferenceRequest
from ..models.route_decision import RouteDecision
from .k9_model_router import K9ModelRouter, _truthy

log = logging.getLogger("ExternalModelRouter")


class ExternalRouterRefusal(RuntimeError):
    """The service is up and refused this one request (HTTP 4xx): K9's rules decide it, with no cooldown."""


@dataclass
class ExternalPick:
    """A routing service's answer. ``reason`` reaches logs and trace events: labels and numbers, never prompt text."""
    model: str
    reason: Optional[str] = None
    score: Optional[float] = None
    scores: Optional[Dict[str, float]] = None
    session_id: Optional[str] = None


@dataclass
class _Remembered:
    ref: Any
    key: tuple
    decision: Optional[RouteDecision] = None
    failed: set = field(default_factory=set)


class BaseExternalModelRouter(K9ModelRouter):
    """ABB for a model router that asks a service. A subclass implements ``select()``."""

    #: named in rationales and logs
    service_name = "external router"

    def __init__(self, catalog, config=None, monitor=None, state_store=None):
        super().__init__(catalog=catalog, config=config, monitor=monitor, state_store=state_store)
        router_cfg = ((self.config.get("inference") or {}).get("router") or self.config.get("router") or {})
        self.service: Dict[str, Any] = dict(router_cfg.get("service") or {})
        self.timeout_seconds = float(self.service.get("timeout_seconds", 2.0))
        self.cooldown_seconds = float(self.service.get("cooldown_seconds", 30.0))
        self.send_confidential = _truthy(self.service.get("send_confidential", False))
        self._down_until = 0.0
        self._memory: Dict[int, _Remembered] = {}
        self._memory_lock = threading.Lock()

    @abstractmethod
    def select(self, request: InferenceRequest, candidates: List[str]) -> ExternalPick:
        """Ask the service which of ``candidates`` (catalog aliases, already eligible) suits the request.
        Raise ExternalRouterRefusal when it refuses this request, anything else when it is unreachable or its
        answer can't be read; K9's rules then decide. Runs in a worker thread for async calls."""

    # ------------------------------------------------------------------
    # Routing
    # ------------------------------------------------------------------
    def route(self, request: InferenceRequest) -> RouteDecision:
        done, local, candidates = self._prepare(request)
        if done is not None:
            return done
        return self._finish(request, local, candidates, *self._ask(request, candidates))

    async def _aroute(self, request: InferenceRequest) -> RouteDecision:
        """As ``route()``; only the service call leaves the event loop, the router's store stays on it."""
        done, local, candidates = self._prepare(request)
        if done is not None:
            return done
        return self._finish(request, local, candidates, *await asyncio.to_thread(self._ask, request, candidates))

    def _prepare(self, request: InferenceRequest):
        """(finished decision, K9's own decision, candidates). A retry of the same request keeps its decision."""
        memory = self._remember(request)
        if memory.decision is not None:
            return memory.decision, None, None
        local = super().route(request)                    # raises NoEligibleModelError: nothing is asked
        eligible = list(local.eligible or [])
        tripped = self._tripped() if self.learning_enabled else set()
        candidates = [a for a in eligible if a not in tripped and a not in memory.failed] or eligible
        if len(candidates) == 1:
            if candidates[0] != local.model_alias:
                local = self._with(local, candidates[0], "rules", "the only model left to try")
            return self._keep(request, local), None, None
        if getattr(request, "sensitivity", None) == "confidential" and not self.send_confidential:
            return self._keep(request, self._noted(local, f"confidential: not sent to {self.service_name}")), None, None
        return None, local, candidates

    def _ask(self, request: InferenceRequest, candidates: List[str]):
        """(pick, why not). Never raises, and never touches the router's store (it may run in a worker thread)."""
        if time.monotonic() < self._down_until:
            return None, f"{self.service_name} not asked (failed less than {self.cooldown_seconds:g} s ago)"
        try:
            pick = self.select(request, list(candidates))
        except ExternalRouterRefusal as exc:
            log.warning("%s refused a request (%s); K9's rules decide", self.service_name, exc)
            return None, f"{self.service_name} refused the request ({exc})"
        except Exception as exc:
            self._down_until = time.monotonic() + self.cooldown_seconds
            log.warning("%s gave no answer (%s); K9's rules decide", self.service_name, type(exc).__name__)
            return None, f"{self.service_name} gave no answer ({type(exc).__name__})"
        if pick.model not in candidates:
            log.warning("%s picked a model that was not offered; K9's rules decide", self.service_name)
            return None, f"{self.service_name} picked a model that was not offered"
        return pick, None

    def _finish(self, request, local: RouteDecision, candidates, pick: Optional[ExternalPick], why_not) -> RouteDecision:
        if pick is None:
            if local.model_alias not in candidates:       # K9's pick just failed: take the best-scored of the rest
                scores = local.rule_scores or {}
                local = self._with(local, max(candidates, key=lambda a: scores.get(a, 0.0)), "rules", "")
            return self._keep(request, self._noted(local, why_not))
        decision = self._with(local, pick.model, "external",
                              f"{self.service_name}: {str(pick.reason or 'no reason given')[:200]}")
        decision.score = pick.score
        decision.predictions = pick.scores
        decision.router_session_id = pick.session_id
        return self._keep(request, decision)

    def _with(self, local: RouteDecision, alias: str, strategy: str, reason: str) -> RouteDecision:
        return RouteDecision(model_alias=alias, provider=self.catalog.get_model(alias).get("provider"),
                             rationale=reason or "K9 weighted-score routing", strategy=strategy,
                             score=(local.rule_scores or {}).get(alias) or None,
                             required_capabilities=local.required_capabilities, eligible=local.eligible,
                             rule_scores=local.rule_scores)

    @staticmethod
    def _noted(decision: RouteDecision, note: str) -> RouteDecision:
        return decision.model_copy(update={"rationale": f"{decision.rationale}; {note}"})

    # ------------------------------------------------------------------
    # One request, one question: llm_invoke() calls the router again on each attempt
    # ------------------------------------------------------------------
    @staticmethod
    def _key(request: InferenceRequest) -> tuple:
        return (request.prompt, request.task_type, request.sensitivity, request.latency_budget, request.cost_profile,
                tuple(request.required_capabilities or ()), len(request.images or ()))

    def _remember(self, request: InferenceRequest) -> _Remembered:
        ident, key = id(request), self._key(request)
        with self._memory_lock:
            found = self._memory.get(ident)
            if found is not None and found.ref() is request and found.key == key:
                return found

            def forget(ref, ident=ident):                 # the request is gone: so is what we knew about it
                current = self._memory.get(ident)
                if current is not None and current.ref is ref:
                    self._memory.pop(ident, None)

            found = self._memory[ident] = _Remembered(ref=weakref.ref(request, forget), key=key)
            return found

    def _keep(self, request: InferenceRequest, decision: RouteDecision) -> RouteDecision:
        self._remember(request).decision = decision
        return decision

    def _record_runtime(self, session_id, request, alias, ok, started) -> int:
        if not ok:                                        # the chosen model failed: the next attempt chooses again
            memory = self._remember(request)
            memory.failed.add(alias)
            memory.decision = None
        return super()._record_runtime(session_id, request, alias, ok, started)
