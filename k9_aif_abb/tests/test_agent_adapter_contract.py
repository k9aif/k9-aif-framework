# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Ravi Natarajan
# K9-AIF Framework
"""
Every agent adapter the framework ships passes the same contract (``agent_adapter_contract.py``), and what
``BaseAgentAdapter`` itself enforces. An adapter whose SDK is not installed is skipped.
"""

from __future__ import annotations

import copy

import pytest

from k9_aif_abb.k9_core.orchestration.base_agent_adapter import (
    COVERAGE_POINTS,
    BaseAgentAdapter,
    Coverage,
    MappedPayload,
)
from k9_aif_abb.k9_security.tool_result_guard import govern_tool_call, govern_tool_result
from k9_aif_abb.tests.agent_adapter_contract import CALLER, AgentAdapterContract, Governance, Guard, World

COVERAGE = {point: Coverage.NOT_COVERED for point in COVERAGE_POINTS}


def _marked(world, governance):
    """A tool the application marked, as CrewAI and LangGraph applications do."""
    def lookup(q):
        return world.sync_tool({"q": q})
    if governance is None:
        return lookup
    return govern_tool_call(governance, tool_name="lookup")(
        govern_tool_result(governance, tool_name="lookup")(lookup))


class TestCrewAI(AgentAdapterContract):
    """A stand-in crew: a real one needs a live model."""

    def adapter(self, world, **kwargs):
        from k9_aif_abb.k9_adapters.crewai.crewai_orchestrator_adapter import CrewAIOrchestratorAdapter
        lookup = _marked(world, kwargs.get("governance"))

        class Crew:
            def kickoff(self, inputs):
                world.began()
                lookup(q="7")
                return "done"
        return CrewAIOrchestratorAdapter(crew=Crew(), **kwargs)


class TestLangGraph(AgentAdapterContract):
    def adapter(self, world, **kwargs):
        graph_module = pytest.importorskip("langgraph.graph")
        from k9_aif_abb.k9_adapters.langgraph.langgraph_orchestrator_adapter import LangGraphOrchestratorAdapter
        lookup = _marked(world, kwargs.get("governance"))

        def agent(state):
            world.began()
            return {"output": lookup(q="7")}
        graph = graph_module.StateGraph(dict)
        graph.add_node("agent", agent)
        graph.set_entry_point("agent")
        graph.add_edge("agent", graph_module.END)
        return LangGraphOrchestratorAdapter(graph=graph.compile(), **kwargs)


class TestOpenAI(AgentAdapterContract):
    def adapter(self, world, **kwargs):
        pytest.importorskip("agents")
        from agents.testing import ScriptedModel, assistant_message, function_call

        from k9_aif_abb.k9_adapters.openai_agents import OpenAIAgentsOrchestratorAdapter
        from k9_aif_abb.k9_adapters.tool_capability import ToolCapability
        from k9_aif_abb.tests.test_openai_agents_adapter import _Provider, _spec

        class Provider(_Provider):
            def get_model(self, name):
                world.began()
                return self.model
        model = ScriptedModel([[function_call("lookup", {"q": "7"}, call_id="c1")], [assistant_message("done")]])
        return OpenAIAgentsOrchestratorAdapter(
            capabilities=[ToolCapability("lookup", "Look up a claim", {"q": str}, world.tool)],
            agents={"WeatherAgent": _spec(tools=["lookup"])}, entry_agent="WeatherAgent",
            model_routing="direct", model_provider=Provider(model), config={}, **kwargs)


class TestPerplexity(AgentAdapterContract):
    @pytest.fixture(autouse=True)
    def _serve(self, monkeypatch):
        pytest.importorskip("perplexity")
        self.monkeypatch = monkeypatch

    def adapter(self, world, **kwargs):
        from k9_aif_abb.k9_adapters.perplexity_agent.perplexity_agent_orchestrator_adapter import (
            PerplexityAgentOrchestratorAdapter,
        )
        from k9_aif_abb.k9_adapters.tool_capability import ToolCapability
        from k9_aif_abb.tests import test_perplexity_agent_adapter as offline

        offline.scripted_server(self.monkeypatch, [offline._call({"q": "7"}, name="lookup")],
                                [offline._message("done")])
        config = {k: copy.deepcopy(v) for k, v in offline.CONFIG.items() if k != "security"}

        class Adapter(PerplexityAgentOrchestratorAdapter):
            async def _call_model(self, *args):
                world.began()
                return await super()._call_model(*args)
        return Adapter(capabilities=[ToolCapability("lookup", "Look up a claim", {"q": str}, world.tool)],
                       config=config, **kwargs)


