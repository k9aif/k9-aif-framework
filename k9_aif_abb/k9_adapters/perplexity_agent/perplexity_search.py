# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Ravi Natarajan
# K9-AIF Framework
"""
Web search for a Perplexity agent, as a tool K9-AIF governs.

Perplexity's hosted ``web_search`` runs inside Perplexity, where no K9 check sees the query or
the pages that come back. Its Search API returns the same kind of results to the caller, so here
search is an ordinary ``ToolCapability``: the query is checked before it leaves and the results
are checked before the model reads them.
"""

from __future__ import annotations

import os
from typing import Any, Dict, List, Optional

from perplexity import AsyncPerplexity

from k9_aif_abb.k9_adapters.tool_capability import ToolCapability


def perplexity_search_capability(
    *,
    name: str = "perplexity_search",
    max_results: int = 5,
    domains: Optional[List[str]] = None,
    search_context_size: str = "low",
    api_key_env: str = "PERPLEXITY_API_KEY",
) -> ToolCapability:
    """A ``ToolCapability`` over Perplexity's Search API. The model chooses only the query; how
    many results, and from which ``domains``, is the application's setting."""

    async def handler(args: Dict[str, Any]) -> Dict[str, Any]:
        query = str(args.get("query") or "").strip()
        if not query:
            return {"error": "query is required"}
        params: Dict[str, Any] = {"query": query, "max_results": max_results,
                                  "search_context_size": search_context_size}
        if domains:
            params["search_domain_filter"] = list(domains)
        async with open_client(os.environ.get(api_key_env), api_key_env) as client:
            found = await client.search.create(**params)
        return {"results": [{"title": r.title, "url": r.url, "snippet": r.snippet, "date": r.date}
                            for r in found.results]}

    return ToolCapability(
        name=name,
        description="Search the web. Returns titles, URLs and text snippets.",
        input_schema={"type": "object", "properties": {"query": {"type": "string", "description": "What to search for"}},
                      "required": ["query"], "additionalProperties": False},
        handler=handler,
    )


def open_client(api_key: Optional[str], api_key_env: str, **kwargs: Any) -> AsyncPerplexity:
    """The one place this package builds a client."""
    if not api_key:
        raise RuntimeError(f"[PerplexityAgent] the Perplexity API needs an API key in ${api_key_env}")
    return AsyncPerplexity(api_key=api_key, **kwargs)
