# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Ravi Natarajan
# K9-AIF Framework
# k9_utils/llm_invoke.py
#
# Framework-level LLM invocation utility.
#
# Thin wrapper around ModelRouterFactory.get_router().invoke() that:
#   1. Raises RuntimeError if the LLM backend is unreachable ([WARN] response).
#   2. Publishes an LLMCall trace event via an optional registered callback
#      (e.g. SSE push, metrics sink — wired in by the application at startup).
#
# Usage in agents:
#   from k9_aif_abb.k9_utils.llm_invoke import llm_invoke
#   resp = llm_invoke(self.config, req)
#
# Optional callback registration (call once at app startup):
#   from k9_aif_abb.k9_utils.llm_invoke import register_trace_callback
#   register_trace_callback(my_push_fn)

from __future__ import annotations

import logging
import time
from typing import Any, Dict, Optional

from k9_aif_abb.k9_factories.model_router_factory import ModelRouterFactory
from k9_aif_abb.k9_inference.models.inference_request import InferenceRequest
from k9_aif_abb.k9_inference.models.inference_response import InferenceResponse
from k9_aif_abb.k9_utils.trace_events import register_trace_callback, emit_trace_event
from k9_aif_abb.k9_core.governance.agent_run import governance_decides
from k9_aif_abb.k9_core.governance.call_context import inside_governed_call
from k9_aif_abb.k9_core.governance.pipeline import (NoopGovernance, assert_governed, governance_from_config,
                                                      governance_scope)


from k9_aif_abb.k9_utils.async_bridge import resolve as _resolve_sync  # noqa: E402  (one bridge, 1.31.0)

log = logging.getLogger(__name__)

# register_trace_callback/emit_trace_event now live in trace_events.py (a
# shared bus also used by ShieldGovernance/GuardianGovernance/apply_zero_trust)
# — re-exported here for backward compatibility with existing callers doing
# `from k9_aif_abb.k9_utils.llm_invoke import register_trace_callback`.
__all__ = ["register_trace_callback", "emit_trace_event", "llm_invoke", "llm_invoke_stream"]


def _agent_of(request: InferenceRequest, default: str = "unknown") -> str:
    """The agent making the call: inside a governed agent the framework's own record of it (the name its Lifecycle
    events carry), else what the caller wrote in ``metadata["agent"]``. 1.51.0: before, only the
    caller's word, so one agent could show under two names in the record (its class and its layer label)."""
    from k9_aif_abb.k9_core.identity.caller_context import current_agent
    return current_agent() or (request.metadata or {}).get("agent") or default


def _call_governance(config: Dict[str, Any], request: InferenceRequest):
    """Governance for a model call made outside a governed entry point (an
    agent's execute()/execute_stream() or an adapter's execute_flow()), or
    None when the caller already governs it. Built from the same
    ``security.shield`` config the agents use; refused in production when
    none is configured. With ``governance.scope: per_call`` a call inside a
    governed entry point is checked too (1.21)."""
    if _vision_reading() or (inside_governed_call() and governance_scope(config) != "per_call"):
        return None
    governance = governance_from_config(config)
    agent = _agent_of(request, "?")
    assert_governed(governance or NoopGovernance(), f"llm_invoke(agent={agent})", log)
    return governance


def _gov_ctx(request: InferenceRequest) -> Dict[str, Any]:
    return {"layer": "llm_invoke", "component": _agent_of(request, "?"),
            "component_type": "model_call"}


def _vision_reading() -> bool:
    """Is this the model call that reads a picture for VisionGovernance (1.46.0)? Its prompt is the framework's own
    and its answer goes to the checks, which would otherwise screen it as an agent's output first."""
    import sys
    module = sys.modules.get("k9_aif_abb.k9_governance.vision_governance")
    return bool(module and module.reading())


def _check_request(governance, request: InferenceRequest) -> InferenceRequest:
    payload = {"prompt": request.prompt, "system_prompt": request.system_prompt}
    with governance_decides():       # inside an agent: its code cannot drop a block or a hold (1.53.0)
        checked = _resolve_sync(governance.pre_process(payload, _gov_ctx(request)))
    if isinstance(checked, dict) and checked.get("prompt") is not None and checked["prompt"] != request.prompt:
        request = request.model_copy(update={"prompt": checked["prompt"]}) if hasattr(request, "model_copy") else request
    return request


def _check_output(governance, request: InferenceRequest, output: str) -> str:
    with governance_decides():
        checked = _resolve_sync(governance.post_process(output, _gov_ctx(request)))
    return checked if isinstance(checked, str) else output


