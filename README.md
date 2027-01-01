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
- **Bring existing agents.** CrewAI crews, LangGraph graphs, and agents on the Claude Agent SDK, OpenAI Agents SDK and
  Perplexity Agent API run under K9-AIF governance through adapters.

## What's new in 1.54

**Use the agent framework you like best; K9-AIF gives them all one governed path.** The new `BaseAgentAdapter` is the
contract the Claude Agent SDK, OpenAI Agents SDK, Perplexity Agent API, LangGraph and CrewAI adapters build on, and so
can yours:

- **The same path every time.** Zero Trust (opt-in), the request check, the agent, the answer check.
- **One place to approve tool calls.** The Claude, OpenAI and Perplexity adapters ask K9-AIF before every tool call; in
  LangGraph and CrewAI, one line on a tool brings it in.
- **Claude agents use only the tools you register**, and a tool can stop the run for a person (`RequiresHIL`).
- **New: the Perplexity Agent API adapter** (`k9-aif[perplexity]`). K9-AIF runs the tool loop and the K9 Model Router
  picks the model. Tested with Perplexity's SDK against a scripted server; not yet run against the live service.
- **Write your own adapter** and prove it with the contract tests the built-in ones pass.

**Recommended for everyone using the Claude Agent SDK adapter:** in 1.53.0 and earlier, Claude's built-in tools could
run without K9-AIF's check. The CHANGELOG has the short upgrade guide.

**1.53: people stay in charge of what agents do.** A review an agent asks for holds through the whole flow, a payment
runs exactly as approved, and an application can choose its own model router.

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
