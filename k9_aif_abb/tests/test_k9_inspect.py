# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Ravi Natarajan
# K9-AIF Framework
"""k9_inspect: each rule finds its violation in a small solution and passes a clean one."""

import textwrap

from k9_aif_abb.k9_inspect import InspectionRuleRegistry, K9Inspector, Severity


def write(root, rel, text):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(textwrap.dedent(text))


CLEAN_CONFIG = """
enable_zero_trust: true
inference:
  llm_factory:
    models:
      fast: {provider: ollama, model: qwen3.8:27b, digest: "sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}
governance:
  guardian: {enabled: true}
security:
  identity: {mode: signed}
  shield:
    enabled: true
    ingress: {checks: [InputSizeCheck, PromptInjectionCheck, PIIBoundaryCheck]}
    egress: {checks: [PIIBoundaryCheck, OutboundLinkCheck]}
"""

from k9_aif_abb.k9_inspect.rules.config_rules import _installed_version

CLEAN_AGENT = """
from k9_aif_abb.k9_core.agent.base_agent import BaseAgent
from k9_aif_abb.k9_utils.llm_invoke import llm_invoke
from k9_aif_abb.k9_inference.models.inference_request import InferenceRequest

class SummaryAgent(BaseAgent):
    def execute(self, payload):
        resp = llm_invoke(self.config, InferenceRequest(prompt="x", task_type="summarization"))
        return {"output": resp.output}
"""


def clean(tmp_path):
    write(tmp_path, "config/config.yaml", CLEAN_CONFIG)
    write(tmp_path, "agents/summary_agent.py", CLEAN_AGENT)
    write(tmp_path, "squads/s.yaml", "squads:\n  s1:\n    agents: [SummaryAgent]\n    flow:\n      - {agent: SummaryAgent}\n")
    # The floor tracks the release under test, or K9-DEP-002 recommends raising it.
    write(tmp_path, "requirements.txt", f"k9-aif>={_installed_version()}\n")
    return tmp_path


def ids(report):
    return {f.rule_id for f in report.findings}


def test_clean_solution_is_compliant(tmp_path):
    r = K9Inspector().inspect(clean(tmp_path))
    assert r.verdict == "COMPLIANT", r.to_markdown()
    assert r.score == 100


def test_direct_model_access_in_agent_is_critical(tmp_path):
    clean(tmp_path)
    write(tmp_path, "agents/bad_agent.py", """
        import openai
        from k9_aif_abb.k9_core.agent.base_agent import BaseAgent
        class BadAgent(BaseAgent):
            def execute(self, payload):
                return {"output": openai.chat.completions.create(model="x", messages=[])}
    """)
    r = K9Inspector().inspect(tmp_path)
    f = [f for f in r.findings if f.rule_id == "K9-LLM-001"]
    assert f and f[0].severity == Severity.CRITICAL and r.verdict == "NON-COMPLIANT"


def test_agent_not_extending_abb_and_kafka_and_decoupling(tmp_path):
    clean(tmp_path)
    write(tmp_path, "agents/rogue_agent.py", """
        class RogueAgent:
            def execute(self, payload):
                return {}
    """)
    write(tmp_path, "agents/pub_agent.py", """
        from kafka import KafkaProducer
        from k9_aif_abb.k9_core.agent.base_agent import BaseAgent
        class PubAgent(BaseAgent):
            def execute(self, payload):
                return {}
    """)
    write(tmp_path, "orchestrators/o.py", """
        from k9_aif_abb.k9_core.orchestration.base_orchestrator import BaseOrchestrator
        from agents.summary_agent import SummaryAgent
        class MyOrchestrator(BaseOrchestrator):
            pass
    """)
    r = K9Inspector().inspect(tmp_path)
    assert {"K9-CON-001", "K9-KAF-001", "K9-DEC-001"} <= ids(r)