# Signs that the model server can't be reached at all (as opposed to an empty or slow reply). OllamaLLM reports
# these inside the output ("[WARN] connection refused"), other providers raise.
_UNREACHABLE = ("connection refused", "failed to establish", "name or service not known", "nodename nor servname",
                "connecterror", "connection error", "no route to host", "unreachable")


def _unreachable(error: Optional[Exception], resp: Any) -> bool:
    if error is not None:
        if isinstance(error, ConnectionError):
            return True
        text = f"{type(error).__name__} {error}".lower()
    else:
        text = (getattr(resp, "output", "") or "").lower()
    return any(k in text for k in _UNREACHABLE)


def _retry_settings(config: Dict[str, Any], max_retries, retry_delay_s, unreachable_delay_s):
    """Explicit arguments win, then inference.retry in config, then the defaults (3 attempts, 60 s, 5 s)."""
    rc = ((config or {}).get("inference") or {}).get("retry") or {}
    return (int(max_retries if max_retries is not None else rc.get("attempts", 3)),
            float(retry_delay_s if retry_delay_s is not None else rc.get("delay_seconds", 60.0)),
            float(unreachable_delay_s if unreachable_delay_s is not None else rc.get("unreachable_delay_seconds", 5.0)))


def llm_invoke(
    config: Dict[str, Any],
    request: InferenceRequest,
    max_retries: Optional[int] = None,
    retry_delay_s: Optional[float] = None,
    unreachable_delay_s: Optional[float] = None,
) -> InferenceResponse:
    """
    Invoke the LLM router and return the response.

    Retries up to ``max_retries`` times (default 3, ``retry_delay_s`` seconds
    apart, default 60s) on a failed/empty response before raising. A failed
    call here is often just an unlucky sample -- e.g. a hybrid-reasoning
    model spending its whole token budget on invisible "thinking" and
    returning zero real output on one attempt -- so retrying the identical
    request can succeed outright with no other change. Caught live in DAS
    production: OllamaLLM logged "Ollama responded (0 chars)" after 19s of
    genuine GPU work, which this function turned into a hard failure that
    took down the whole job with no retry at all.

    Args:
        config:  Application config dict (must contain ``inference`` section).
        request: :class:`InferenceRequest` describing the prompt and task type.
        max_retries: total attempts before giving up (1 = no retry). Default: ``inference.retry.attempts``, else 3.
        retry_delay_s: seconds to wait after an empty or failed reply. Default: ``inference.retry.delay_seconds``,
            else 60 (a model that returned nothing often answers on the next try).
        unreachable_delay_s: seconds to wait when the model server can't be reached at all. Default:
            ``inference.retry.unreachable_delay_seconds``, else 5 (1.19.0: before, an outage waited 60 s per
            attempt, about two minutes per call, before failing).

    Returns:
        :class:`InferenceResponse` with model output and metadata.

    Raises:
        RuntimeError: if every attempt is unreachable or returns an empty
            response (OllamaLLM signals this with a ``[WARN]`` prefix).
    """
    # Governance for every inference call: inside an agent or adapter flow its
    # own input/output checks cover this call (governance.scope: boundary, the
    # default) unless governance.scope is per_call; anywhere else they run here.
    governance = _call_governance(config, request)
    if governance is not None:
        request = _check_request(governance, request)
    if request.images:      # inside an agent too: its input was checked before it attached a picture (1.46.0)
        from k9_aif_abb.k9_governance.vision_governance import check_images
        with governance_decides():
            check_images(config, request.images, _gov_ctx(request))

    router = ModelRouterFactory.get_router(config)
    agent = _agent_of(request, "?")
    max_retries, retry_delay_s, unreachable_delay_s = _retry_settings(config, max_retries, retry_delay_s,
                                                                      unreachable_delay_s)

    resp = None
    last_error: Optional[Exception] = None
    attempts = 0
    t0 = time.monotonic()
    for attempt in range(1, max(1, max_retries) + 1):
        attempts = attempt
        last_error = None
        try:
            resp = router.invoke(request)
        except PermissionError:
            raise           # a refusal (e.g. ModelIntegrityError) is a decision, not an outage: never retried
        except Exception as exc:
            last_error = exc
            resp = None

        if resp is not None and resp.output and not resp.output.startswith("[WARN]"):
            break

        if attempt < max_retries:
            delay = unreachable_delay_s if _unreachable(last_error, resp) else retry_delay_s
            log.warning(
                "[llm_invoke] attempt %d/%d failed (agent=%s): %s -- retrying in %.0fs",
                attempt, max_retries, agent,
                last_error if last_error else getattr(resp, "output", "empty response"),
                delay,
            )
            time.sleep(delay)

    elapsed_ms = int((time.monotonic() - t0) * 1000)

    if last_error is not None:
        raise RuntimeError(
            f"LLM backend unavailable (agent={agent}) after {max_retries} attempt(s): {last_error}"
        )
    # OllamaLLM signals a failure by returning a "[WARN]..." string rather
    # than raising -- fail hard once retries are exhausted.
    if not resp.output or resp.output.startswith("[WARN]"):
        raise RuntimeError(
            f"LLM backend unavailable "
            f"(agent={agent} "
            f"model={resp.model_alias}) after {max_retries} attempt(s): {resp.output}"
        )

    tokens = (resp.token_usage or {}) if resp.token_usage else {}
    # resp.model_alias is the router's catalog key (e.g. "reasoning"), not the
    # literal model name — resolve the real model string from config so the
    # trace event says "granite3-dense:8b", not just "reasoning".
    # The catalog key can differ from the llm_factory alias it serves (llm_ref): resolve through it (1.19.0).
    inference_cfg = config.get("inference", {}) or {}
    entry = ((inference_cfg.get("model_catalog") or {}).get("models") or {}).get(resp.model_alias)
    llm_ref = entry.get("llm_ref", resp.model_alias) if isinstance(entry, dict) else resp.model_alias
    model_catalog = (inference_cfg.get("llm_factory") or {}).get("models", {}) or {}
    catalog_entry = model_catalog.get(llm_ref) if llm_ref else None
    if isinstance(catalog_entry, dict):
        real_model = catalog_entry.get("model")
    elif isinstance(catalog_entry, str):
        real_model = catalog_entry
    else:
        real_model = None
    tokens_in = tokens.get("prompt", tokens.get("input"))
    tokens_out = tokens.get("completion", tokens.get("output"))
    event: Dict[str, Any] = {
        "type":       "LLMCall",
        "agent":      _agent_of(request),
        "task_type":  request.task_type or "general",
        "model":      real_model or resp.model_alias or "?",
        "model_alias": resp.model_alias,
        "provider":   resp.provider or "unknown",
        "latency_ms": resp.latency_ms or elapsed_ms,
        "tokens_in":  tokens_in,
        "tokens_out": tokens_out,
        # 1.41.0: the rest of what is known about the call, never its content
        "attempts":   attempts,
        "total_ms":   elapsed_ms,
    }
    # a solution's own router may return a response without these (1.41.0 fields): optional
    finish_reason = getattr(resp, "finish_reason", None)
    if isinstance(finish_reason, str) and finish_reason:
        event["finish_reason"] = finish_reason
    if request.sensitivity:
        event["sensitivity"] = request.sensitivity
    if request.images:
        event["images"] = len(request.images)
    route = getattr(resp, "route", None)
    for key, value in (route if isinstance(route, dict) else {}).items():
        event["router" if key == "router" else f"route_{key}"] = value
    event.update(call_cost(entry, tokens_in, tokens_out))
    emit_trace_event(event)

    log.info(
        "[llm_invoke] agent=%s task=%s model=%s latency_ms=%d",
        _agent_of(request, "?"),
        request.task_type,
        resp.model_alias,
        elapsed_ms,
    )
    if governance is not None:
        resp.output = _check_output(governance, request, resp.output)
    return resp


