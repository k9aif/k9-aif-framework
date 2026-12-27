# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Ravi Natarajan
# K9-AIF Framework
"""An OpenAI client never outlives the event loop it was used on (1.46.1). llm_invoke() gives each call its own loop;
with openai 3.x a client kept across calls failed every second one: "Event loop is closed"."""
import asyncio
from types import SimpleNamespace

import pytest

openai = pytest.importorskip("openai")

from k9_aif_abb.k9_core.inference.azure_openai_llm import AzureOpenAILLM  # noqa: E402
from k9_aif_abb.k9_core.inference.openai_llm import OpenAILLM  # noqa: E402


class _LoopBoundClient:
    """Fails on a second event loop, as a real client with an open connection does."""

    def __init__(self, **_):
        self.loop, self.closed = None, False
        self.chat = SimpleNamespace(completions=self)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        self.closed = True

    async def create(self, **_):
        loop = asyncio.get_running_loop()
        if self.loop not in (None, loop) or self.closed:
            raise RuntimeError("Event loop is closed")
        self.loop = loop
        return SimpleNamespace(usage=None, choices=[SimpleNamespace(
            message=SimpleNamespace(content="ok"), finish_reason="stop")])


@pytest.mark.parametrize("name, build", [
    ("AsyncOpenAI", lambda: OpenAILLM(api_key="k", model="m")),
    ("AsyncAzureOpenAI", lambda: AzureOpenAILLM(api_key="k", azure_endpoint="http://a.test", deployment="d")),
])
def test_calls_on_separate_loops_all_answer_and_close_their_client(monkeypatch, name, build):
    made = []
    monkeypatch.setattr(openai, name, lambda **kw: made.append(_LoopBoundClient(**kw)) or made[-1])
    llm = build()
    assert [asyncio.run(llm.generate("hi")) for _ in range(3)] == ["ok"] * 3
    assert all(client.closed for client in made if client.loop)
