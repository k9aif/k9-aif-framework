# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Ravi Natarajan
# K9-AIF Framework
"""Rules over configuration, YAML definitions, deployment files and dependencies."""

from __future__ import annotations

import os
import re
from pathlib import Path
import subprocess
from typing import Any, Dict, Iterable, List, Optional, Tuple

import yaml

from ..base_inspection_rule import BaseInspectionRule
from ..models import Finding, Severity
from ..project import SolutionProject, YamlDoc
from ..registry import InspectionRuleRegistry
from k9_aif_abb.k9_utils.config_flags import config_flag

_SECRET_KEY = re.compile(r"(?i)(password|passwd|secret|api[_-]?key|token|access[_-]?key|private[_-]?key)$")
_PLACEHOLDER = re.compile(r"^\s*(\$\{.*\}|\$[A-Z_]+|env:|<.*>|\*+|x+|your[_-].*|changeme.*|example.*|none|null|)\s*$", re.I)


def _get(d: Any, *path: str) -> Any:
    for p in path:
        if not isinstance(d, dict):
            return None
        d = d.get(p)
    return d


def _walk(d: Any, prefix: str = "") -> Iterable[Tuple[str, Any]]:
    if isinstance(d, dict):
        for k, v in d.items():
            yield from _walk(v, f"{prefix}.{k}" if prefix else str(k))
    elif isinstance(d, list):
        for i, v in enumerate(d):
            yield from _walk(v, f"{prefix}[{i}]")
    else:
        yield prefix, d


def _line_of(doc: YamlDoc, needle: str) -> int:
    for i, line in enumerate(doc.text.splitlines(), 1):
        if needle in line:
            return i
    return 0


def _code_mentions(project: SolutionProject, *names: str) -> bool:
    return any(n in m.source for m in project.code_modules() for n in names)


@InspectionRuleRegistry.register
class ShieldEnabledRule(BaseInspectionRule):
    rule_id = "K9-GOV-001"
    title = "Shield governance is enabled"
    category = "Governance"
    severity = Severity.VIOLATION
    description = ("Since k9-aif 1.15 every agent is governed by construction from security.shield in the "
                   "application config. Without it, agents get NoopGovernance, which the framework refuses in "
                   "production (PermissionError before the agent runs), and nothing is checked anywhere else.")
    fix = ("Add security.shield: {enabled: true, ingress: {checks: [InputSizeCheck, PromptInjectionCheck, "
           "PIIBoundaryCheck]}, egress: {checks: [PIIBoundaryCheck, OutboundLinkCheck]}} to config.yaml.")

    def inspect(self, project: SolutionProject) -> List[Finding]:
        configs = project.config_docs()
        if not configs:
            return [self.finding("no application config.yaml found (inference/security/governance sections)",
                                 severity=Severity.WARNING,
                                 fix="Add config/config.yaml; see the framework's config.yaml for the sections.")]
        if any(config_flag(_get(d.data, "security", "shield", "enabled")) is True for d in configs):
            return []
        explicit = _code_mentions(project, "ShieldGovernance(", "GuardianGovernance(", "ChainedGovernance(")
        off = [d for d in configs if config_flag(_get(d.data, "security", "shield", "enabled")) is False]
        d = off[0] if off else configs[0]
        return [self.finding("Shield is explicitly disabled (security.shield.enabled: false)" if off else
                             "security.shield.enabled is not true in any application config",
                             d.rel, _line_of(d, "security:"),
                             severity=Severity.WARNING if explicit else Severity.VIOLATION,
                             fix=self.fix + (" Governance is passed explicitly in code; the config setting makes "
                                             "every agent governed without that." if explicit else ""))]