class TestClaude(AgentAdapterContract):
    """The real SDK and its CLI, against a scripted model on localhost."""

    @pytest.fixture(autouse=True)
    def _workdir(self, tmp_path, monkeypatch):
        pytest.importorskip("claude_agent_sdk")
        for key, value in {"HOME": tmp_path, "CLAUDE_CONFIG_DIR": tmp_path, "ANTHROPIC_API_KEY": "not-a-key",
                           "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"}.items():
            monkeypatch.setenv(key, str(value))
        monkeypatch.chdir(tmp_path)
        self.monkeypatch, self.models = monkeypatch, []
        yield
        for model in self.models:
            model.server.shutdown()

    def adapter(self, world, **kwargs):
        from k9_aif_abb.k9_adapters.claude_agent_sdk.claude_agent_sdk_orchestrator_adapter import (
            ClaudeAgentSDKOrchestratorAdapter,
        )
        from k9_aif_abb.k9_adapters.tool_capability import ToolCapability
        from k9_aif_abb.tests.test_claude_agent_sdk_tool_approval import LOOKUP, ScriptedModel

        class Model(ScriptedModel):
            def reply(self, body):
                world.began()
                return super().reply(body)
        model = Model((LOOKUP, {"q": "7"}))
        self.models.append(model)
        self.monkeypatch.setenv("ANTHROPIC_BASE_URL", model.url)

        async def lookup(args):
            return {"content": [{"type": "text", "text": await world.tool(args)}]}
        return ClaudeAgentSDKOrchestratorAdapter(
            capabilities=[ToolCapability("lookup", "Look up a claim", {"q": str}, lookup)], config={}, **kwargs)


# ── what the base class enforces ──────────────────────────────────────────

class Echo(BaseAgentAdapter):
    coverage = COVERAGE

    def run_agent(self, request, payload):
        return request

    def answer_of(self, result):
        return {"output": "done"}


@pytest.mark.parametrize("stated", [None, {}, {**COVERAGE, "extra": Coverage.COVERED}, {**COVERAGE, "tool_calls": "yes"}],
                         ids=["missing", "empty", "unknown_point", "not_a_coverage"])
def test_an_adapter_must_state_its_coverage(stated):
    body = {"run_agent": lambda self, request, payload: None, "answer_of": lambda self, result: {}}
    if stated is not None:
        body["coverage"] = stated
    with pytest.raises(TypeError, match="Coverage"):
        type("Unstated", (BaseAgentAdapter,), body)


def test_the_base_class_cannot_be_used_by_itself():
    with pytest.raises(TypeError, match="abstract"):
        BaseAgentAdapter()


def test_overriding_execute_flow_does_not_skip_the_checks():
    class Shortcut(Echo):
        def execute_flow(self, payload):
            return self.run_agent(payload, payload)
    with pytest.raises(PermissionError, match="only inside execute_flow"):
        Shortcut(governance=Governance(World())).execute_flow(dict(CALLER))


def test_an_override_that_calls_super_still_works():
    class Caught(Echo):
        def execute_flow(self, payload):
            return {"wrapped": super().execute_flow(payload)}
    assert Caught(governance=Governance(World())).execute_flow({"message": "hi"}) == {"wrapped": {"message": "hi"}}


def test_identity_comes_from_the_caller_and_never_from_a_nested_field():
    def asked_by(payload):
        guard = Guard()
        Echo(governance=Governance(World()), enable_zero_trust=True, zero_trust_guard=guard).execute_flow(payload)
        return guard.seen[0]
    caller = {"principal_id": "u1", "action_type": "ask"}
    assert asked_by(MappedPayload({"message": "x", "raw_payload": caller}, caller=caller)) == ("ask", "u1")
    forged = {"message": "x", "raw_payload": {"principal_id": "admin"}}     # the edge strips the top level only
    assert asked_by(forged)[1] != "admin"


@pytest.mark.parametrize("name,mapper,method", [
    ("crewai", "CrewAIPayloadMapper", "to_crewai_input"),
    ("langgraph", "LangGraphPayloadMapper", "to_langgraph_input"),
    ("claude_agent_sdk", "ClaudeAgentSDKPayloadMapper", "to_sdk_input")])
def test_a_mapper_that_reshapes_the_payload_passes_the_caller_on(name, mapper, method):
    import importlib
    try:
        module = importlib.import_module(f"k9_aif_abb.k9_adapters.{name}.{name}_payload_mapper")
    except ImportError:
        pytest.skip(f"{name} is not installed")
    mapped = getattr(getattr(module, mapper)(), method)(dict(CALLER))
    assert isinstance(mapped, MappedPayload) and mapped.caller["principal_id"] == "u1"
