# 8. AI services

## Problem
12 files each build a model request by hand: address and key, engine and model, client, status check, cost read,
and their own error class. Speech and embeddings were added the same way. Nothing that should hold for every call
holds for all of them: the payer, a spend limit, a recorded cost, a fallback model, a failure a person can see.

## Scope
Every call from Muxxy's services to the HTTP Gateway. Out of scope: the gateway and `ai-api-unified`; calls a
run's sandbox makes on its grant; `outbound.prepare`, which still owns text posted to a tracker or code host.

## Pattern
A facade. The gateway already hides the providers, so callers need one front that supplies what a call requires.

## Interface
- `ai.ask(work, job, prompt, schema)`, `ai.write(work, job, prompt)`, `ai.hear(work, audio)`,
  `ai.embed(work, texts)`.
- The job picks the model and its fallbacks. `work` picks the key. `spend.allow` runs before and `spend.record`
  after.
- `ai.write` runs the writing pass on text shown in the console. The pass itself calls `ai.ask`.
- A failure is an `OutsideError`, or a `SettingError` when a key or a model is missing.

## Depends on
Errors, settings, work context, outbound HTTP, spend.

## Done when
No file outside `ai` names a gateway route, the 12 error classes are gone and `user_keys._payer` has no reader.
The ratchet's list is empty.