@InspectionRuleRegistry.register
class ShieldChecksConfiguredRule(BaseInspectionRule):
    rule_id = "K9-GOV-002"
    title = "Shield has ingress and egress checks"
    category = "Governance"
    severity = Severity.VIOLATION
    description = ("ShieldGovernance runs only the checks listed. Enabled with empty lists, it logs enabled=True "
                   "and blocks nothing; a list without the injection check on the way in, or without the personal-data "
                   "check on the way out, misses the attacks most applications see first (1.18.7).")
    fix = "List checks under security.shield.ingress.checks and security.shield.egress.checks."
    REQUIRED = {"ingress": ("PromptInjectionCheck",), "egress": ("PIIBoundaryCheck",)}

    def inspect(self, project: SolutionProject) -> List[Finding]:
        out = []
        for d in project.config_docs():
            shield = dict(_get(d.data, "security", "shield") or {})
            if config_flag(shield.get("enabled")) is not True:
                continue
            path = shield.get("file")
            if path:   # 1.52.0: security.shield.file holds the block (the file's keys win)
                doc = _shield_file(project, str(path))
                if doc is None:
                    out.append(self.finding(f"security.shield.file {path!r} is not in the project", d.rel,
                                            _line_of(d, "file:"), fix="Add the file, or list the checks here."))
                    continue
                data = doc.data or {}
                data = (data.get("security") or {}).get("shield", data) if "security" in data else data.get("shield", data)
                shield.update(data or {})
            from k9_aif_abb.k9_factories.shield_check_factory import check_names
            # 1.52.0: each named chain (security.shield.chains.<name>) is held to the same rule, on the gates it lists
            for chain, block in (shield.get("chains") or {}).items():
                for side in ("ingress", "egress"):
                    if "checks" not in ((block or {}).get(side) or {}):
                        continue
                    listed = check_names(block[side]["checks"] or [])
                    missing = [c for c in self.REQUIRED[side]
                               if c not in listed and not _code_mentions(project, f"{c}(")]
                    if not listed or missing:
                        what = "is empty" if not listed else f"does not run {', '.join(missing)}"
                        out.append(self.finding(f"security.shield.chains.{chain}.{side} {what}", d.rel,
                                                _line_of(d, f"{chain}:")))
            for side in ("ingress", "egress"):
                if shield.get("chains") and side not in shield:
                    continue   # only named chains: no agent-level gate on this side
                listed = check_names(_get(shield, side, "checks") or [])
                if not listed:
                    out.append(self.finding(f"security.shield.{side}.checks is empty", d.rel, _line_of(d, "shield:")))
                    continue
                # A non-empty list is not enough: a config with only InputSizeCheck passed before 1.18.7.
                missing = [c for c in self.REQUIRED[side]
                           if c not in listed and not _code_mentions(project, f"{c}(")]
                if missing:
                    out.append(self.finding(f"security.shield.{side} does not run {', '.join(missing)}", d.rel,
                                            _line_of(d, f"{side}:"),
                                            fix=f"Add {', '.join(missing)} to security.shield.{side}.checks."))
        return out


def _shield_file(project: SolutionProject, path: str):
    """The project's YAML file that ``security.shield.file`` names (the path is relative to where the
    application runs, so match on the path's tail)."""
    tail = path.replace("\\", "/").lstrip("./")
    for doc in project.yaml_docs:
        rel = doc.rel.replace("\\", "/")
        if rel == tail or rel.endswith("/" + tail):
            return doc
    return None


@InspectionRuleRegistry.register
class GuardianConfiguredRule(BaseInspectionRule):
    rule_id = "K9-GOV-004"
    title = "Granite Guardian (semantic screening) is configured"
    category = "Governance"
    severity = Severity.WARNING
    description = ("Pattern checks miss paraphrased attacks; Granite Guardian is the framework's semantic layer "
                   "and is required for a complete governance configuration.")
    fix = "Set governance.guardian.enabled: true (model granite4.1-guardian:8b) or use GuardianGovernance."

    def inspect(self, project: SolutionProject) -> List[Finding]:
        for d in project.config_docs():
            g = d.data.get("governance") or {}
            if isinstance(g, dict) and (config_flag(_get(g, "guardian", "enabled")) is True or str(g.get("provider", "")).lower() == "guardian"
                                        or "guardian" in str(g.get("model_alias", "")).lower()):
                return []
        if _code_mentions(project, "GuardianGovernance", "ProfanityGovernance"):
            return []
        off = [d for d in project.config_docs() if config_flag(_get(d.data, "governance", "guardian", "enabled")) is False]
        if off:
            return [self.finding("Granite Guardian is explicitly disabled (governance.guardian.enabled: false)",
                                 off[0].rel, _line_of(off[0], "guardian:"))]
        return [self.finding("no Granite Guardian configuration found")]


