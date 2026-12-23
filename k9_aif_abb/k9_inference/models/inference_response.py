# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Ravi Natarajan
# K9-AIF Framework

from pydantic import BaseModel
from typing import Any, Optional, Dict


class InferenceResponse(BaseModel):
    output: str

    model_alias: Optional[str] = None
    provider: Optional[str] = None

    # {"input", "output", "total"} as the model server reported them (1.41.0: filled by the router from the
    # backend's LLMText reply; before, always None). None when the backend was not told.
    token_usage: Optional[Dict[str, int]] = None
    latency_ms: Optional[int] = None

    # 1.41.0: why the model stopped (stop, length, ...) when the backend reported it, and how the router
    # chose the model (router, strategy, score, rationale, required_capabilities, eligible), for LLMCall.
    finish_reason: Optional[str] = None
    route: Optional[Dict[str, Any]] = None