def call_cost(catalog_entry: Any, tokens_in: Optional[int], tokens_out: Optional[int]) -> Dict[str, Any]:
    """``{"cost", "currency"}`` for one call from the catalog entry's ``pricing`` (1.41.0), else {}.

    ``inference.model_catalog.models.<alias>.pricing: {input_per_million, output_per_million, currency}``
    (currency defaults to USD). A price is the solution's to state: a local model has none, and the event
    then has no cost rather than a made-up one. Cost needs every count the price uses; a count the server
    did not report leaves the cost out. A pricing block that is not numbers raises ``ValueError``."""
    pricing = catalog_entry.get("pricing") if isinstance(catalog_entry, dict) else None
    if not pricing:
        return {}
    if not isinstance(pricing, dict):
        raise ValueError(f"inference.model_catalog pricing must be a mapping, got {pricing!r}")
    try:
        rate_in = float(pricing.get("input_per_million", 0) or 0)
        rate_out = float(pricing.get("output_per_million", 0) or 0)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"inference.model_catalog pricing is not numeric: {pricing!r}") from exc
    if (rate_in and tokens_in is None) or (rate_out and tokens_out is None):
        return {}
    cost = (rate_in * (tokens_in or 0) + rate_out * (tokens_out or 0)) / 1_000_000
    return {"cost": round(cost, 8), "currency": str(pricing.get("currency") or "USD")}


