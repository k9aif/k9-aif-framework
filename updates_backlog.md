# Updates backlog

Planned framework work that is not scheduled yet. Each item says what is true today (checked in the source),
what changes, and which ABB it builds on. Nothing here is released; the CHANGELOG records what is.
Behaviour changes ship opt-in, in a minor version.

## K9 Model Router: learning in production, caching, cost (planned 2027)

### Today (1.36.0)

| Area | Behaviour | Where |
|---|---|---|
| Choosing a model | Eligibility first, then rules (capability, latency and cost tiers). Since 1.13 a k-NN predictor over similar past prompts can overrule the rules, from graded outcomes given to `record_feedback()` | `k9_inference/routers/k9_model_router.py`, `k9_inference/learning/` |
| Grading | Runtime calls record success and latency only. Quality grades come only from something that calls `record_feedback()` (K9X Arena, an evaluator) | same |
| Session | `session_id` keeps turns in one session; the session's model wins only on an exact score tie | `K9ModelRouter._affinity` |
| Request | `prompt` and `system_prompt`; conversation history is assembled by the agent | `k9_inference/models/inference_request.py` |
| Caching | No response cache, no semantic cache, no deliberate use of provider prompt caching (no `prompt_cache_key`, no Ollama `keep_alive`) | `k9_core/inference/` |
| Token usage | Filled from every OOB backend since 1.41.0 (`LLMText`), with cost from catalog `pricing`; cached prompt tokens not yet separated | `k9_core/inference/llm_text.py`, `k9_utils/llm_invoke.py` |

Learned routers such as NotDiamond start from a meta-model trained on large evaluation sets and improve from
customer-supplied graded data. K9ModelRouter has the learning part; what it lacks is a source of grades in
production and a better cold start.

### Planned, in order

1. **Automatic grading from signals the framework already produces.** A HIL approve or reject, a validation
   loop's confidence, a `json_output` filter pass or failure, a Shield block on output: each becomes a
   `record_feedback()` outcome for the model that produced the answer. Builds on `record_feedback()`.
2. **Cost scoring from measured numbers.** Token usage from every backend shipped in 1.41.0 (`LLMText`, catalog
   `pricing`); still to do: OpenAI's cached prompt tokens as their own count, and routing on measured cost
   instead of tiers. Builds on `token_usage` and `call_cost()`.
3. **Cache-aware session stickiness.** Staying on the session's model becomes a configurable score bonus, not only
   a tie-breaker: switching models mid-conversation discards the provider's warm prompt cache.
   Builds on `K9ModelRouter._affinity`.
4. **Provider prompt caching on purpose.** OpenAI `prompt_cache_key` per session or agent, Ollama `keep_alive`
   from the model catalog, stable content (system prompt, instructions) placed first. Answers do not change;
   repeated calls get cheaper and faster.
5. **Exact response cache, opt-in.** Key: model, plus a hash of system prompt, prompt and generation settings.
   Only at temperature 0, with a TTL, and not for `confidential` requests unless configured. The agent's output
   governance still runs on a cached answer (governance sits at the agent boundary). Builds on `BaseCache`
   (in-memory, Redis).
6. **Better cold start.** The semantic embedder by default when an embedding service is configured, and an export
   of K9X Arena's graded results into a production router store. Builds on `prompt_embedder` and
   `BaseEmbeddingService`.
7. **Semantic cache (answers to similar, not identical, prompts): later, if at all.** A near match can return the
   right answer to a different question; it needs per-task allowlists and a high threshold before it is safe.

First step when this starts: a design document in `docs/roadmap/` for review, then items 1 and 2, which make the
router learn in production and make the effect measurable.
