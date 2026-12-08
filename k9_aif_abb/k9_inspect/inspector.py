# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Ravi Natarajan
# K9-AIF Framework
"""K9Inspector — runs every registered rule over a solution folder."""

from __future__ import annotations

import logging
import subprocess
from typing import Any, Dict, Iterable, Optional

from .models import InspectionReport, RuleOutcome
from .project import SolutionProject
from .registry import InspectionRuleRegistry

log = logging.getLogger(__name__)


def _framework_version() -> str:
    try:
        from importlib.metadata import version
        return version("k9-aif")
    except Exception:
        return "unknown"


def _git_commit(root) -> Optional[str]:
    try:
        out = subprocess.run(["git", "-C", str(root), "rev-parse", "--short", "HEAD"],
                             capture_output=True, text=True, timeout=10)
        return out.stdout.strip() or None if out.returncode == 0 else None
    except Exception:
        return None


FRAMEWORK_NOTE = (
    "This folder is the K9-AIF framework itself: the Architecture Building Blocks (ABBs) that solutions extend. "
    "The inspection rules check solutions built on K9-AIF (SBBs) against these contracts, so they are not applied "
    "here; inside the framework, its own base classes are local, not imported, and the rules would misread them. "
    "The framework is checked by its own test suite. Inspect a solution, or one of the framework's examples "
    "(examples/<App>), instead.")


class K9Inspector:
    """Static conformance inspection of a K9-AIF solution.

        report = K9Inspector().inspect("examples/MyApp")
        print(report.to_markdown())
    """

    def __init__(self, config: Optional[Dict[str, Any]] = None, only: Optional[Iterable[str]] = None) -> None:
        self.config = config or {}
        self.only = set(only) if only else None

    def inspect(self, root, source: Optional[str] = None) -> InspectionReport:
        project = SolutionProject(root)
        report = InspectionReport(
            root=str(project.root), source=source or str(project.root), framework_version=_framework_version(),
            files_python=len(project.modules), files_yaml=len(project.yaml_docs), commit=_git_commit(project.root))
        from .rules.config_rules import framework_status
        from .rules.config_rules import latest_release
        latest = self.config.get("latest_version") or latest_release() or report.framework_version
        report.framework = framework_status(project, "" if latest == "unknown" else latest)
        if project.is_framework:
            report.scope = "framework"
            report.note = FRAMEWORK_NOTE
            return report
        for rule_cls in InspectionRuleRegistry.all():
            if self.only and rule_cls.rule_id not in self.only:
                continue
            rule_cfg = dict(self.config.get(rule_cls.rule_id) or {})
            rule_cfg.setdefault("latest_version", latest if latest != "unknown" else None)
            rule = rule_cls(rule_cfg)
            try:
                found = rule.inspect(project)
            except Exception as exc:          # a broken rule must not hide the others
                log.exception("rule %s failed", rule.rule_id)
                found = [rule.finding(f"rule could not run: {type(exc).__name__}: {exc}")]
            report.findings.extend(found)
            report.rules.append(RuleOutcome(rule.rule_id, rule.title, rule.category, rule.severity,
                                            not found, len(found)))
        return report
