# A fallback classifier model

## Why

Before a task runs, a classifier model reads it and picks its tier, which decides the models that do the
work. Muxxy names one classifier: `openai-decisions`, on the engine's default model. When that call fails or
times out, every task goes to the default tier, `standard`. Nothing breaks, and tasks still run. Routing stops working: a hard
task runs on the standard tier's models until OpenAI answers again, and a person sees no sign of it apart from
`method: default` on each task's routing record.

A second classifier on another provider keeps routing working through one provider's outage.

## Today

- The tiers configuration has one `classifier`: an engine, a model and a minimum confidence.
- The router library, ai-api-unified, takes one classifier (`AIRouterClassifierConfig`). With none reachable it
  uses `default_tier`.
- The library already classifies through any engine with structured output, so a Claude model can classify.
  The console's list of classifier engines offers `claude` with `claude-haiku-5-5`.

## What changes

The sysadmin names a fallback classifier model on the Router tiers page, under the classifier model. Muxxy
tries the classifier model first, then the fallback, then the default tier.

1. **ai-api-unified.** `AIRouterClassifierConfig` takes `fallbacks`: a list of `{engine, model}`, tried in order
   when a classifier call fails, times out or answers with no tier. `AIRouteDecision` records which one
   answered. Without `fallbacks` it behaves as now. The change goes to the ai-api-unified session to make and
   publish, then Muxxy moves to that version.
2. **Muxxy configuration.** The tiers document's `classifier` takes `fallback: {engine, model}`. The check at
   save refuses a fallback on the same provider as the classifier model, since one outage would stop both.
3. **Console.** A "Fallback classifier model" row under "Classifier model", with the same engine and model
   pickers, and an info note: "Used when the classifier model cannot be reached."
4. **Record.** `task_routed` gains `classifier`, the model that picked the tier. Decisions by AI then shows the
   fallback when it was the one that decided.

## Suggested setting

- Classifier model: `openai-decisions` on the engine's default model, as now.
- Fallback classifier model: `claude`, `claude-haiku-5-5`. It is fast and cheap, it is on another provider,
  and the planner already calls Claude models.

## Not in this

- A fallback for the minimum confidence: a classifier that answers but is unsure still sends the task one
  tier up, as now.
- More than one fallback in the console. The library takes a list; the console offers one, which is enough to
  survive one provider's outage.
