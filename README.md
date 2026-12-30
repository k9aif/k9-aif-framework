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

## What's new in 1.53

**People stay in charge of what agents do.** An agent can ask a person for a review at any time, and that review now
holds all the way through the flow. The squad, the governed execution and the Orchestrator keep it, outside the agent's code:

- **Every review counts.** `requires_hil` in an agent's result pauses the flow for a person, and `review_answer: required`
  makes sure a person sees any request an agent gives no clear answer on.
- **Money moves exactly as approved.** `approved_by: <rules step>` runs a payment step on the rules' approval, and
  `require_approved()` lets that one transaction through, once.
- **Each decision belongs to its case.** A flow resumes on the decision recorded for it, once.
- **Signed decisions.** [K9X HIL](https://github.com/k9aif/k9x-hil) can sign every reply, and the Router checks it
  (opt-in, `K9_HIL_REPLY_SECRET`).

**Choose your own model router.** Name it in config with `class:` and `module:`. With `BaseExternalModelRouter` a routing
service picks among the models K9's rules allow, and K9 makes the call. Existing router configs work unchanged.

**Upgrading an application with human review:** share one state store between the Router and its Orchestrators, and
choose how long an approval stays valid (`routing.hil.decision_valid_hours`, 72 by default). The CHANGELOG has the full
upgrade guide.

**1.52: Shield's checks are written in YAML**, and an application adds its own with one line (`name`, `class`, `module`).
Each place that runs checks can have its own named chain (`security.shield.chains`).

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
