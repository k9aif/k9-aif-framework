# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Ravi Natarajan
# K9-AIF Framework

# File: k9_aif_abb/k9_core/inference/base_llm.py

import logging
import asyncio
from typing import Optional
from k9_aif_abb.k9_core.base_component import BaseComponent


class BaseLLM(BaseComponent):
    """
    K9-AIF Inference ABB - BaseLLM
    ------------------------------
    Abstract base class for all Large Language Model interfaces.

    Responsibilities:
    - Define the core `generate()` contract for subclasses.
    - Integrate with BaseComponent for telemetry.
    - Serve as the parent for all concrete LLM SBBs.
    """

    layer = "Inference ABB"

    # 1.37.0: True when generate() accepts ``images=[...]`` (data URLs or http(s) URLs, the
    # InferenceRequest.images form). The router sends images only to a backend that sets it and
    # refuses the call otherwise (ImageInputUnsupportedError), so images are never dropped silently.
    supports_images = False

    def __init__(self, name: str = "BaseLLM", monitor: Optional[object] = None):
        super().__init__(monitor=monitor)
        self.name = name
        self.logger = logging.getLogger(self.name)

    async def log(self, message: str, level: str = "INFO"):
        """
        Async-safe logging:
        - If parent's log() is sync, call it directly.
        - If parent's log() returns a coroutine, await it.
        - Avoid duplicate logs: only fall back to Python logging if no parent logger exists.
        """
        try:
            parent_log = getattr(super(), "log", None)
            handled_by_parent = False

            if callable(parent_log):
                result = parent_log(message, level)
                if asyncio.iscoroutine(result):
                    await result
                handled_by_parent = True

            if not handled_by_parent:
                # Fallback to standard Python logging
                py_level = getattr(logging, level.upper(), logging.INFO)
                self.logger.log(py_level, message)

        except Exception as e:
            # Last-resort fallback to stdout to avoid crashing on logging
            print(f"[LLM LOG ERROR] {e}: {message}")

    # ------------------------------------------------------------------
    # Abstract inference contract
    # ------------------------------------------------------------------
    def generate(self, prompt: str, system_prompt: Optional[str] = None) -> str:
        """
        Generate a text completion or inference result for a given prompt.

        Args:
            prompt: The user prompt / task content.
            system_prompt: Optional system-level instructions (role, persona,
                constraints). Kept separate from the user prompt so providers
                that support a dedicated system channel (Ollama ``system``,
                Claude ``system``, etc.) can use it — and so the system portion
                is cacheable independently of per-request content.

        Subclasses must override this method to connect to their backend LLM.
        A backend that sets ``supports_images = True`` also takes
        ``images=[...]`` (1.37.0); the router passes it only when a request
        carries images.
        """
        raise NotImplementedError("Subclasses must implement generate()")

    async def generate_stream(self, prompt: str, system_prompt: Optional[str] = None):
        """
        Yield response text incrementally as it becomes available.

        Optional capability — not every adapter must implement this. The
        default raises ``NotImplementedError`` so callers (``K9ModelRouter``)
        can detect support via ``hasattr`` and fall back to ``generate()``
        for adapters that don't override it.

        Args:
            prompt: The user prompt / task content.
            system_prompt: Optional system-level instructions — same
                separation as ``generate()``.

        Yields:
            str: Incremental text chunks as the model produces them.
        """
        raise NotImplementedError(
            f"{self.__class__.__name__} does not implement generate_stream(). "
            "Override it to enable streaming for this adapter."
        )