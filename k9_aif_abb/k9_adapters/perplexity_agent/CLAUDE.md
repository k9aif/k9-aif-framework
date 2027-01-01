# CLAUDE.md: Perplexity Agent API adapter (package level)

Framework conventions live in the root `CLAUDE.md`; this file holds only what is specific to this package.
Diagrams: `docs/block_diagram.puml`, `docs/class_diagram.puml`.

**Status: not yet run against the live API.** Checked with the real SDK (perplexityai 0.52.0) over a scripted HTTP
server. Before a release, run `python k9_aif_abb/tests/test_perplexity_agent_adapter_live.py` with
`PERPLEXITY_API_KEY` set (`.env` works; under pytest also `K9_PERPLEXITY_LIVE=1`), and correct anything below that it disproves.

## What it is

Same three-part shape as the other agent adapters, on `BaseAgentAdapter`: facade (`K9PerplexityAgentAdapter`), orchestrator adapter, payload
mapper. The difference: the Agent API runs the model but not the application's functions, so **K9-AIF runs the tool
loop**. Both actions and model choice are governed.

| | Claude Agent SDK adapter | OpenAI Agents SDK adapter | This adapter |
|---|---|---|---|
| Who runs the loop | The SDK | The SDK | K9-AIF |
| Tool calls and results | Governed | Governed | Governed |
| Model choice | A fixed Claude model | K9 Model Router, among `openai` and `ollama` models | K9 Model Router, among the models Perplexity serves |
| Where the model runs | Anthropic, or a host it supports | OpenAI, or your own Ollama server | Perplexity, and the model provider behind it |

## What K9-AIF sees in a run

| Inside a run | Seen by K9-AIF? |
|---|---|
| The request going in | Yes, checked first |
| Which model is used | Yes, the K9 Model Router picks it, once per run, among the catalog models marked `perplexity` |
| Each model call | Yes: the model that replied, tokens, time and cost (`LLMCall`), never the content |
| Each tool call the model asks for | Yes, checked before it runs |
| What the tool returns | Yes, checked before the model reads it |
| Text the model sends along the way, and the final answer | Yes, checked before it is used or returned |
| The model's reasoning inside one call | No |
| What Perplexity and the model provider do with the data | No, see below |

"Checked" means the governance the application configured; Zero Trust applies when it is enabled.

## Where data goes

The request, the tool results and the answer are processed by Perplexity and the model provider behind it. **Data that
must stay on premises must not use this adapter.** A payload with `data_sensitivity` confidential or restricted needs a
catalog model marked `confidential`; do not mark a Perplexity model so unless your organization has approved it.
`store: false` is sent, which hides the response from later retrieval; the SDK says it can still be continued from, so
it is not a promise of no retention.

## Configuration

```yaml
inference:
  llm_factory:
    models:
      pplx: {backend: perplexity, model: openai/gpt-6-luna}   # optional: base_url, api_key_env
  model_catalog:
    models:
      cloud_agent:
        provider: perplexity
        llm_ref: pplx
        capabilities: [research, tool_calling, perplexity]    # "perplexity" is required by this adapter
```

- The key comes from `PERPLEXITY_API_KEY` (or the entry's `api_key_env`). API credits are bought separately from a
  Perplexity Pro subscription.
- `base_url` and `api_key_env` are read from the model's **own** entry, never the factory-wide settings, which usually
  describe another server.
- This backend serves this adapter only; `llm_invoke()` has no `perplexity` provider. Give these catalog entries a task
  capability of their own (`research` above, passed as `task_type=`), so an ordinary agent's request is not routed to one.

## Invariants (each has a test in `tests/test_perplexity_agent_adapter.py`)

1. **A refused call never runs.** `approve_tool_call()` (Zero Trust for `agent_tool:<name>`, then governance) decides before the handler.
   Arguments go through both gates, because applications list `ToolArgumentCheck` under either. The key must be
   `tool_arguments`: it is the one the check reads.
2. **A withheld result never reaches the model**; it gets a notice.
3. **No eligible model means no API call.** One routing decision per run.
4. **Only registered functions are sent.** Hosted tools are refused at construction, and a reply holding the output of
   one is refused.
5. **No pass-through to the request.** `effort`, `profile`, `preset` and `skills` can bring hosted tools or another
   model; `models` is a fallback list. None can be given. Do not add an `extra_body`.
6. **The model in the reply is compared with the approved one.** A difference emits `ModelMismatch`;
   `on_model_mismatch="block"` also refuses the run. By then the request has already been processed.
7. **The loop ends** at `max_turns` model calls. Tools asked for in the last one are not run.

A refusal is told to the model, which may answer without the tool. What a handler raises (`RequiresHIL` included) ends
the run with its own type. After a review the run starts again from the beginning, so a handler that changes something
must be safe to call twice.

## Verify with the live test

- Does `response.model` come back spelled exactly as sent? If it adds a version, `block` would refuse every run.
- Does the API accept the replayed assistant text beside `function_call` items?
- Which `status` comes with a function call (`completed` and `requires_action` are accepted)?

## Not supported

Streaming, background responses, `previous_response_id`, multi-agent runs, structured output, images.
