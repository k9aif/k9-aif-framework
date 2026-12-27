# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Ravi Natarajan
# K9-AIF Framework

# File: k9_aif_abb/k9_core/inference/openai_llm.py

import logging
from functools import partial
from typing import Any, Dict, List, Optional
from k9_aif_abb.k9_core.inference.base_llm import BaseLLM
from k9_aif_abb.k9_core.inference.llm_text import LLMText


class OpenAILLM(BaseLLM):
    """
    K9-AIF Inference SBB - OpenAILLM
    ----------------------------------
    OpenAI-compatible LLM backend. Works with:
      - OpenAI API  (base_url=None, api_key=OPENAI_API_KEY)
      - Grok / xAI  (base_url="https://api.x.ai/v1", api_key=GROK_API_KEY)
      - Any OpenAI-compatible endpoint

    Drop-in replacement for OllamaLLM — same generate() contract.
    Provider is selected via backend: openai in config.yaml.
    """

    layer = "Inference SBB"
    supports_images = True   # 1.37.0: chat-completions image parts (OpenAI, vLLM and other compatible servers)

    def __init__(
        self,
        api_key: str,
        model: str = "gpt-4o-mini",
        base_url: Optional[str] = None,
        temperature: float = 0.3,
        max_tokens: int = 2048,
        monitor: Optional[Any] = None,
        **kwargs: Any,
    ):
        super().__init__(name="OpenAILLM", monitor=monitor)
        self.model = model
        self.temperature = temperature
        self.max_tokens = max_tokens

        try:
            from openai import AsyncOpenAI
        except ImportError as exc:
            raise ImportError(
                "openai package is required for OpenAILLM. "
                "Run: pip install openai>=1.0"
            ) from exc

        client_kwargs: dict = {"api_key": api_key}
        if base_url:
            client_kwargs["base_url"] = base_url

        # A client per call (1.46.1): llm_invoke() runs each call on its own event loop, and a client's open
        # connection belongs to the loop that made it. Kept across calls, openai 3.x failed every second one
        # with "Event loop is closed". Built once here too, so a missing key still fails at construction.
        self._new_client = partial(AsyncOpenAI, **client_kwargs)
        self._new_client()
        self.logger = logging.getLogger("OpenAILLM")

    async def generate(self, prompt: str, system_prompt: Optional[str] = None,
                       images: Optional[List[str]] = None) -> str:
        await self.log(f"Sending inference request to OpenAI ({self.model})", "DEBUG")
        messages = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        if images:
            # 1.37.0: the page images first, then the text, as one user message.
            content: List[Dict[str, Any]] = [{"type": "image_url", "image_url": {"url": url}} for url in images]
            content.append({"type": "text", "text": prompt})
            messages.append({"role": "user", "content": content})
        else:
            messages.append({"role": "user", "content": prompt})
        try:
            async with self._new_client() as client:
                response = await client.chat.completions.create(
                    model=self.model,
                    messages=messages,
                    temperature=self.temperature,
                    max_tokens=self.max_tokens,
                )
            text = response.choices[0].message.content or ""
            text = text.strip()
            await self.log(f"OpenAI responded ({len(text)} chars)", "INFO")
            if not text:
                return "[WARN] No response from model."
            usage = getattr(response, "usage", None)          # 1.41.0: the counts the API reports
            return LLMText(text, tokens_in=getattr(usage, "prompt_tokens", None),
                           tokens_out=getattr(usage, "completion_tokens", None),
                           finish_reason=getattr(response.choices[0], "finish_reason", None))
        except Exception as e:
            msg = f"OpenAI request failed: {e}"
            await self.log(msg, "ERROR")
            return f"[WARN] OpenAI call failed: {e}"