def test_agent_given_a_message_bus_is_a_kafka_ownership_violation(tmp_path):
    """1.21: the rule also catches an orchestrator handing an agent a bus, so
    BaseAgent.notify_monitor() can only reach the monitor and log."""
    clean(tmp_path)
    write(tmp_path, "orchestrators/o.py", """
        from k9_aif_abb.k9_core.orchestration.base_orchestrator import BaseOrchestrator
        class MyOrchestrator(BaseOrchestrator):
            def execute_flow(self, payload):
                agent = create_agent(self.config, "RetrieverAgent", message_bus=self.message_bus)
                return agent.execute(payload)
    """)
    r = K9Inspector().inspect(tmp_path)
    f = [f for f in r.findings if f.rule_id == "K9-KAF-001"]
    assert f and "message_bus" in f[0].message


def test_governance_config_rules(tmp_path):
    clean(tmp_path)
    write(tmp_path, "config/config.yaml", """
        inference: {llm_factory: {models: {fast: {model: m}}}}
        security:
          shield: {enabled: true, ingress: {checks: []}, egress: {checks: []}}
        postgres: {password: Sup3rSecret!}
    """)
    r = K9Inspector().inspect(tmp_path)
    assert {"K9-GOV-002", "K9-GOV-004", "K9-CFG-002"} <= ids(r)
    write(tmp_path, "config/config.yaml", "inference: {llm_factory: {models: {}}}\n")
    assert "K9-GOV-001" in ids(K9Inspector().inspect(tmp_path))


def test_agent_definition_is_not_an_application_config(tmp_path):
    # An agent YAML carries its own governance: {pre_process, post_process}; it is not the app's
    # config, so it must not decide whether Shield is enabled (examples/myapp/agents/yaml/zx.yaml).
    write(tmp_path, "agents/summary_agent.py", CLEAN_AGENT)
    write(tmp_path, "agents/yaml/summary.yaml", """
        name: SummaryAgent
        class: SummaryAgent
        role: Summarizes text
        governance: {pre_process: true, post_process: false}
    """)
    r = K9Inspector().inspect(tmp_path)
    gov = [f for f in r.findings if f.rule_id == "K9-GOV-001"]
    assert gov and all(f.severity == Severity.WARNING for f in gov)     # "no application config", not a violation


def test_yaml_hygiene_and_ip(tmp_path):
    clean(tmp_path)
    write(tmp_path, "squads/bad.yaml", "squads:\n  s2:\n    orchestrator: X\n    agents: [A]\n    flow: [A, {agent: B}]\n")
    write(tmp_path, "agents/a.yaml", "agents:\n  A: {squad: s2, model: missing_alias}\n")
    write(tmp_path, "agents/net.py", 'URL = "http://192.168.1.50:11434"\n')
    write(tmp_path, "Containerfile", "ENV K9_ENV=development\n")
    write(tmp_path, "requirements.txt", "k9-aif==1.12.10\n")
    r = K9Inspector().inspect(tmp_path)
    assert {"K9-YAML-001", "K9-YAML-002", "K9-CFG-004", "K9-CFG-001", "K9-GOV-005", "K9-DEP-001"} <= ids(r)


def test_inspector_never_executes_code(tmp_path):
    clean(tmp_path)
    marker = tmp_path / "executed.txt"
    write(tmp_path, "agents/boom.py", f'open(r"{marker}", "w").write("x")\nraise SystemExit(1)\n')
    K9Inspector().inspect(tmp_path)
    assert not marker.exists()


def test_custom_rule_registers(tmp_path):
    from k9_aif_abb.k9_inspect import BaseInspectionRule

    class Always(BaseInspectionRule):
        rule_id, title, category = "ORG-001", "org rule", "Org"
        def inspect(self, project):
            return [self.finding("org finding")]

    InspectionRuleRegistry.register(Always)
    try:
        assert "ORG-001" in ids(K9Inspector().inspect(clean(tmp_path)))
    finally:
        InspectionRuleRegistry.unregister("ORG-001")


def test_reports_render(tmp_path):
    r = K9Inspector().inspect(clean(tmp_path))
    assert "# K9-AIF Compliance Report" in r.to_markdown()
    assert '"verdict"' in r.to_json()