@InspectionRuleRegistry.register
class EgressCoverageRule(BaseInspectionRule):
    rule_id = "K9-GOV-006"
    title = "Egress screens personal data and links"
    category = "Governance"
    severity = Severity.RECOMMENDATION
    description = ("Agent output reaches people: PIIBoundaryCheck flags personal data and OutboundLinkCheck "
                   "blocks phishing links (look-alikes, brand-in-subdomain, payment lures).")
    fix = "Add PIIBoundaryCheck and OutboundLinkCheck (with allowed_domains) to security.shield.egress.checks."

    def inspect(self, project: SolutionProject) -> List[Finding]:
        out = []
        for d in project.config_docs():
            shield = _get(d.data, "security", "shield") or {}
            if config_flag(shield.get("enabled")) is not True:
                continue
            egress = set(_get(shield, "egress", "checks") or [])
            # a check built in code (e.g. an orchestrator's own egress chain) counts too
            missing = [c for c in ("PIIBoundaryCheck", "OutboundLinkCheck")
                       if c not in egress and not _code_mentions(project, f"{c}(")]
            if missing:
                out.append(self.finding(f"egress does not run {', '.join(missing)}", d.rel, _line_of(d, "egress:")))
        return out


@InspectionRuleRegistry.register
class ProductionEnvRule(BaseInspectionRule):
    rule_id = "K9-GOV-005"
    title = "Deployments run with K9_ENV=production"
    category = "Governance"
    severity = Severity.WARNING
    description = ("K9_ENV=development or test turns off the production refusal of ungoverned agents and model "
                   "calls. Deployment files should not set it.")
    fix = "Remove K9_ENV from deployment files (unset means production) or set K9_ENV=production."

    _DEPLOY = ("Containerfile", "Dockerfile", "docker-compose.yml", "docker-compose.yaml", "compose.yaml")

    def inspect(self, project: SolutionProject) -> List[Finding]:
        out = []
        pat = re.compile(r"K9_ENV\s*[=:]\s*['\"]?(dev|development|test)\b", re.I)
        files = [p for p in project.other_files if p.name in self._DEPLOY or p.suffix == ".sh"
                 or p.name.endswith((".env.example", "env-example", ".env.sample"))]
        files += [d.path for d in project.yaml_docs if "pod" in d.path.name or "deploy" in d.path.name
                  or d.path.name in self._DEPLOY]
        for p in files:
            for i, line in enumerate(p.read_text(errors="replace").splitlines(), 1):
                if pat.search(line) and not line.lstrip().startswith("#"):
                    out.append(self.finding("deployment sets K9_ENV to a non-production value",
                                            project.rel(p), i, line.strip()))
        return out


@InspectionRuleRegistry.register
class SecretsInConfigRule(BaseInspectionRule):
    rule_id = "K9-CFG-002"
    title = "No secrets in YAML"
    category = "Secrets"
    severity = Severity.CRITICAL
    description = "Passwords, tokens and keys in YAML end up in the repository and in every image built from it."
    fix = "Read secrets from the environment (.env, gitignored) or a secret manager (SecretManagerFactory)."

    def inspect(self, project: SolutionProject) -> List[Finding]:
        out = []
        for d in project.yaml_docs:
            for path, value in _walk(d.data):
                key = re.split(r"[.\[]", path)[-1] if path else ""
                if isinstance(value, (str, int)) and not isinstance(value, bool) and _SECRET_KEY.search(key) \
                        and not _PLACEHOLDER.match(str(value)) and len(str(value)) >= 4:
                    out.append(self.finding(f"{path} holds a literal value", d.rel, _line_of(d, f"{key}:")))
        return out


@InspectionRuleRegistry.register
class EnvFileTrackedRule(BaseInspectionRule):
    rule_id = "K9-CFG-003"
    title = ".env is not committed"
    category = "Secrets"
    severity = Severity.CRITICAL
    description = "A .env file holds the deployment's secrets; it must be gitignored, with an example file committed instead."
    fix = "git rm --cached .env; add .env to .gitignore; commit an env-example without values."

    def inspect(self, project: SolutionProject) -> List[Finding]:
        envs = [p for p in project.other_files if p.name == ".env" or (p.name.startswith(".env.")
                and not p.name.endswith(("example", "sample", "template")))]
        if not envs:
            return []
        tracked = _git_tracked(project.root)
        out = []
        for p in envs:
            rel = project.rel(p)
            if tracked is None:
                ignored = _gitignore_mentions(project, p.name)
                if not ignored:
                    out.append(self.finding(f"{rel} present and not listed in .gitignore", rel))
            elif rel in tracked:
                out.append(self.finding(f"{rel} is committed to the repository", rel))
        return out


