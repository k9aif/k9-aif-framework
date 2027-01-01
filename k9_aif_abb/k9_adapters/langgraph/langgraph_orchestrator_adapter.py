# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Ravi Natarajan
# K9-AIF Framework

from __future__ import annotations

from typing import Any, Dict, Optional

from k9_aif_abb.k9_core.orchestration.base_agent_adapter import BaseAgentAdapter, Coverage


class LangGraphOrchestratorAdapter(BaseAgentAdapter):
    """
    Adapter that wraps a compiled LangGraph (a CompiledStateGraph, the
    result of StateGraph.compile()) and exposes it through K9-AIF
    orchestration contracts.

    Wrapped at the Orchestrator layer, not the Agent layer: a compiled
    graph is itself a multi-node orchestrating construct with its own
    internal execution flow (nodes, edges, conditional branching), the
    same reasoning that put CrewAI's Crew here rather than at the Agent
    layer where the Claude Agent SDK sits (Architecture_Guide.md,
    Pet Store Agentic, Principle 1).

    Governance is invoked unconditionally on every call, exactly like
    every other K9-AIF orchestrator -- built in from this adapter's first
    version, not added after the fact. (The CrewAI adapter's first
    shipped version omitted this; see its own module for the corrected
    history. Not repeating that here.)
    """

    status_prefix = "LangGraphSession"
    coverage = {
        "tool_calls": Coverage.MARKED_TOOLS,
        "tool_results": Coverage.MARKED_TOOLS,
        "built_in_tools": Coverage.MARKED_TOOLS,
        "model_choice": Coverage.NOT_COVERED,      # the graph's own, unless a node calls llm_invoke()
        "model_calls": Coverage.NOT_COVERED,
        "human_review": Coverage.COVERED,
    }

    def __init__(
        self,
        graph: Any,
        name: Optional[str] = None,
        config: Optional[Dict[str, Any]] = None,
        governance: Optional[Any] = None,
        **base_orchestrator_kwargs: Any,
    ) -> None:
        super().__init__(adapter_name=name or "LangGraphOrchestratorAdapter", config=config, governance=governance,
                         **base_orchestrator_kwargs)
        self.graph = graph

    def adapt_input(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """
        Thin pass-through. LangGraphPayloadMapper.to_langgraph_input() is
        the only place that normalizes input, called once at the facade
        layer (K9LangGraphAdapter.execute()). Applying the same
        normalization a second time here would re-wrap an already-
        normalized payload -- the exact double-normalization defect the
        CrewAI adapter shipped with and later had removed from both its
        adapt_input() and adapt_output(). Not repeating it here.
        """
        return payload or {}

    def adapt_output(self, result: Any) -> Any:
        """Thin pass-through -- see adapt_input() docstring; same reasoning,
        output side. LangGraphPayloadMapper.from_langgraph_output() is the
        only normalization point."""
        return result

    def run_agent(self, request: Dict[str, Any], payload: Dict[str, Any]) -> Any:
        return self.graph.invoke(request)

    def answer_of(self, result: Any) -> Any:
        return result

    def with_checked_answer(self, result: Any, checked: Any) -> Any:
        return checked