def test_governance_switched_off_is_reported(tmp_path):
    clean(tmp_path)
    write(tmp_path, "config/config.yaml", CLEAN_CONFIG.replace("enabled: true\n    ingress", "enabled: false\n    ingress")
          .replace("guardian: {enabled: true}", "guardian: {enabled: false, on_unavailable: fail_open}"))
    write(tmp_path, "agents/optout_agent.py", """
        from k9_aif_abb.k9_core.agent.base_agent import BaseAgent
        class OptOutAgent(BaseAgent):
            _governs_own_execute = True
            def execute(self, payload):
                return {}
    """)
    r = K9Inspector().inspect(tmp_path)
    msgs = {f.rule_id: f.message for f in r.findings}
    assert "explicitly disabled" in msgs["K9-GOV-001"]
    assert "explicitly disabled" in msgs["K9-GOV-004"]
    assert {"K9-GOV-007", "K9-GOV-010"} <= set(msgs)
    assert [f for f in r.findings if f.rule_id == "K9-GOV-007"][0].severity == Severity.CRITICAL


def test_framework_version_reported(tmp_path):
    clean(tmp_path)
    write(tmp_path, "pyproject.toml", 'description = "K9-AIF app"\ndependencies = ["k9-aif==1.14.1", "fastapi"]\n')
    write(tmp_path, "requirements.txt", "fastapi\n")
    r = K9Inspector(config={"latest_version": "1.15.0"}).inspect(tmp_path)
    assert r.framework["status"] == "outdated" and r.framework["version"] == "1.14.1"
    assert "K9-DEP-002" in ids(r) and "latest k9-aif 1.15.0" in r.to_markdown()


def test_shield_lists_must_hold_the_essential_checks(tmp_path):
    clean(tmp_path)
    write(tmp_path, "config/config.yaml", CLEAN_CONFIG.replace("InputSizeCheck, PromptInjectionCheck, PIIBoundaryCheck",
                                                               "InputSizeCheck"))
    found = [f for f in K9Inspector().inspect(tmp_path).findings if f.rule_id == "K9-GOV-002"]
    assert len(found) == 1 and "PromptInjectionCheck" in found[0].message


def test_shield_entries_with_class_and_module_and_a_shield_file_are_read(tmp_path):
    """1.52.0: an entry may be a mapping (an application's own check), and the block may live in
    security.shield.file; the rule reads both, and a named file missing from the project is a finding."""
    clean(tmp_path)
    own = "{name: FieldAnomalyCheck, class: FieldAnomalyCheck, module: app.checks}"
    write(tmp_path, "config/config.yaml", CLEAN_CONFIG.replace(
        "[InputSizeCheck, PromptInjectionCheck, PIIBoundaryCheck]",
        "[InputSizeCheck, {name: PromptInjectionCheck}, " + own + "]"))
    assert not [f for f in K9Inspector().inspect(tmp_path).findings if f.rule_id == "K9-GOV-002"]

    shield_block = ("    enabled: true\n    ingress: {checks: [InputSizeCheck, PromptInjectionCheck, PIIBoundaryCheck]}\n"
                    "    egress: {checks: [PIIBoundaryCheck, OutboundLinkCheck]}\n")
    write(tmp_path, "config/config.yaml", CLEAN_CONFIG.replace(shield_block,
                                                               "    enabled: true\n    file: config/shield.yaml\n"))
    found = [f for f in K9Inspector().inspect(tmp_path).findings if f.rule_id == "K9-GOV-002"]
    assert len(found) == 1 and "not in the project" in found[0].message

    write(tmp_path, "config/shield.yaml", "shield:\n  ingress: {checks: [InputSizeCheck]}\n"
                                          "  egress: {checks: [PIIBoundaryCheck]}\n")
    found = [f for f in K9Inspector().inspect(tmp_path).findings if f.rule_id == "K9-GOV-002"]
    assert len(found) == 1 and "PromptInjectionCheck" in found[0].message


