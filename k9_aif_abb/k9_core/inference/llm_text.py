# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Ravi Natarajan
# K9-AIF Framework
"""
LLMText: a model's reply with the token counts its server reported (1.41.0).

``BaseLLM.generate()`` returns ``str``. A backend that knows the counts returns an ``LLMText``,
a ``str`` subclass, so every caller that treats the reply as text is unchanged; the model router
reads the counts with :func:`usage_of` and puts them on ``InferenceResponse.token_usage``, and
``llm_invoke()`` puts them on the ``LLMCall`` trace event.

Before 1.41.0 every backend returned plain text and the counts the server sent were dropped, so
``token_usage`` was always empty and every ``LLMCall`` had ``tokens_in`` / ``tokens_out`` null.

Counts are what the server reported, never estimated: a backend that is not told them returns
plain ``str`` and the event says so with null. String operations (``.strip()``, slicing) return
plain ``str``; read the counts before transforming the reply.
"""

from __future__ import annotations

from typing import Any, Dict, Optional


class LLMText(str):
    """A ``str`` with ``tokens_in``, ``tokens_out`` and ``finish_reason`` from the model server."""

    tokens_in: Optional[int]
    tokens_out: Optional[int]
    finish_reason: Optional[str]

    def __new__(cls, text: str, *, tokens_in: Any = None, tokens_out: Any = None,
                finish_reason: Optional[str] = None) -> "LLMText":
        obj = super().__new__(cls, text)
        obj.tokens_in = _count(tokens_in)
        obj.tokens_out = _count(tokens_out)
        obj.finish_reason = str(finish_reason) if finish_reason else None
        return obj

    def __reduce__(self):
        return (_rebuild, (str(self), self.tokens_in, self.tokens_out, self.finish_reason))


def _rebuild(text, tokens_in, tokens_out, finish_reason):
    return LLMText(text, tokens_in=tokens_in, tokens_out=tokens_out, finish_reason=finish_reason)


def _count(value: Any) -> Optional[int]:
    """A reported count as an int; anything else (missing, negative, not a number) is unknown."""
    if isinstance(value, bool):
        return None
    try:
        n = int(value)
    except (TypeError, ValueError):
        return None
    return n if n >= 0 else None


def usage_of(result: Any) -> Optional[Dict[str, int]]:
    """``{"input", "output", "total"}`` for an :class:`LLMText` with any count, else None.

    ``total`` is present only when both counts are known."""
    if not isinstance(result, LLMText) or (result.tokens_in is None and result.tokens_out is None):
        return None
    usage: Dict[str, int] = {}
    if result.tokens_in is not None:
        usage["input"] = result.tokens_in
    if result.tokens_out is not None:
        usage["output"] = result.tokens_out
    if result.tokens_in is not None and result.tokens_out is not None:
        usage["total"] = result.tokens_in + result.tokens_out
    return usage


def finish_reason_of(result: Any) -> Optional[str]:
    """Why the model stopped (``stop``, ``length``, ...) when the backend reported it."""
    return result.finish_reason if isinstance(result, LLMText) else None
