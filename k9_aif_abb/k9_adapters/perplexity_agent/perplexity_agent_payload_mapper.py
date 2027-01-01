# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Ravi Natarajan
# K9-AIF Framework
"""
Payload mapping between K9-AIF payloads and the Perplexity Agent API.

Input side: the same flexible conventions as the other adapters' mappers (``message`` /
``input`` / ``query``). Output side: a finished run becomes the K9-AIF envelope
``{"status", "result", "output_text"}``. Called once, at the facade.
"""

from __future__ import annotations

from typing import Any, Dict


class PerplexityAgentPayloadMapper:
    """Translate K9-AIF payloads to a run's input, and a finished run back."""

    def to_sdk_input(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        payload = payload or {}
        prompt = payload.get("message") or payload.get("input") or payload.get("query") or ""
        mapped = {k: v for k, v in payload.items() if k not in ("message", "input", "query")}
        mapped["prompt"] = prompt or payload.get("prompt") or ""
        return mapped

    def from_sdk_output(self, result: Dict[str, Any]) -> Dict[str, Any]:
        """``result`` is what ``PerplexityAgentOrchestratorAdapter.execute_flow()`` returns."""
        return {
            "status": "success",
            "result": {k: v for k, v in result.items() if k != "output_text"},
            "output_text": result["output_text"],
        }
