# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Ravi Natarajan
# K9-AIF Framework

from pydantic import BaseModel
from typing import Dict, List, Optional


class RouteDecision(BaseModel):
    model_alias: str
    provider: Optional[str] = None

    score: Optional[float] = None
    predicted_cost: Optional[float] = None
    predicted_latency_ms: Optional[int] = None

    rationale: Optional[str] = None

    # Learned routing (K9ModelRouter): "rules", "learned", (1.41.0) "default" when no rule matched or
    # (1.53.0) "external" when a routing service picked; the chosen
    # model's predicted quality (0-100), and every candidate's prediction.
    strategy: Optional[str] = None
    predicted_quality: Optional[float] = None
    predictions: Optional[Dict[str, float]] = None

    # 1.41.0: what the choice was made from, for the LLMCall trace event: the capabilities the request
    # required (vision and confidential included), the models that had them, and each one's rule score.
    required_capabilities: Optional[List[str]] = None
    eligible: Optional[List[str]] = None
    rule_scores: Optional[Dict[str, float]] = None

    # 1.53.0: the decision's id at an external routing service, for feedback on it.
    router_session_id: Optional[str] = None