def test_each_named_shield_chain_is_held_to_the_rule(tmp_path):
    clean(tmp_path)
    write(tmp_path, "config/config.yaml", CLEAN_CONFIG.replace(
        "    egress: {checks: [PIIBoundaryCheck, OutboundLinkCheck]}\n",
        "    egress: {checks: [PIIBoundaryCheck, OutboundLinkCheck]}\n"
        "    chains:\n      router: {ingress: {checks: [InputSizeCheck]}}\n"
        "      orchestrator: {egress: {checks: [PIIBoundaryCheck]}}\n"))
    found = [f.message for f in K9Inspector().inspect(tmp_path).findings if f.rule_id == "K9-GOV-002"]
    assert found == ["security.shield.chains.router.ingress does not run PromptInjectionCheck"]


def test_private_network_opt_out_and_unpinned_models_are_reported(tmp_path):
    clean(tmp_path)
    write(tmp_path, "config/adapters.yaml", "erp:\n  type: http\n  allow_private_networks: true\n")
    write(tmp_path, "adapters/erp.py", 'CFG = {"url": "http://x/{id}", "allow_private_networks": True}\n')
    write(tmp_path, "config/config.yaml", CLEAN_CONFIG.replace(', digest: "sha256:' + "a" * 64 + '"', ""))
    r = K9Inspector().inspect(tmp_path)
    net = [f for f in r.findings if f.rule_id == "K9-NET-001"]
    assert len(net) == 2 and {f.file for f in net} == {"config/adapters.yaml", "adapters/erp.py"}
    sup = [f for f in r.findings if f.rule_id == "K9-SUP-001"]
    assert len(sup) == 1 and "fast" in sup[0].message


def test_latest_release_is_cached_and_offline_falls_back(monkeypatch):
    from k9_aif_abb.k9_inspect.rules import config_rules
    monkeypatch.setattr(config_rules, "_LATEST_CACHE", {})
    monkeypatch.setenv("K9_INSPECT_OFFLINE", "1")
    assert config_rules.latest_release() == config_rules._installed_version()



# ── K9-LLM-002: model-call failures travel up (1.19.0) ──────────────────

def _llm_agent(body):
    return ("from k9_aif_abb.k9_core.agent.base_agent import BaseAgent\n"
            "from k9_aif_abb.k9_utils.llm_invoke import llm_invoke\n"
            "from k9_aif_abb.k9_inference.models.inference_request import InferenceRequest\n"
            "class FlowAgent(BaseAgent):\n    def execute(self, payload):\n" + body)


def test_stand_in_result_after_model_failure_is_reported(tmp_path):
    clean(tmp_path)
    write(tmp_path, "agents/flow_agent.py", _llm_agent(
        "        try:\n"
        "            resp = llm_invoke(self.config, InferenceRequest(prompt='x', task_type='summarization'))\n"
        "        except RuntimeError as exc:\n"
        "            return {'output': f'[WARN] {exc}'}\n"
        "        return {'output': resp.output}\n"))
    f = [f for f in K9Inspector().inspect(tmp_path).findings if f.rule_id == "K9-LLM-002"]
    assert len(f) == 1 and "carries on" in f[0].message


def test_unguarded_or_reraised_model_call_is_fine(tmp_path):
    clean(tmp_path)
    write(tmp_path, "agents/flow_agent.py", _llm_agent(
        "        try:\n"
        "            resp = llm_invoke(self.config, InferenceRequest(prompt='x', task_type='summarization'))\n"
        "        except RuntimeError as exc:\n"
        "            raise RuntimeError(f'summary failed for {payload.get(\"id\")}') from exc\n"
        "        return {'output': resp.output}\n"))
    assert "K9-LLM-002" not in ids(K9Inspector().inspect(tmp_path))


def test_agent_reaching_the_network_or_a_process_itself_bypasses_the_tool_gate(tmp_path):
    clean(tmp_path)
    write(tmp_path, "agents/pay_agent.py", """
        import requests
        import subprocess
        from k9_aif_abb.k9_core.agent.base_agent import BaseAgent
        from k9_aif_abb.k9_core.tools.tool_gate_context import framework_tool_call
        class PayAgent(BaseAgent):
            def execute(self, payload):
                with framework_tool_call():
                    requests.post("https://bank.example/pay", json=payload)
                return {"output": "paid"}
    """)
    r = K9Inspector().inspect(tmp_path)
    msgs = [f.message for f in r.findings if f.rule_id == "K9-TOOL-001"]
    assert any("imports requests" in m for m in msgs)
    assert any("imports subprocess" in m for m in msgs)
    assert any("framework_tool_call" in m for m in msgs)
    assert all(f.severity == Severity.VIOLATION for f in r.findings if f.rule_id == "K9-TOOL-001")


