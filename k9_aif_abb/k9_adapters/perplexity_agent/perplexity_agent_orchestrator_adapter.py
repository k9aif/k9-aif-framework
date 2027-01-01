# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Ravi Natarajan
# K9-AIF Framework
"""
PerplexityAgentOrchestratorAdapter: a Perplexity Agent API tool loop, run and governed by K9-AIF.

Checked against perplexityai 0.52.0 and Perplexity's public docs (2027-01-01).

WHO RUNS WHAT. Perplexity runs the model. It does not run the application's functions: a reply
that wants one carries a ``function_call`` item, and the caller runs it and sends back a
``function_call_output``. So the loop is here, and every step passes K9-AIF on the way:

1. Before the run: Zero Trust, then ingress governance on the request.
2. Model choice: the K9 Model Router, once per run, among catalog models marked ``perplexity``.
   No eligible model raises ``NoEligibleModelError`` and nothing is sent.
3. Every tool call: Zero Trust (action ``perplexity_tool:<name>``), then governance on its
   arguments, BEFORE the handler runs. A refused call never runs; the model is told so.
4. Every tool result: ingress governance before the model reads it. A refused result is replaced
   by a notice.
5. Every reply text, and the final answer: egress governance.

WHAT IS NEVER SENT. Hosted tools (web_search, fetch_url, sandbox, mcp, ...) run inside Perplexity,
where no K9 check sees them, so only functions built from a ``ToolCapability`` are sent.
``effort``, ``profile`` and ``preset`` can bring a model and hosted tools of their own, and
``models`` can move a request to another model, so the request has no field for them. If a reply
shows that a hosted tool ran anyway, the run is refused.

WHAT THIS DOES NOT DO. The request, the tool results and the answer are processed by Perplexity
and the model provider behind it. Data that must stay on premises must not use this adapter.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
from typing import Any, Dict, List, Optional

from k9_aif_abb.k9_adapters.tool_capability import ToolCapability
from k9_aif_abb.k9_core.base_adapter import BaseAdapter
from k9_aif_abb.k9_core.governance.call_context import governed_call
from k9_aif_abb.k9_core.governance.pipeline import assert_governed
from k9_aif_abb.k9_core.orchestration.base_orchestrator import BaseOrchestrator
from k9_aif_abb.k9_core.tools.base_tool_dispatcher import BaseToolDispatcher, gate_enabled
from k9_aif_abb.k9_core.tools.tool_gate_context import GateSession, gate_session
from k9_aif_abb.k9_inference.models.inference_request import InferenceRequest
from k9_aif_abb.k9_security.tool_result_guard import screen_tool_call, screen_tool_result, withheld_value
from k9_aif_abb.k9_security.vulnerability.review_state import approved_reviews
from k9_aif_abb.k9_utils.llm_invoke import call_cost, llm_route
from k9_aif_abb.k9_utils.trace_events import emit_trace_event, stopped, trace_id_from, trace_scope

from .perplexity_search import open_client

# The catalog capability, and the llm_factory backend, of a model Perplexity serves.
PERPLEXITY = "perplexity"

# Tools Perplexity runs itself. A capability may not take one of these names: a trace would then
# not show which of the two ran.
HOSTED_TOOLS = frozenset({"web_search", "fetch_url", "people_search", "finance_search", "sandbox", "mcp",
                          "load_skill", "share_file", "browser", "advisor"})

# What a reply may contain. Anything else is the output of a tool that ran inside Perplexity.
_EXPECTED_ITEMS = frozenset({"message", "function_call", "reasoning"})

_TOOL_NAME = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")
_JSON_TYPES = {str: "string", int: "integer", float: "number", bool: "boolean"}
_IDENTITY_KEYS = ("principal_id", "roles", "tenant_id", "trust_zone", "request_id", "session_id",
                  "data_sensitivity", "_k9_identity")


def _json_schema(schema: Any) -> Dict[str, Any]:
    """A JSON Schema object, or the ``{"name": type}`` shorthand ``ToolCapability`` allows."""
    if isinstance(schema, dict) and schema.get("type") == "object":
        return schema
    props = {k: {"type": _JSON_TYPES.get(v, "string")} for k, v in (schema or {}).items()}
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


class PerplexityAgentOrchestratorAdapter(BaseOrchestrator, BaseAdapter):
    """
    Parameters
    ----------
    capabilities:
        Every function the model may ask for. Nothing else becomes a tool.
    instructions:
        System instructions for the model.
    task_type:
        What the K9 Model Router matches against the catalog (default ``"general"``).
    sensitivity, required_capabilities:
        Routing constraints. A payload whose ``data_sensitivity`` is confidential or restricted is
        routed as confidential whatever ``sensitivity`` says.
    max_turns:
        Most model calls in one run. The last one must be an answer: tools it asks for are not run.
    max_output_tokens:
        Per model call.
    on_model_mismatch:
        The reply names a model other than the approved one: ``"audit"`` (default) records a
        ``ModelMismatch`` event and goes on; ``"block"`` records it and refuses the run.
    timeout_s:
        Per model call.
    """

    def __init__(
        self,
        capabilities: List[ToolCapability],
        instructions: Optional[str] = None,
        task_type: str = "general",
        sensitivity: Optional[str] = None,
        required_capabilities: Optional[List[str]] = None,
        max_turns: int = 10,
        max_output_tokens: Optional[int] = None,
        on_model_mismatch: str = "audit",
        timeout_s: float = 120.0,
        govern_tool_results: bool = True,
        name: Optional[str] = None,
        **base_orchestrator_kwargs: Any,
    ) -> None:
        BaseAdapter.__init__(self, adapter_name=name or "PerplexityAgentOrchestratorAdapter")
        BaseOrchestrator.__init__(self, **base_orchestrator_kwargs)
        if max_turns < 1:
            raise ValueError("[PerplexityAgentOrchestratorAdapter] max_turns must be at least 1")
        if on_model_mismatch not in ("audit", "block"):
            raise ValueError(f"[PerplexityAgentOrchestratorAdapter] on_model_mismatch must be 'audit' or 'block', "
                             f"got {on_model_mismatch!r}")
        self.instructions = instructions
        self.task_type = task_type
        self.sensitivity = sensitivity
        self.required_capabilities = list(required_capabilities or [])
        self.max_turns = max_turns
        self.max_output_tokens = max_output_tokens
        self.on_model_mismatch = on_model_mismatch
        self.timeout_s = timeout_s
        self.govern_tool_results = govern_tool_results
        self._capabilities = self._register(capabilities)

    # ── construction-time validation ─────────────────────────────────────

    @staticmethod
    def _register(capabilities: List[ToolCapability]) -> Dict[str, ToolCapability]:
        registered: Dict[str, ToolCapability] = {}
        for cap in capabilities:
            if not isinstance(cap, ToolCapability):
                raise ValueError(
                    f"[PerplexityAgentOrchestratorAdapter] {cap!r} is not a ToolCapability. Tools Perplexity runs "
                    "itself (web_search, fetch_url, sandbox, mcp, ...) can't be given: no K9 check would see them "
                    "run. For web search use perplexity_search_capability().")
            if cap.name in HOSTED_TOOLS:
                raise ValueError(f"[PerplexityAgentOrchestratorAdapter] '{cap.name}' is the name of a tool Perplexity "
                                 "runs itself; give the capability another name")
            if not _TOOL_NAME.match(cap.name or ""):
                raise ValueError(f"[PerplexityAgentOrchestratorAdapter] tool name {cap.name!r} must be 1 to 64 "
                                 "letters, digits, '_' or '-'")
            if not (cap.description or "").strip():
                raise ValueError(f"[PerplexityAgentOrchestratorAdapter] tool '{cap.name}' has no description; "
                                 "the Agent API refuses such a request")
            if cap.name in registered:
                raise ValueError(f"[PerplexityAgentOrchestratorAdapter] tool '{cap.name}' is registered twice")
            registered[cap.name] = cap
        return registered

    def _tools(self) -> List[Dict[str, Any]]:
        return [{"type": "function", "name": c.name, "description": c.description,
                 "parameters": _json_schema(c.input_schema)} for c in self._capabilities.values()]

    # ── BaseAdapter contract (thin; the mapper normalizes once, at the facade) ──

    def adapt_input(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        return payload or {}

    def adapt_output(self, result: Any) -> Any:
        return result

    # ── BaseOrchestrator contract ─────────────────────────────────────────

    def execute_flow(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        assert_governed(self.governance, self.layer, self.logger)
        self.validate_payload(payload)
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(self._execute_flow_governed(payload))
        raise RuntimeError("[PerplexityAgentOrchestratorAdapter] execute_flow() was called inside a running event "
                           "loop. Use 'await adapter.execute_flow_async(payload)' there.")

    async def execute_flow_async(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        assert_governed(self.governance, self.layer, self.logger)
        self.validate_payload(payload)
        return await self._execute_flow_governed(payload)

    async def _execute_flow_governed(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        with governed_call(self), trace_scope(trace_id_from(payload)), approved_reviews(payload):
            sdk_input = self.adapt_input(payload)

            zt = self.apply_zero_trust(sdk_input)
            if not zt["allowed"]:
                raise PermissionError(f"[PerplexityAgentOrchestratorAdapter] Zero Trust denied run: {zt.get('reason')}")

            governed = await self.apply_pre_governance(sdk_input, self._ctx("ingress"))
            prompt = (governed or sdk_input).get("prompt") or ""
            if not prompt:
                raise ValueError("[PerplexityAgentOrchestratorAdapter] the payload has no prompt")

            route = self._route(sdk_input)
            self.publish_status("PerplexityAgentRunStarted", {"adapter": self.adapter_name, "model": route["model"]})
            result = await self._run_gated(prompt, route, sdk_input)
            self.publish_status("PerplexityAgentRunCompleted", {
                "adapter": self.adapter_name, "model": route["model"], "model_calls": result["model_calls"]})
            return self.adapt_output(result)

    def _ctx(self, checkpoint: str) -> Dict[str, Any]:
        return {**self._governance_context(), "checkpoint": checkpoint}

    # ── the model: the K9 Model Router's choice ───────────────────────────

    def _route(self, sdk_input: Dict[str, Any]) -> Dict[str, Any]:
        required = list(dict.fromkeys([*self.required_capabilities, PERPLEXITY,
                                       *(["tool_calling"] if self._capabilities else [])]))
        sensitivity = self.sensitivity
        if str(sdk_input.get("data_sensitivity") or "").lower() in ("confidential", "restricted"):
            sensitivity = "confidential"
        route = llm_route(self.config, InferenceRequest(
            prompt="", task_type=self.task_type, sensitivity=sensitivity, required_capabilities=required,
            metadata={"agent": self.adapter_name, "runtime": "perplexity_agent"}))
        if (route["backend"] or "").lower() != PERPLEXITY:
            raise ValueError(
                f"[PerplexityAgentOrchestratorAdapter] model alias '{route['alias']}' is marked '{PERPLEXITY}' in the "
                f"model catalog but served by backend '{route['backend']}'. Set backend: {PERPLEXITY} on its "
                "inference.llm_factory.models entry.")
        return route

    def _client(self, route: Dict[str, Any]) -> Any:
        """``base_url`` and ``api_key_env`` come from the model's own llm_factory entry only.
        ``route["connection"]`` also holds the factory-wide settings, which usually describe another
        server (Ollama, for one): the request and the key must not go there."""
        models = ((self.config.get("inference") or {}).get("llm_factory") or {}).get("models") or {}
        own = models.get(route["llm_ref"])
        own = own if isinstance(own, dict) else {}
        key_env = own.get("api_key_env") or "PERPLEXITY_API_KEY"
        kwargs: Dict[str, Any] = {"timeout": self.timeout_s}
        if own.get("base_url"):
            kwargs["base_url"] = own["base_url"]
        return open_client(os.environ.get(key_env), key_env, **kwargs)

    # ── the loop ──────────────────────────────────────────────────────────

    async def _run_gated(self, prompt: str, route: Dict[str, Any], sdk_input: Dict[str, Any]) -> Dict[str, Any]:
        """With ``security.tool_gate.enabled``, a handler that calls an MCP tool through a
        ``BaseConnector`` is proposed to the dispatcher, and a review raised there is not lost."""
        if not gate_enabled(self.config):
            return await self._run(prompt, route, sdk_input)
        session = GateSession(BaseToolDispatcher.from_config(self.config, governance=self.governance),
                              agent_id=self.adapter_name)
        with gate_session(session):
            result = await self._run(prompt, route, sdk_input)
        if session.pending:
            raise session.pending[0]
        return result

    async def _run(self, prompt: str, route: Dict[str, Any], sdk_input: Dict[str, Any]) -> Dict[str, Any]:
        identity = {k: sdk_input[k] for k in _IDENTITY_KEYS if k in sdk_input}
        items: List[Dict[str, Any]] = [{"type": "message", "role": "user", "content": prompt}]
        tool_calls: List[Dict[str, Any]] = []
        served: List[str] = []

        async with self._client(route) as client:
            for turn in range(1, self.max_turns + 1):
                response = await self._call_model(client, route, items)
                served.append(response.model)
                text = response.output_text
                calls = [i for i in response.output if i.type == "function_call"]

                if not calls:
                    if not text:
                        raise RuntimeError("[PerplexityAgentOrchestratorAdapter] the model returned no answer")
                    await self.apply_post_governance({"output": text}, self._ctx("egress"))
                    return {"output_text": text, "model": route["model"], "model_alias": route["alias"],
                            "models_served": list(dict.fromkeys(served)), "model_calls": turn,
                            "tool_calls": tool_calls}

                if turn == self.max_turns:
                    break                       # no model call is left to read a result: don't run the tools
                if text:
                    await self.apply_post_governance({"output": text}, self._ctx("reply"))
                    items.append({"type": "message", "role": "assistant", "content": text})
                outputs = []
                for call in calls:
                    output, outcome = await self._run_tool(call, identity)
                    tool_calls.append({"tool": call.name, "outcome": outcome})
                    replay = {"type": "function_call", "call_id": call.call_id, "name": call.name,
                              "arguments": call.arguments}
                    answer = {"type": "function_call_output", "call_id": call.call_id, "name": call.name,
                              "output": output}
                    if call.thought_signature:          # some models refuse a replay without it
                        replay["thought_signature"] = answer["thought_signature"] = call.thought_signature
                    items.append(replay)
                    outputs.append(answer)
                items.extend(outputs)

        raise RuntimeError(f"[PerplexityAgentOrchestratorAdapter] no answer after max_turns={self.max_turns} "
                           "model calls")

    async def _call_model(self, client: Any, route: Dict[str, Any], items: List[Dict[str, Any]]) -> Any:
        """One model call. Every field of the request is set here; there is no pass-through."""
        request: Dict[str, Any] = {"model": route["model"], "input": items, "store": False}
        if self._capabilities:
            request["tools"] = self._tools()
        if self.instructions:
            request["instructions"] = self.instructions
        if self.max_output_tokens:
            request["max_output_tokens"] = self.max_output_tokens

        t0 = time.monotonic()
        response = await client.responses.create(**request)
        self._report(route, response, int((time.monotonic() - t0) * 1000))

        hosted = sorted({i.type for i in response.output} - _EXPECTED_ITEMS)
        if hosted:
            raise stopped(PermissionError(
                f"[PerplexityAgentOrchestratorAdapter] the reply holds output of tools K9-AIF did not run: {hosted}"),
                "PerplexityAgentOrchestratorAdapter", "hosted_tool")
        if response.status not in ("completed", "requires_action"):
            detail = response.error.message if response.error else "no detail given"
            raise RuntimeError(f"[PerplexityAgentOrchestratorAdapter] model call ended '{response.status}': {detail}")
        if response.model != route["model"]:
            emit_trace_event({"type": "ModelMismatch", "agent": self.adapter_name, "approved": route["model"],
                              "served": response.model, "action": self.on_model_mismatch})
            self.logger.warning("[PerplexityAgentOrchestratorAdapter] approved model %s, served by %s",
                                route["model"], response.model)
            if self.on_model_mismatch == "block":
                raise stopped(PermissionError(
                    f"[PerplexityAgentOrchestratorAdapter] approved model {route['model']}, but the reply came from "
                    f"{response.model}"), "PerplexityAgentOrchestratorAdapter", "model_mismatch")
        return response

    def _report(self, route: Dict[str, Any], response: Any, latency_ms: int) -> None:
        """An ``LLMCall`` trace event, like a call through ``llm_invoke()``: never its content."""
        usage = response.usage
        tokens_in, tokens_out = getattr(usage, "input_tokens", None), getattr(usage, "output_tokens", None)
        event = {"type": "LLMCall", "agent": self.adapter_name, "task_type": self.task_type,
                 "model": response.model, "model_alias": route["alias"], "provider": PERPLEXITY,
                 "latency_ms": latency_ms, "tokens_in": tokens_in, "tokens_out": tokens_out}
        for key, value in (route.get("route") or {}).items():
            event["router" if key == "router" else f"route_{key}"] = value
        cost = getattr(usage, "cost", None)
        if cost is not None:                    # what Perplexity charged, rather than an estimate
            event.update({"cost": cost.total_cost, "currency": cost.currency})
        else:
            event.update(call_cost(route.get("catalog_entry"), tokens_in, tokens_out))
        emit_trace_event(event)

    # ── one tool call ─────────────────────────────────────────────────────

    async def _run_tool(self, call: Any, identity: Dict[str, Any]) -> tuple[str, str]:
        """``(text for the model, outcome)``. A refusal is told to the model, which can answer
        without the tool. What the handler itself raises (``RequiresHIL`` included) ends the run."""
        cap = self._capabilities.get(call.name)
        if cap is None:
            emit_trace_event({"type": "ToolCallScreen", "tool": call.name, "allowed": False,
                              "reason": "not a registered tool"})
            return f"Tool call refused: '{call.name}' is not a registered tool.", "refused"
        try:
            args = json.loads(call.arguments or "{}")
        except ValueError:
            args = None
        if not isinstance(args, dict):
            return "Tool call not run: the arguments are not a JSON object.", "invalid"

        zt = self.apply_zero_trust({**identity, "action_type": f"perplexity_tool:{cap.name}",
                                    "tool_name": cap.name, "tool_arguments": args})
        if not zt["allowed"]:
            return f"Tool call refused by Zero Trust: {zt.get('reason')}", "refused"
        try:
            # Applications list ToolArgumentCheck under ingress or under egress: both are run.
            await screen_tool_call(self.governance, cap.name, args, ctx=self._ctx("tool_call"))
            await self.apply_post_governance({"tool_name": cap.name, "tool_arguments": args}, self._ctx("tool_call"))
        except PermissionError as exc:
            self.logger.warning("[PerplexityAgentOrchestratorAdapter] tool call REFUSED tool=%s: %s", cap.name, exc)
            return f"Tool call refused by governance: {exc}", "refused"

        result = await cap.handler(args)
        outcome = "completed"
        if self.govern_tool_results:
            try:
                await screen_tool_result(self.governance, cap.name, result, ctx=self._ctx("tool_result"))
            except PermissionError as exc:
                result, outcome = withheld_value(result, str(exc)), "withheld"
        return (result if isinstance(result, str) else json.dumps(result, default=str, ensure_ascii=False)), outcome
