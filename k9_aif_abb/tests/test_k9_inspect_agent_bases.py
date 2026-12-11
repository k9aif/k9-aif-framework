# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Ravi Natarajan
# K9-AIF Framework
"""1.38.0: k9_inspect knows every framework agent class.

A solution agent that extends an OOB agent (``class ReadPagesAgent(DoclingParser)``) and defines execute() was
reported by K9-CON-001 as "does not extend a K9-AIF agent ABB": the inspector's list of agent bases named the ABBs
and a few OOB agents only. This test walks the framework source and fails when a class descending from BaseAgent
is missing from ROLE_BASES["agent"].
"""

from __future__ import annotations

import ast
from pathlib import Path

from k9_aif_abb.k9_inspect.project import ROLE_BASES

ROOT = Path(__file__).resolve().parent.parent


def _framework_agents() -> set:
    bases: dict = {}
    for f in ROOT.rglob("*.py"):
        if {"tests", "experiments"} & set(f.parts):
            continue
        try:
            tree = ast.parse(f.read_text(encoding="utf-8"))
        except (SyntaxError, UnicodeDecodeError):
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef):
                names = {b.id if isinstance(b, ast.Name) else getattr(b, "attr", None) for b in node.bases}
                bases.setdefault(node.name, set()).update(n for n in names if n)

    def descends(name, seen=frozenset()):
        return any(b == "BaseAgent" or (b in bases and b not in seen and descends(b, seen | {b}))
                   for b in bases.get(name, ()))

    return {c for c in bases if descends(c) and not c.startswith("_")}


def test_every_framework_agent_is_a_known_agent_base():
    missing = sorted(_framework_agents() - ROLE_BASES["agent"])
    assert not missing, f"add to k9_inspect ROLE_BASES['agent']: {missing}"


def test_solution_agent_extending_docling_parser_is_an_agent(tmp_path):
    from k9_aif_abb.k9_inspect.inspector import K9Inspector
    (tmp_path / "agents.py").write_text(
        "from k9_aif_abb.k9_agents.retrieval.docling_parser import DoclingParser\n\n"
        "class ReadPagesAgent(DoclingParser):\n"
        "    def execute(self, payload):\n"
        "        return {}\n", encoding="utf-8")
    report = K9Inspector().inspect(tmp_path)
    assert not [f for f in report.findings if f.rule_id == "K9-CON-001"]
