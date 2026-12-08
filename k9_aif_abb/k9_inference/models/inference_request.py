# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Ravi Natarajan
# K9-AIF Framework

"""
InferenceRequest — the input contract for all LLM invocations.

``prompt`` carries the user-level content (the task, the document, the question).
``system_prompt`` carries system-level instructions (agent role, persona, constraints).

Keeping them separate allows LLM adapters to use provider-native system channels
(Ollama ``system``, Claude ``system`` parameter, OpenAI ``system`` role) and enables
prompt caching — the system portion is stable across calls and cacheable independently.

Agents populate both from their YAML config::

    req = InferenceRequest(
        system_prompt=f"Role: {self.config.get('role')}\\nGoal: {self.config.get('goal')}",
        prompt=f"Analyze: {payload.get('source_markdown')}",
        task_type="reasoning",
    )
"""

import re

from pydantic import BaseModel, field_validator
from typing import Optional, Dict, Any, List

# One image: a data URL (``data:image/png;base64,...``) or an http(s) URL.
_IMAGE = re.compile(r"^(data:image/[a-z0-9.+-]+;base64,[A-Za-z0-9+/=\s]+|https?://\S+)$", re.IGNORECASE)

# Added to a request's required capabilities when it carries images (1.37.0).
VISION = "vision"


class InferenceRequest(BaseModel):
    prompt: str
    system_prompt: Optional[str] = None

    # Page images or pictures for a vision model (1.37.0): data URLs
    # (``data:image/png;base64,...``) or http(s) URLs. A request with images
    # needs a model whose catalog ``capabilities`` include "vision" (added to
    # the required capabilities automatically), and an LLM backend that
    # accepts images (``BaseLLM.supports_images``); otherwise the call fails,
    # never dropping the images silently. Governance screens the text parts
    # only: text inside an image is not seen by Shield or Guardian before the
    # model reads it, so screen the model's output.
    images: Optional[List[str]] = None
    task_type: Optional[str] = None

    max_tokens: Optional[int] = None
    temperature: Optional[float] = None

    sensitivity: Optional[str] = None

    # Hard routing constraints (1.21): every listed capability must appear in
    # a model's catalog ``capabilities`` or that model is not eligible at all
    # (e.g. ["on_prem"]). ``sensitivity="confidential"`` adds "confidential".
    # Eligibility is decided before any scoring; when no model is eligible
    # the router raises NoEligibleModelError instead of choosing another.
    required_capabilities: Optional[List[str]] = None

    # Routing hints — used by K9ModelRouter scoring.
    # When omitted (None) the router falls back to capability-only matching,
    # preserving backwards compatibility with all existing callers.
    latency_budget: Optional[str] = None   # "realtime" | "interactive" | "batch"
    cost_profile:   Optional[str] = None   # "minimal" | "standard" | "premium"

    # Conversation identity. When given, turns are kept in one session and
    # the router prefers the session's current model on a tie (affinity).
    # Omitted -> a fresh session per call (previous behaviour).
    session_id: Optional[str] = None
    user_id: Optional[str] = None

    metadata: Optional[Dict[str, Any]] = None

    @field_validator("images")
    @classmethod
    def _valid_images(cls, images):
        if images is None:
            return None
        for i, image in enumerate(images):
            if not isinstance(image, str) or not _IMAGE.match(image.strip()):
                raise ValueError(
                    f"images[{i}] must be a data URL (data:image/<type>;base64,...) or an http(s) URL")
        return [image.strip() for image in images] or None