@InspectionRuleRegistry.register
class SquadYamlRule(BaseInspectionRule):
    rule_id = "K9-YAML-001"
    title = "Squad YAML structure"
    category = "Squad/Agent YAML"
    severity = Severity.VIOLATION
    description = ("Squads are defined under a top-level squads: key; each flow step is a mapping with agent:; "
                   "every agent in the flow is declared; squads do not name their orchestrator; review_answer and "
                   "approved_by (1.53.0) are spelled right, and approved_by names an earlier step.")
    fix = "squads: {my_squad: {agents: [A, B], flow: [{agent: A}, {agent: B}]}} — no orchestrator: field."

    def inspect(self, project: SolutionProject) -> List[Finding]:
        out = []
        for d in project.yaml_docs:
            data = d.data
            if not isinstance(data, dict):
                continue
            if "flow" in data and "squads" not in data:
                out.append(self.finding("squad definition without a top-level squads: key — the framework's "
                                        "SquadLoader cannot load it (a custom loader can)", d.rel, _line_of(d, "flow:"),
                                        severity=Severity.WARNING))
                continue
            squads = data.get("squads")
            if not isinstance(squads, dict):
                continue
            for sid, sq in squads.items():
                if not isinstance(sq, dict):
                    continue
                if "orchestrator" in sq:
                    out.append(self.finding(f"squad {sid} names an orchestrator (decoupling)", d.rel, _line_of(d, "orchestrator:")))
                declared = {a if isinstance(a, str) else (a or {}).get("name") or (a or {}).get("agent")
                            for a in (sq.get("agents") or [])}
                for step in sq.get("flow") or []:
                    if isinstance(step, str):
                        out.append(self.finding(f"squad {sid}: flow step '{step}' is a string, not {{agent: ...}}",
                                                d.rel, _line_of(d, step)))
                    elif isinstance(step, dict) and declared and step.get("agent") and step["agent"] not in declared:
                        out.append(self.finding(f"squad {sid}: flow agent {step['agent']} not declared in agents:",
                                                d.rel, _line_of(d, str(step["agent"]))))
                for problem, where in self._control_problems(sq.get("flow") or []):
                    out.append(self.finding(f"squad {sid}: {problem}", d.rel, _line_of(d, where)))
        return out

    @staticmethod
    def _control_problems(flow: List[Any]) -> List[tuple]:
        """What BaseSquad refuses at run time (step_controls.check_flow), found before the application runs."""
        from k9_aif_abb.k9_squad.step_controls import approval_of, misspelled
        out, earlier = [], set()
        for step in flow:
            if not isinstance(step, dict):
                continue
            for key, meant in misspelled(step):
                out.append((f"flow step {step.get('agent')} has {key}:, did you mean {meant}:?", f"{key}:"))
            if step.get("review_answer") not in (None, "required"):
                out.append((f"flow step {step.get('agent')}: review_answer must be 'required'", "review_answer:"))
            if "approved_by" in step:
                name = approval_of(step)[0]
                if name not in earlier:
                    out.append((f"flow step {step.get('agent')}: approved_by names {name!r}, which is no earlier "
                                "step's result_key", "approved_by:"))
            earlier.add(step.get("result_key", step.get("agent")))
        return out


@InspectionRuleRegistry.register
class AgentYamlRule(BaseInspectionRule):
    rule_id = "K9-YAML-002"
    title = "Agent YAML does not name its squad or routing"
    category = "Squad/Agent YAML"
    severity = Severity.VIOLATION
    description = "An agent does not know which squad uses it or how events are routed (three-layer decoupling)."
    fix = "Remove squad: and routing: from the agent definition; the squad lists its agents."

    def inspect(self, project: SolutionProject) -> List[Finding]:
        out = []
        for d in project.yaml_docs:
            agents = d.data.get("agents") if isinstance(d.data, dict) else None
            if not isinstance(agents, dict) or "squads" in d.data:
                continue
            for aid, a in agents.items():
                if isinstance(a, dict):
                    for bad in ("squad", "routing"):
                        if bad in a:
                            out.append(self.finding(f"agent {aid} has {bad}:", d.rel, _line_of(d, f"{bad}:")))
        return out