def llm_route(config: Dict[str, Any], request: InferenceRequest) -> Dict[str, Any]:
    """
    Choose a model for a caller that makes the model call itself (1.27.0).

    An external agent runtime that runs its own loop with native tool calling (the
    OpenAI Agents SDK adapter) can't send its calls through :func:`llm_invoke`, which is
    text in, text out. It still gets the same choice: the router's eligibility rules
    (``required_capabilities``, ``sensitivity``) and scoring decide, and a request no
    model is eligible for raises ``NoEligibleModelError``. The caller then calls the
    returned endpoint. This keeps the rule that only this module touches the router.

    Returns ``{"alias", "llm_ref", "backend", "model", "connection", "rationale"}``.
    The choice is emitted as an ``LLMRoute`` trace event.
    """
    from k9_aif_abb.k9_factories.llm_factory import LLMFactory

    router = ModelRouterFactory.get_router(config)
    LLMFactory.ensure_bootstrapped(config)
    decision = router.route(request)
    alias = decision.model_alias
    catalog = getattr(router, "catalog", None)
    entry = catalog.get_model(alias) if catalog is not None else {}
    llm_ref = (entry or {}).get("llm_ref", alias)
    endpoint = LLMFactory.endpoint_for(llm_ref)
    emit_trace_event({
        "type":       "LLMRoute",
        "agent":      _agent_of(request),
        "task_type":  request.task_type or "general",
        "model":      endpoint["model"],
        "model_alias": alias,
        "provider":   endpoint["backend"],
        "rationale":  (decision.rationale or "")[:300],
    })
    log.info("[llm_route] agent=%s task=%s -> %s (%s via %s)", _agent_of(request, "?"),
             request.task_type, alias, endpoint["model"], endpoint["backend"])
    # 1.51.0: how the model was chosen and the catalog entry (its pricing), so the runtime's own
    # LLMCall events carry the same routing fields and cost as llm_invoke()'s.
    try:
        from k9_aif_abb.k9_inference.routers.k9_model_router import route_summary
        route = route_summary(router, decision)
    except Exception as exc:          # a solution's own router may give a decision without every field
        log.warning("[llm_route] route details not read: %s", exc)
        route = {}
    return {"alias": alias, "llm_ref": llm_ref, "rationale": decision.rationale, **endpoint,
            "route": route, "catalog_entry": entry or {}}


async def llm_invoke_stream(config: Dict[str, Any], request: InferenceRequest):
    """
    Invoke the LLM router and yield the response incrementally.

    Streaming counterpart to :func:`llm_invoke`. Use when the caller wants
    to forward text to a UI as it's generated (chat, live console) rather
    than waiting for the complete response.

    Args:
        config:  Application config dict (must contain ``inference`` section).
        request: :class:`InferenceRequest` describing the prompt and task type.

    Yields:
        str: Incremental text chunks. If the underlying router/LLM doesn't
            support true streaming, yields the complete response as a single
            chunk — callers can always use this interface uniformly.

    Note:
        Unlike :func:`llm_invoke`, this does not raise on ``[WARN]``-prefixed
        output — streaming callers typically render chunks as they arrive
        and should check the accumulated text themselves if hard failure
        detection is needed.
    """
    # Same rule as llm_invoke(): governed here unless the caller already is.
    # The request is checked before the first chunk, the complete reply at the
    # end (a streamed reply blocked at egress has already been sent).
    governance = _call_governance(config, request)
    if governance is not None:
        request = _check_request(governance, request)
    if request.images:      # inside an agent too: its input was checked before it attached a picture (1.46.0)
        from k9_aif_abb.k9_governance.vision_governance import check_images
        with governance_decides():
            check_images(config, request.images, _gov_ctx(request))

    router = ModelRouterFactory.get_router(config)
    t0 = time.monotonic()
    full_output = []

    async for chunk in router.ainvoke_stream(request):
        full_output.append(chunk)
        yield chunk

    if governance is not None:
        _check_output(governance, request, "".join(str(c) for c in full_output))

    elapsed_ms = int((time.monotonic() - t0) * 1000)

    emit_trace_event({
        "type":       "LLMCall",
        "agent":      _agent_of(request),
        "task_type":  request.task_type or "general",
        "model":      request.metadata.get("model_alias") if request.metadata else None,
        "latency_ms": elapsed_ms,
        "streamed":   True,
    })

    log.info(
        "[llm_invoke_stream] agent=%s task=%s latency_ms=%d chunks=%d",
        _agent_of(request, "?"),
        request.task_type,
        elapsed_ms,
        len(full_output),
    )
