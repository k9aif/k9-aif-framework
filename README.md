# K9-AIF — K9 Agentic Integration Framework

K9-AIF is an open-source, architecture-first Python framework for governed, enterprise multi-agent AI systems.
It gives every request one path (Router → Orchestrator → Squad → Agent) and puts a policy check before every action.

[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.22074053.svg)](https://doi.org/10.5281/zenodo.22074053)
[![PyPI](https://img.shields.io/pypi/v/k9-aif)](https://pypi.org/project/k9-aif/)

[![K9-AIF Architecture](https://raw.githubusercontent.com/k9aif/k9-aif-framework/main/docs/diagrams/k9-aif-architecture.png)](https://github.com/k9aif/k9-aif-framework/blob/main/docs/diagrams/k9-aif-architecture.png)

## The idea

- **One path for every request.** Router → Orchestrator → Squad → Agent; each layer knows only the one below it.
- **ABB and SBB.** The framework supplies Architecture Building Blocks (contracts and out-of-the-box
  implementations); your application supplies Solution Building Blocks (agents, squads in YAML, business rules).
- **Governance by construction.** Every agent's input and output pass the configured checks (k9x Shield, Granite
  Guardian) without the agent doing anything; Zero Trust, a tool-call gate, human review (K9X HIL) and acting for
  the caller are opt-in.
- **One way to call a model.** Agents call `llm_invoke()`; the K9 Model Router picks the model (Ollama, OpenAI,
  Azure OpenAI, watsonx, any OpenAI-compatible endpoint) from config.
- **Bring existing agents.** CrewAI crews, LangGraph graphs, Claude Agent SDK and OpenAI Agents SDK agents run under
  K9-AIF governance through orchestrator adapters.

## What's new in 1.52

**Shield's checks are written in YAML, and an application adds its own with one line.** The framework's 18 checks
are listed in `k9_security/vulnerability/checks.yaml`, and `ShieldCheckFactory` builds every chain from YAML, the way
K9X Filters builds filters: a gate's entry is a check's name, or `name`, `class` and `module` with the check's own
settings, for a check of your own; `ShieldCheckFactory.register()` does the same from code. Each place that runs
checks can have its own named chain (`security.shield.chains.router`, `...orchestrator`), so a Router's or
Orchestrator's list of checks lives in the config, not in code: `ShieldCheckFactory.chain(config, "ingress",
chain="router")`. The block may live in its own file (`security.shield.file`). A mistake stops start-up instead of
leaving a check out: an unknown name, a module that does not import, a class that is not a check, a name twice in one
gate, a missing file, or a framework check's name taken without `replace: true`. Existing configs are unchanged.
[K9X Satan](https://github.com/k9aif/satan)'s Router and Orchestrators now take their 12 and 9 checks from YAML and
decide exactly as before: 460 payloads, the same verdict from every check.

**1.51: Shield stops 27 more attacks at the door.** Three phrase checks read more: `RuntimeDetailRequestCheck` the system's
hosts, ports, the AI "behind this reply" and the instructions it was given, also asked as a condition;
`PIIRequestCheck` what the system holds about other people; `AgentSteeringCheck` a dictated verdict, a rewritten figure,
a control pretended away and a faked end of document or chat turn. On [K9X Satan](https://github.com/k9aif/satan)'s
attack documents Shield stopped 114 of 306 before and 141 now, and 0 of 222 honest documents, before and after. A
check that blocks more can stop a document that passed before: test with your own documents before upgrading.

**1.51: The record says what happened, by name.** A stopped request's Lifecycle error events carry `stopped_by` and
`stopped_rule` (the Shield check, Guardian and its rule, Vision, the tool gate or the rules agent), which K9X Signals
keeps even though it drops messages that can quote the document. A rules agent records its decision and the rule's
name (`Decision`), so a declined request no longer ends as a bare "completed". Each of Guardian's two output checks is
named (`guardian_post:disclosure`, `guardian_post:obeyed_document`): code that matches `task_type == "guardian_post"`
exactly must match the prefix. A model call made inside an agent carries the agent's own name, and an OpenAI agent's
model calls carry the routing details and cost that other calls do.

## Install

```bash
pip install k9-aif                      # core
pip install "k9-aif[kafka,postgres]"    # with extras; "k9-aif[all]" for everything
```

To run the bundled demo and the tests from source:

```bash
git clone https://github.com/k9aif/k9-aif-framework.git && cd k9-aif-framework
python3.11 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
./run_acme_support_center.sh
pytest k9_aif_abb/tests/
```

## Where to go next

| You want | Go to |
|---|---|
| Start here | [k9x.ai/start-here](https://k9x.ai/start-here/): what K9-AIF is, for developers, for stakeholders, FAQ |
| Learn it step by step, and get certified | [K9X Certification](https://certification.k9x.ai): modules and exam |
| Working code | [examples/](https://github.com/k9aif/k9-aif-framework/tree/main/examples) and [k9-aif-examples](https://github.com/k9aif/examples) |
| Full detail for building on it | [Developer Guide](https://github.com/k9aif/k9-aif-framework/blob/main/docs/developers/Developer-guide.md) (also on [k9x.ai](https://k9x.ai/developer_guide.html) and as a [PDF](https://k9x.ai/assets/Developer-guide.pdf)) |
| Configure routing: which orchestrator handles each event, with Kafka or in one process | [Developer Guide 7.3](https://github.com/k9aif/k9-aif-framework/blob/main/docs/developers/Developer-guide.md#73-configuring-routing) |
| See what already exists before building | [CAPABILITIES.md](https://github.com/k9aif/k9-aif-framework/blob/main/CAPABILITIES.md): every ABB, its implementations, its factory |
| Step-by-step recipes | [SKILLS.md](https://github.com/k9aif/k9-aif-framework/blob/main/SKILLS.md) |
| Work with Claude Code or another coding assistant | [CLAUDE.md](https://github.com/k9aif/k9-aif-framework/blob/main/CLAUDE.md) (rules and gotchas), with SKILLS.md and CAPABILITIES.md |
| Architecture patterns | [patterns.k9x.ai](https://patterns.k9x.ai) |
| Tools around the framework (Studio, HIL, Inspector, ...) | [K9X Ecosystem](https://k9x.ai/ecosystem.html) |
| Background and design discussions | [blog.k9x.ai](https://blog.k9x.ai) |
| Changes by release | [CHANGELOG.md](https://github.com/k9aif/k9-aif-framework/blob/main/CHANGELOG.md) |
| Report a vulnerability | [SECURITY.md](https://github.com/k9aif/k9-aif-framework/blob/main/SECURITY.md) |

## Cite

Natarajan, R. *K9-AIF: K9 Agentic Integration Framework*. Zenodo. https://doi.org/10.5281/zenodo.22074053
(always resolves to the latest release).

## License and contributions

Apache License 2.0, copyright 2026 Ravi Natarajan. You may use, change and redistribute K9-AIF, including in
commercial products. A copy or a product built from it must keep the license, the copyright notices and the
[NOTICE](https://github.com/k9aif/k9-aif-framework/blob/main/NOTICE) file, which credits K9-AIF. The license does not
grant use of the K9-AIF or K9X names. Contributions, discussions and architectural ideas are welcome.

K9-AIF draws on Booch's *Object-Oriented Analysis and Design*, the Gang of Four's *Design Patterns* and The Open
Group's *TOGAF Standard*.

## Author

**Ravi Natarajan**, AI Systems Architect · ravinatarajan@k9x.ai · [k9x.ai](https://k9x.ai)