@InspectionRuleRegistry.register
class ModelAliasRule(BaseInspectionRule):
    rule_id = "K9-CFG-004"
    title = "Agent model aliases exist in the model catalog"
    category = "Configuration"
    severity = Severity.WARNING
    description = "An agent that names a model alias missing from inference.llm_factory.models falls back to the default model."
    fix = "Add the alias under inference.llm_factory.models (or correct the agent's model:)."

    def inspect(self, project: SolutionProject) -> List[Finding]:
        aliases = set()
        for d in project.config_docs():
            aliases |= set((_get(d.data, "inference", "llm_factory", "models") or {}).keys())
            aliases |= set((_get(d.data, "inference", "model_catalog") or {}).keys()) \
                if isinstance(_get(d.data, "inference", "model_catalog"), dict) else set()
        if not aliases:
            return []
        out = []
        for d in project.yaml_docs:
            agents = d.data.get("agents") if isinstance(d.data, dict) else None
            if isinstance(agents, dict):
                for aid, a in agents.items():
                    m = a.get("model") if isinstance(a, dict) else None
                    if isinstance(m, str) and m not in aliases and ":" not in m:
                        out.append(self.finding(f"agent {aid} uses model alias '{m}' not in the catalog",
                                                d.rel, _line_of(d, f"model: {m}")))
        return out


# A dependency entry: lowercase package name, optional extras and version, then a delimiter
# ("K9-AIF Workbench" in a description is not a dependency).
_SPEC_RE = re.compile(r"""(?:^|["'\s,\[])k9[-_]aif(\[[^\]]*\])?\s*(==|>=|~=|<=|<|>)?\s*([0-9][0-9.]*)?\s*(?=["',;\]\s#]|$)""")


def _dependency_files(project: SolutionProject):
    """Dependency files in the solution, then in parent folders up to the repository root
    (a solution inspected as a subfolder declares its dependencies at the top)."""
    names = ("requirements.txt", "requirements.in", "pyproject.toml", "setup.cfg")
    for name in names:
        for p in sorted(project.find_files(name), key=lambda p: len(p.parts)):
            yield p
    d = project.root
    while d.parent != d and not (d / ".git").exists():
        d = d.parent
        for name in names:
            if (d / name).is_file():
                yield d / name


def declared_framework(project: SolutionProject) -> Optional[Dict[str, Any]]:
    """The k9-aif requirement the solution declares: {op, version, file, line, text}, or None."""
    for p in _dependency_files(project):
        try:
            lines = p.read_text(errors="replace").splitlines()
        except OSError:
            continue
        if p.name == "pyproject.toml" and any(re.match(r'\s*name\s*=\s*["\']k9[-_]aif["\']', l) for l in lines):
            # the solution lives inside the framework's own repository (its examples): it runs that framework
            ver = next((m.group(1) for l in lines for m in [re.match(r'\s*version\s*=\s*["\']([^"\']+)', l)] if m), "")
            return {"op": "bundled", "version": ver, "file": os.path.relpath(p, project.root), "line": 1,
                    "text": f"bundled with k9-aif {ver}".strip()}
        for i, line in enumerate(lines, 1):
            if re.match(r'\s*name\s*=', line):
                continue
            m = _SPEC_RE.search(line)
            if m and not line.lstrip().startswith("#"):
                rel = os.path.relpath(p, project.root)
                text = "k9-aif" + (m.group(1) or "") + (m.group(2) or "") + (m.group(3) or "")
                return {"op": m.group(2) or "", "version": m.group(3) or "", "file": rel, "line": i, "text": text}
    return None


def framework_status(project: SolutionProject, latest: str) -> Dict[str, Any]:
    """What the solution declares versus the latest k9-aif, for the report header."""
    d = declared_framework(project)
    out: Dict[str, Any] = {"latest": latest, "declared": d["text"] if d else None,
                           "file": d["file"] if d else None, "line": d["line"] if d else None}
    if not d:
        out["status"] = "undeclared"
    elif d["op"] == "bundled":
        out["status"] = "bundled"
    elif not d["version"]:
        out["status"] = "unpinned"
    elif latest and latest != "unknown" and older(d["version"], latest):
        out["status"] = "outdated" if d["op"] in ("==", "<", "<=", "~=") else "floor-behind"
    else:
        out["status"] = "current"
    out["version"] = d["version"] if d else None
    return out


