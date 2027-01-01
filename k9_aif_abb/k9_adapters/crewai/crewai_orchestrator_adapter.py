# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Ravi Natarajan
# K9-AIF Framework

from __future__ import annotations

from typing import Any, Dict, Optional

from k9_aif_abb.k9_core.orchestration.base_agent_adapter import BaseAgentAdapter, Coverage


class CrewAIOrchestratorAdapter(BaseAgentAdapter):
    """
    Adapter that wraps a CrewAI Crew and exposes it through K9-AIF orchestration contracts.

    Governance is invoked unconditionally on every call, exactly like any
    native K9-AIF orchestrator — there is no config.yaml flag that gates
    this (an earlier ``governance.enabled`` key seen in some example
    config.yaml files is not read by any framework code; do not add a
    reference to it here). What varies is which governance object
    ``require_governance()`` resolved at construction time: pass a real
    one via ``governance=`` for actual enforcement, or leave it unset and
    get ``NoopGovernance`` (silent passthrough, gated only by ``K9_ENV``).
    """

    status_prefix = "CrewAISession"
    coverage = {
        "tool_calls": Coverage.MARKED_TOOLS,
        "tool_results": Coverage.MARKED_TOOLS,
        "built_in_tools": Coverage.MARKED_TOOLS,
        "model_choice": Coverage.NOT_COVERED,      # the crew's own, unless its LLM is the K9 bridge
        "model_calls": Coverage.NOT_COVERED,
        "human_review": Coverage.NOT_COVERED,     # CrewAI can hand a tool's exception to the model
    }

    def __init__(
        self,
        crew: Any,
        name: Optional[str] = None,
        config: Optional[Dict[str, Any]] = None,
        governance: Optional[Any] = None,
        **base_orchestrator_kwargs: Any,
    ) -> None:
        super().__init__(adapter_name=name or "CrewAIOrchestratorAdapter", config=config, governance=governance,
                         **base_orchestrator_kwargs)
        self.crew = crew

    def adapt_input(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """
        Thin pass-through — the same double-normalization defect as
        adapt_output(), on the input side. CrewAIPayloadMapper.to_crewai_
        input() already normalizes the payload once, at the facade layer,
        before execute_flow() ever sees it; re-running the identical logic
        here re-wrapped an already-normalized payload, producing a doubly
        nested "raw_payload" on every call.
        """
        return payload or {}

    def adapt_output(self, result: Any) -> Any:
        """
        Thin pass-through. Full envelope normalization ({"status",
        "result", "output_text"}) is CrewAIPayloadMapper.from_crewai_
        output()'s job, called exactly once, at the facade layer
        (K9CrewAIAdapter.execute()). Applying the same normalization
        here too was a real, previously-shipped bug: it silently
        double-wrapped every response into a garbled, nested payload —
        see the Claude Agent SDK adapter's CLAUDE.md, which documents
        this exact defect in this exact file as the invariant its own
        adapt_output() must not repeat.
        """
        return result

    def run_agent(self, request: Dict[str, Any], payload: Dict[str, Any]) -> Any:
        if hasattr(self.crew, "kickoff"):
            return self.crew.kickoff(inputs=request)
        if hasattr(self.crew, "run"):
            return self.crew.run(request)
        raise AttributeError("Provided CrewAI crew does not support kickoff() or run().")

    def answer_of(self, result: Any) -> Any:
        return result

    def with_checked_answer(self, result: Any, checked: Any) -> Any:
        return checked
