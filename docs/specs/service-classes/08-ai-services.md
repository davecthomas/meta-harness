# 8. AI services

## Problem
12 files each build a model request by hand: the address and key, the engine and model, the client, the status
check, the cost read, and their own error class. Speech and embeddings were each added the same way. Nothing that
should hold for every call holds for all of them: the payer, a spend limit, a recorded cost, a fallback model, the
writing rules, a failure a person can see.

## Scope
Every call to the HTTP Gateway: structured answers, prose, conversation turns, speech to text, embeddings, and the
grants a run's sandbox uses. Out of scope: the gateway itself and `ai-api-unified`.

## Pattern
A facade. The gateway already hides the providers, so callers need one simple front that supplies everything a call
requires.

## Interface
- `ai.ask(work, job, prompt, schema)`, `ai.write(work, job, prompt)`, `ai.hear(work, audio)`,
  `ai.embed(work, texts)`, `ai.grant(work, run)`.
- The job picks the model and its fallbacks. `work` picks the key. `spend.allow` runs before the call and
  `spend.record` after.
- Prose for people goes through the writing rules inside `ai.write`.
- A failure is an `OutsideError`, or a `SettingError` when a key or a model is missing.

## Depends on
Errors, settings, work context, outbound HTTP, spend.

## Done when
No file outside `ai` names a gateway route, the 12 error classes are gone, and a check fails a new direct call.