@InspectionRuleRegistry.register
class FrameworkLatestRule(BaseInspectionRule):
    rule_id = "K9-DEP-002"
    title = "Runs the latest k9-aif"
    category = "Dependencies"
    severity = Severity.WARNING
    description = ("Framework releases close security gaps (new Shield checks, fixed patterns) and governance "
                   "behaviour. A solution pinned below the latest release does not get them; a >= floor below the "
                   "latest lets an old environment keep running an old framework.")
    fix = "Update the requirement to the latest k9-aif (e.g. k9-aif>=<latest>), rebuild and re-run the tests."

    def inspect(self, project: SolutionProject) -> List[Finding]:
        latest = self.config.get("latest_version") or latest_release()
        st = framework_status(project, latest)
        if st["status"] == "outdated":
            return [self.finding(f"pins k9-aif {st['declared']} — latest is {latest}", st["file"], st["line"],
                                 st["declared"], fix=self.fix.replace("<latest>", latest))]
        if st["status"] == "floor-behind":
            return [self.finding(f"requires {st['declared']} — latest is {latest}; raise the floor",
                                 st["file"], st["line"], st["declared"], severity=Severity.RECOMMENDATION,
                                 fix=self.fix.replace("<latest>", latest))]
        return []


_LATEST_CACHE: Dict[str, str] = {}


def latest_release() -> str:
    """The latest k9-aif on PyPI (1.18.7), so a stale install does not call itself current. Falls back to the
    installed version offline, or when K9_INSPECT_OFFLINE is set (tests, air-gapped hosts)."""
    if "v" in _LATEST_CACHE:
        return _LATEST_CACHE["v"]
    found = ""
    if not os.environ.get("K9_INSPECT_OFFLINE"):
        try:
            import json
            import urllib.request
            with urllib.request.urlopen("https://pypi.org/pypi/k9-aif/json", timeout=3) as resp:
                found = str(json.load(resp)["info"]["version"])
        except Exception:
            found = ""
    _LATEST_CACHE["v"] = found or _installed_version()
    return _LATEST_CACHE["v"]


def _installed_version() -> str:
    try:
        from importlib.metadata import version
        return version("k9-aif")
    except Exception:
        return ""


@InspectionRuleRegistry.register
class GuardianFailOpenRule(BaseInspectionRule):
    rule_id = "K9-GOV-010"
    title = "Guardian fails closed"
    category = "Governance"
    severity = Severity.WARNING
    description = ("on_unavailable: fail_open lets every request through while Granite Guardian is down or slow, "
                   "silently; fail_closed (the default) blocks and reports it.")
    fix = "Set governance.guardian.on_unavailable: fail_closed (or remove the key)."

    def inspect(self, project: SolutionProject) -> List[Finding]:
        out = []
        for d in project.config_docs():
            if str(_get(d.data, "governance", "guardian", "on_unavailable") or "").lower() == "fail_open":
                out.append(self.finding("Guardian is fail_open", d.rel, _line_of(d, "on_unavailable")))
        return out


@InspectionRuleRegistry.register
class ZeroTrustRule(BaseInspectionRule):
    rule_id = "K9-GOV-011"
    title = "Zero Trust enabled with signed identity"
    category = "Zero Trust"
    severity = Severity.RECOMMENDATION
    description = ("Zero Trust at the orchestrator adds identity, role-based authorization, data-loss masking and "
                   "risk scoring. It is off unless enable_zero_trust is set; with payload identity (the 1.x default) "
                   "a caller can claim any role, so signed identity is needed for it to mean anything.")
    fix = "Set enable_zero_trust: true and security.identity.mode: signed (K9_IDENTITY_SECRET in .env)."

    def inspect(self, project: SolutionProject) -> List[Finding]:
        configs = project.config_docs()
        on = any(config_flag(d.data.get("enable_zero_trust")) is True for d in configs) or \
            any("enable_zero_trust=True" in m.source.replace(" ", "") for m in project.code_modules())
        if not on:
            return [self.finding("Zero Trust is not enabled (enable_zero_trust)")]
        signed = any(str(_get(d.data, "security", "identity", "mode") or "").lower() == "signed" for d in configs)
        if not signed:
            return [self.finding("Zero Trust is on but identity is self-declared in the payload",
                                 severity=Severity.WARNING)]
        return []