def test_agent_using_a_connector_passes_the_tool_gate_rule(tmp_path):
    clean(tmp_path)
    write(tmp_path, "agents/lookup_agent.py", """
        from k9_aif_abb.k9_core.agent.base_agent import BaseAgent
        from k9_aif_abb.k9_factories.mcp_client_connection_factory import MCPClientConnectionFactory
        class LookupAgent(BaseAgent):
            def execute(self, payload):
                tools = MCPClientConnectionFactory.get("streamable_http", config={})
                return {"output": tools}
    """)
    r = K9Inspector().inspect(tmp_path)
    assert "K9-TOOL-001" not in ids(r)


# ── 1.31.0: duplicate YAML keys, async agents not awaited ─────────────────────
def test_duplicate_yaml_key_is_reported(tmp_path):
    clean(tmp_path)
    write(tmp_path, "config/extra.yaml", "agents:\n  a: {model: general}\nlogging: {level: INFO}\nagents:\n  b: x\n")
    r = K9Inspector().inspect(tmp_path)
    found = [f for f in r.findings if f.rule_id == "K9-CFG-005"]
    assert len(found) == 1 and found[0].line == 4 and "lines 1 and 4" in found[0].message


def test_same_key_in_different_mappings_is_fine(tmp_path):
    clean(tmp_path)
    write(tmp_path, "config/extra.yaml", "a: {model: x}\nb: {model: y}\n")
    assert "K9-CFG-005" not in ids(K9Inspector().inspect(tmp_path))


ASYNC_AGENT = """
from k9_aif_abb.k9_core.agent.base_agent import BaseAgent
class LookupAgent(BaseAgent):
    async def execute(self, payload):
        return {"output": "x"}
"""


def test_async_agent_called_without_await_is_reported(tmp_path):
    clean(tmp_path)
    write(tmp_path, "agents/lookup_agent.py", ASYNC_AGENT)
    write(tmp_path, "services/svc.py", """
        from .resolver import create_agent
        def handle(config, q):
            agent = create_agent(config, "LookupAgent")
            return agent.execute({"q": q}).get("output")
    """)
    r = K9Inspector().inspect(tmp_path)
    found = [f for f in r.findings if f.rule_id == "K9-ASY-001"]
    assert len(found) == 1 and found[0].file == "services/svc.py" and found[0].line == 5


def test_async_agent_awaited_or_bridged_is_fine(tmp_path):
    clean(tmp_path)
    write(tmp_path, "agents/lookup_agent.py", ASYNC_AGENT)
    write(tmp_path, "services/svc.py", """
        from k9_aif_abb.k9_utils.async_bridge import run_sync
        from agents.lookup_agent import LookupAgent
        class Svc:
            def __init__(self):
                self.agent = LookupAgent({})
            async def a(self, q):
                return await self.agent.execute({"q": q})
            def b(self, q):
                return run_sync(self.agent.execute({"q": q}))
    """)
    assert "K9-ASY-001" not in ids(K9Inspector().inspect(tmp_path))


# ── 1.31.1: an orchestrator that records the failure is not "carrying on" ─────
ORCH_WITH_MODEL_CALL = """
from k9_aif_abb.k9_core.orchestration.base_orchestrator import BaseOrchestrator
from k9_aif_abb.k9_utils.llm_invoke import llm_invoke
from k9_aif_abb.k9_inference.models.inference_request import InferenceRequest
class O(BaseOrchestrator):
    def execute_flow(self, payload):
        try:
            r = llm_invoke(self.config, InferenceRequest(prompt="x", task_type="chat"))
        except Exception as e:
            {handler}
        return {{"reply": "ok"}}
"""


