# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Ravi Natarajan
# K9-AIF Framework
"""
K9PerplexityAgentAdapter: the facade for running a Perplexity agent under K9-AIF.

Same three-part shape as the other agent adapters: the facade accepts a K9-AIF payload, the
mapper normalizes it once, the orchestrator adapter governs and runs the agent, and the mapper
turns the run back into a K9-AIF result. It is built around ``ToolCapability`` definitions,
never around a request or client the caller prepared.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from k9_aif_abb.k9_adapters.tool_capability import ToolCapability

from .perplexity_agent_orchestrator_adapter import PerplexityAgentOrchestratorAdapter
from .perplexity_agent_payload_mapper import PerplexityAgentPayloadMapper


class K9PerplexityAgentAdapter:
    """Accept K9-AIF payloads, run a governed Perplexity agent, return K9-AIF results."""

    def __init__(
        self,
        capabilities: Optional[List[ToolCapability]] = None,
        mapper: Optional[PerplexityAgentPayloadMapper] = None,
        orchestrator_adapter: Optional[PerplexityAgentOrchestratorAdapter] = None,
        **orchestrator_kwargs: Any,
    ) -> None:
        """``orchestrator_kwargs`` (config=, governance=, instructions=, task_type=, max_turns=,
        enable_zero_trust=, ...) go to the orchestrator adapter."""
        self.mapper = mapper or PerplexityAgentPayloadMapper()
        self.orchestrator_adapter = orchestrator_adapter or PerplexityAgentOrchestratorAdapter(
            capabilities=capabilities or [], **orchestrator_kwargs)

    def execute(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """Entry point for synchronous callers."""
        return self.mapper.from_sdk_output(self.orchestrator_adapter.execute_flow(self.mapper.to_sdk_input(payload)))

    async def execute_async(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """Entry point for callers already inside an event loop."""
        result = await self.orchestrator_adapter.execute_flow_async(self.mapper.to_sdk_input(payload))
        return self.mapper.from_sdk_output(result)