@InspectionRuleRegistry.register
class FrameworkVersionRule(BaseInspectionRule):
    rule_id = "K9-DEP-001"
    title = "Depends on k9-aif with governance by construction"
    category = "Dependencies"
    severity = Severity.WARNING
    description = ("Governance by construction (every agent and model call governed) needs k9-aif >= 1.15. "
                   "An older pin, or no declared dependency, leaves agents ungoverned unless each calls governance itself.")
    fix = "Declare k9-aif>=1.15 in requirements.txt or pyproject.toml."

    def inspect(self, project: SolutionProject) -> List[Finding]:
        d = declared_framework(project)
        if not d:
            return [self.finding("no k9-aif dependency declared", severity=Severity.RECOMMENDATION)]
        if d["op"] in ("==", "<=", "<", "~=") and d["version"] and older(d["version"], "1.15"):
            return [self.finding(f"pins k9-aif {d['op']}{d['version']} (before governance by construction)",
                                 d["file"], d["line"], d["text"])]
        return []


def older(v: str, ref: str) -> bool:
    def t(x):                      # "1.15" == "1.15.0": pad to three parts
        parts = [int(p) for p in re.findall(r"\d+", x)[:3]]
        return tuple(parts + [0] * (3 - len(parts)))
    return t(v) < t(ref)


def _git_tracked(root) -> Optional[set]:
    try:
        out = subprocess.run(["git", "-C", str(root), "ls-files"], capture_output=True, text=True, timeout=20)
        return set(out.stdout.splitlines()) if out.returncode == 0 else None
    except Exception:
        return None


def _gitignore_mentions(project: SolutionProject, name: str) -> bool:
    for p in project.other_files:
        if p.name == ".gitignore":
            lines = [l.strip() for l in p.read_text(errors="replace").splitlines()]
            if any(l in (name, "/" + name, ".env*", ".env.*", "*.env") for l in lines):
                return True
    return False


@InspectionRuleRegistry.register
class OutboundPrivateNetworkRule(BaseInspectionRule):
    rule_id = "K9-NET-001"
    title = "API adapters keep agents off internal hosts"
    category = "Network"
    severity = Severity.WARNING
    description = ("Since 1.18.5 the API adapters refuse cloud metadata endpoints always, and internal addresses "
                   "for a URL the agent chose. allow_private_networks: true turns the second protection off for "
                   "that adapter: an agent, or text injected into it, can then reach internal services.")
    fix = ("Remove allow_private_networks and list the internal hosts the adapter may call under allowed_hosts, "
           "or write the host into the adapter's configured url.")

    def inspect(self, project: SolutionProject) -> List[Finding]:
        out = []
        for d in project.yaml_docs:
            for path, value in _walk(d.data):
                if path.split(".")[-1] == "allow_private_networks" and config_flag(value) is True:
                    out.append(self.finding(f"{path} is true", d.rel, _line_of(d, "allow_private_networks")))
        pat = re.compile(r"""["']allow_private_networks["']\s*:\s*True""")
        for m in project.code_modules():
            for i, line in enumerate(m.source.splitlines(), 1):
                if pat.search(line):
                    out.append(self.finding("adapter config sets allow_private_networks: True", m.rel, i))
        return out


@InspectionRuleRegistry.register
class ModelDigestPinRule(BaseInspectionRule):
    rule_id = "K9-SUP-001"
    title = "Locally served models are pinned by digest"
    category = "Supply chain"
    severity = Severity.RECOMMENDATION
    description = ("Ollama loads a model by tag, and a re-pull, a mirror or access to the host can put different "
                   "weights behind the same tag. Since 1.18.6 a model alias may pin its digest; the provider then "
                   "refuses every call if the weights change.")
    fix = ("Run `ollama list`, take the full digest from GET $OLLAMA_BASE_URL/api/tags, and add "
           "digest: sha256:<digest> under each model alias in inference.llm_factory.models.")

    def inspect(self, project: SolutionProject) -> List[Finding]:
        out = []
        for d in project.config_docs():
            fcfg = _get(d.data, "inference", "llm_factory") or {}
            if not isinstance(fcfg, dict):
                continue
            if str(fcfg.get("backend") or fcfg.get("provider") or "ollama").lower() != "ollama":
                continue
            models = fcfg.get("models") or {}
            unpinned = [a for a, m in models.items() if not (isinstance(m, dict) and m.get("digest"))]
            if unpinned:
                out.append(self.finding(f"model aliases without a pinned digest: {', '.join(sorted(map(str, unpinned)))}",
                                        d.rel, _line_of(d, "models:")))
        return out



class _DuplicateKeyLoader(yaml.SafeLoader):
    """SafeLoader that records every mapping key given twice (YAML keeps the last one silently)."""

    def construct_mapping(self, node, deep=False):
        seen: Dict[Any, int] = {}
        for key_node, _ in node.value:
            try:
                key = self.construct_object(key_node, deep=True)
                hash(key)
            except Exception:
                continue
            line = key_node.start_mark.line + 1
            if key in seen:
                self.duplicates.append((key, seen[key], line))
            else:
                seen[key] = line
        return super().construct_mapping(node, deep=deep)