def test_orchestrator_recording_the_failure_passes_llm_002(tmp_path):
    clean(tmp_path)
    write(tmp_path, "orchestrators/o.py", ORCH_WITH_MODEL_CALL.format(
        handler='self.publish_status("error", {"error": str(e)}); return {"status": "error"}'))
    assert "K9-LLM-002" not in ids(K9Inspector().inspect(tmp_path))


def test_orchestrator_swallowing_the_failure_is_still_reported(tmp_path):
    clean(tmp_path)
    write(tmp_path, "orchestrators/o.py", ORCH_WITH_MODEL_CALL.format(handler='self.logger.warning(str(e))'))
    assert "K9-LLM-002" in ids(K9Inspector().inspect(tmp_path))


def test_agent_publishing_status_is_still_reported(tmp_path):
    """Only an orchestrator records failures; an agent must re-raise."""
    clean(tmp_path)
    write(tmp_path, "agents/a.py", """
        from k9_aif_abb.k9_core.agent.base_agent import BaseAgent
        from k9_aif_abb.k9_utils.llm_invoke import llm_invoke
        from k9_aif_abb.k9_inference.models.inference_request import InferenceRequest
        class A(BaseAgent):
            def execute(self, payload):
                try:
                    return {"output": llm_invoke(self.config, InferenceRequest(prompt="x", task_type="chat")).output}
                except Exception as e:
                    self.publish_status("error", {})
                    return {"output": ""}
    """)
    assert "K9-LLM-002" in ids(K9Inspector().inspect(tmp_path))


def _rtr(tmp_path):
    return [f for f in K9Inspector().inspect(tmp_path).findings if f.rule_id == "K9-RTR-001"]


def test_router_messaging_on_route_without_a_topic_is_reported(tmp_path):
    clean(tmp_path)
    write(tmp_path, "config/config.yaml", CLEAN_CONFIG + "router: {file: config/router.yaml}\n")
    write(tmp_path, "config/router.yaml", """
        router:
          messaging: on
          routes:
            docs.find: FindOrchestrator
            docs.index: {orchestrator: IndexOrchestrator, topic: docs.index.in}
    """)
    found = _rtr(tmp_path)
    assert len(found) == 1 and "docs.find" in found[0].message and found[0].file == "config/router.yaml"
    assert found[0].line == 5


def test_router_topics_from_routing_table_or_messaging_off_pass(tmp_path):
    clean(tmp_path)
    write(tmp_path, "config/config.yaml", CLEAN_CONFIG +
          "routing: {table: {docs.find: docs.find.in}}\nrouter: {messaging: on, routes: {docs.find: Find}}\n")
    assert _rtr(tmp_path) == []
    write(tmp_path, "config/config.yaml", CLEAN_CONFIG + "router: {messaging: off, routes: {docs.find: Find}}\n")
    assert _rtr(tmp_path) == []


def test_router_file_missing_is_reported(tmp_path):
    clean(tmp_path)
    write(tmp_path, "config/config.yaml", CLEAN_CONFIG + "router: {file: config/nope.yaml}\n")
    assert "not found" in _rtr(tmp_path)[0].message


def test_review_and_approval_mistakes_in_a_flow_are_found(tmp_path):
    """1.53.0: a misspelled control is a control that is off; the inspector finds it before the squad refuses to run."""
    clean(tmp_path)
    good = ("squads:\n  s2:\n    agents: [A, R, P]\n    flow:\n      - {agent: A, review_answer: required}\n"
            "      - {agent: R, result_key: rules}\n      - {agent: P, approved_by: rules}\n")
    write(tmp_path, "squads/s2.yaml", good)
    yaml_001 = lambda: [f.message for f in K9Inspector().inspect(tmp_path).findings if f.rule_id == "K9-YAML-001"]  # noqa: E731
    assert yaml_001() == []
    for bad, says in ((good.replace("approved_by", "aproved_by"), "did you mean approved_by"),
                      (good.replace("approved_by: rules", "approved_by: R"), "no earlier step"),
                      (good.replace("review_answer: required", "review_answer: yes"), "must be 'required'")):
        write(tmp_path, "squads/s2.yaml", bad)
        assert any(says in m for m in yaml_001()), bad