@InspectionRuleRegistry.register
class DuplicateYamlKeyRule(BaseInspectionRule):
    rule_id = "K9-CFG-005"
    title = "No duplicate keys in YAML"
    category = "Configuration"
    severity = Severity.VIOLATION
    description = ("A key given twice in one mapping is not an error to the YAML loader: the last one wins and the "
                   "first block is dropped without a word. In a config.yaml that silently discards settings "
                   "(models, governance checks, agents) the author believes are in force.")
    fix = "Merge the two blocks under one key; keep each setting once."

    def inspect(self, project: SolutionProject) -> List[Finding]:
        out = []
        for d in project.yaml_docs:
            if d.error or not d.text:
                continue
            loader = _DuplicateKeyLoader(d.text)
            loader.duplicates = []
            try:
                while loader.check_data():
                    loader.get_data()
            except yaml.YAMLError:
                continue
            finally:
                loader.dispose()
            for key, first, again in loader.duplicates:
                out.append(self.finding(f"key '{key}' appears twice in one mapping (lines {first} and {again}); "
                                        f"the block at line {first} is ignored", d.rel, again,
                                        d.text.splitlines()[again - 1].strip() if again <= len(d.text.splitlines()) else ""))
        return out


def _messaging_on(value: Any) -> bool:
    """router.messaging as BaseRouter.messaging_enabled() reads it: default on; off/false/no/0/direct is off."""
    if value is None:
        return True
    if isinstance(value, str):
        return value.strip().lower() not in ("off", "false", "no", "0", "direct")
    return bool(value)


@InspectionRuleRegistry.register
class RouterTopicsRule(BaseInspectionRule):
    rule_id = "K9-RTR-001"
    title = "With router messaging on, every route has a topic"
    category = "Routing"
    severity = Severity.VIOLATION
    description = ("With router.messaging on (the default), the Router publishes each event to its route's topic: "
                   "the route's topic in the router: block (router.yaml), else routing.table in config.yaml. A "
                   "declared route with neither cannot be delivered; K9EventRouter refuses to start (1.39.0). This "
                   "rule finds it in the YAML, before the application runs.")
    fix = ("Give the route a topic (docs.find: {orchestrator: FindOrchestrator, topic: docs.find.in}) or add it to "
           "routing.table; or set router.messaging: off when the Router and its orchestrators run in one process.")

    def _router_file(self, project: SolutionProject, doc: YamlDoc, name: str) -> Optional[Path]:
        for base in (project.root, doc.path.parent, doc.path.parent.parent):
            p = (base / name).resolve()
            if p.is_file():
                return p
        return None

    def inspect(self, project: SolutionProject) -> List[Finding]:
        out: List[Finding] = []
        for doc in project.config_docs():
            block = doc.data.get("router")
            if not isinstance(block, dict):
                continue
            settings, where, text = dict(block), doc.rel, doc.text
            if block.get("file"):
                path = self._router_file(project, doc, str(block["file"]))
                if path is None:
                    out.append(self.finding(f"router.file {block['file']!r} not found; the Router refuses to start",
                                            doc.rel, _line_of(doc, "file:"),
                                            fix="Point router.file at the routes file, relative to the app folder."))
                    continue
                text = path.read_text(errors="replace")
                data = yaml.safe_load(text) or {}
                settings.update(data.get("router", data) if isinstance(data, dict) else {})
                where = project.rel(path) if path.is_relative_to(project.root) else str(path)
            if not _messaging_on(settings.get("messaging")):
                continue
            table = _get(doc.data, "routing", "table") or {}
            missing = []
            for event_type, entry in (settings.get("routes") or {}).items():
                if not (isinstance(entry, dict) and entry.get("topic")) and not table.get(event_type):
                    missing.append(event_type)
            default = settings.get("default")
            if default is not None and not (isinstance(default, dict) and default.get("topic")):
                missing.append("default")
            for name in missing:
                line = next((i for i, ln in enumerate(text.splitlines(), 1) if ln.strip().startswith(f"{name}:")), 0)
                out.append(self.finding(f"router.messaging is on but route {name!r} names no topic "
                                        "(router: block or routing.table)", where, line))
        return out
