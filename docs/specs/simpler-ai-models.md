# Simpler AI model settings

## Why

A model's name is stored in many lists: Allowed models, twelve jobs, three coding tiers, the classifiers, and each
person's own coding models. People keep the lists in step by hand. They fall out of step, and then a save
fails validation.

- **A person's saved models block all their settings.** When the sysadmin drops a model, a person who had picked it
  can't save anything on the Settings page. The dropped model is not on the page, so they can't clear it.
- **A save is blocked for a person who may not exist.** AI models blocks a version that leaves someone with one
  provider's key without a reviewer. It does so even when nobody has only that key.
- **Old models stay behind.** In production, five models in use have a newer version at the same price or less.
  Report on work still uses `claude-haiku-4-5`, which costs ten times as much as `claude-haiku-5-5`.
- **People see how Muxxy runs a model.** Settings lists `claude-opus-5-6 on pi-lean` and `claude-opus-5-6 on
  pi-careful`. A person wants to pick a model, and the harness means nothing to them.

## Why would a person change a model?

| Reason | What serves it |
|---|---|
| They pay, and want to spend less | **Their own pick**, with the price beside each model |
| They trust one model more for hard work | **Their own pick** |
| They don't want a provider to read their code | They save no key for it. Muxxy skips models they have no key for |
| One task came out badly | "Run on a stronger model", which the task's page offers when it can help |
| They are curious | Each task names the model that ran |

The first two need a setting. One model for each kind of task is enough, since a second model runs only when the first
one's provider fails, and the sysadmin's list covers that.

## What we want

The pictures are mockups. Where a picture and the text differ, the text is right.

### 1. People pick one model for each kind of task

![Settings, with the Coding models section and the menu for standard tasks open](simpler-ai-models/settings.png)

- Settings has a **Coding models** section with one menu each for Easy, Standard and Complex tasks. Each menu starts on
  **Muxxy's choice**, and names the first model in the sysadmin's list that the person's keys can run.
- Under the heading it says: "Muxxy's choice is selected by default. You can change it based on what the sysadmin has
  made available." Under the menus it says: "Prices are per 1 million tokens. If a model you pick can't run, Muxxy uses
  its own choice."
- A menu lists each model in the sysadmin's tiers once, from any tier, with its price, cheapest first. It leaves out
  models of a provider the person has no key for. The prices come from `/v1/config/catalog`.
- **Muxxy tries the person's pick first, then the sysadmin's list for that tier.** So a pick never leaves a task with
  nothing to run. It runs on the harness profile of the tier's first model. It applies to tasks that start after the
  change, and a pinned task keeps its pin.
- **A pick can't go stale or block a save.** When the sysadmin's tiers no longer name it, Muxxy uses the newest version
  of the same model that they do name. With none, it uses Muxxy's choice. The menu shows what runs and why.
- `overrides.check` no longer checks models or tiers. A pick for a tier that is gone is dropped.
- The pick stays in `overrides.models`, as a list of one `engine:model` with no harness profile. An old list of one
  model is the pick. **A longer old list becomes Muxxy's choice**, because the old page started with the sysadmin's
  models ticked, so the first one may not be the person's.
- "Most tasks from one issue" and "Most new tasks in one plan" leave Settings. Nobody can change them there.

### 2. A new model is offered as a replacement everywhere

![AI models, with five newer versions at the top, then the coding tasks and Muxxy's own work](simpler-ai-models/sysadmin.png)

- Muxxy reads the gateway's model list every hour. When a model in use has a newer version, **AI models shows it at the
  top**, and the AI models tab shows how many there are. This panel takes over Models to replace, so a model that is
  going away shows here too.
- Each row names the model in use, the newer one, both prices and every place that uses it. **Replace everywhere** saves
  one new version with the swap in each job, tier and classifier. **Replace all** does each row that costs the same or
  less. A row that costs more says so, and is replaced only by its own button.
- When the swap would leave someone without reviews (part 4), the button opens the review with the warning. Otherwise
  it saves at once. Version history undoes it.
- **Which model is offered:** the provider's own recommendation when the gateway's list has one
  (`recommended_replacement`). Otherwise it is the newest active model with the same provider and the same name without
  its version number. So `claude-opus-5-5` and `claude-opus-5-6` match, and `gpt-6-sol` and `gpt-6-luna` do not. A name
  with no number, or with a date in it, gets no offer.
- One row covers a model under every engine that uses it, such as `openai-responses` for a job and `openai-decisions`
  for a classifier. Where the newer one does not run on an engine, the row says which place keeps the old one.
- In the code, `replacements._rows` and `_check` take only models that are going away. They gain the newer versions as a
  second source. `_swapped` is reused.
- **A new model can code on the day it arrives.** Muxxy caps how long one reply can be. `config/output_limits.json`
  holds a number for each model and a default for the rest. A run already uses the default. But validation fails for a model
  that has no number of its own. Those checks go: in `routing.validate`, `kinds.check_tiers`, `replacements._problem`,
  `ai_models._tier_choices` and the console's `hasCodingLimit`. `_problem` keeps the line that maps coding to
  completions. Text that says a coding model needs a limit goes too.
- **The default reply length rises from 8,192 tokens to 64,000**, since a coding reply can be longer than 8,192. Every
  model on offer today has its own number, so this changes no run. `tests/config/test_output_limits.py` checks
  that Claude calls over its limit are streamed, and now checks the default too.
- The swap is an offer and never automatic, since a newer model is not always better.
- Embedding models are left out: changing one rebuilds every goal's search.

### 3. Nobody sees the harness outside Configuration

Every page and every text a person reads names the model alone, for everyone. The profile's name stays in
Configuration. API answers and the event record keep the full pair, since tools read them. The places to change:

- A task's timeline, its reviews, its spend report and its live log (`console/src/terminal.ts`).
- Reviewer findings and Decisions by AI (`console/src/features/admin`).
- A pull request's description (`run_service/activities.py`), its provenance line and commit trailer
  (`run_service/provenance.py`), and the comment Muxxy writes in a source file (`config/provenance.json`).
- Messages and help: `said.py`, `routing.with_a_key`, and the console's `help/topics.ts`.

Regular users lose read access to AI models, its tiers, Harness profiles and Skills together. Skills reads the profiles,
and would say that no run uses a skill if it could not. Links to those pages hide for them, `ScaleMemory` included.

### 4. The sysadmin picks each model once

![AI models, with unsaved changes and the warning about missing reviews](simpler-ai-models/sysadmin-warning.png)

- **Allowed models goes from the page.** A picker offers every active model that can do the job and whose provider the
  deployment has a key for. The newest version of each comes first, and **Show older versions** lists the rest. The
  coding tiers decide what people can pick.
- **The checks read the models a version uses, never `allowed`.** So an optional job such as Talk with Muxxy can be off,
  and going back to an old version never fails over a model it lists and does not use. The stored list stays for now,
  filled on each save, so an older service still works.
- **A missing reviewer or tier model is a warning, not an error, and only when it affects someone.** For each set of
  providers that people hold keys for, Muxxy checks that every tier has a model they can run. It also checks for a
  reviewer other than that model. When nobody is affected, it says nothing.
  - The planner gives the check those sets, from `planner.user_key`. A key that pays only for the classifier doesn't
    count. Neither does a person whose access ended, or anyone who uses the deployment's own keys.
  - This replaces `one_provider`, in `ai_models.check` and in `replacements._fits`. The check returns `reasons`, which
    block a save, and `warnings`, which don't.
  - The two lines read: "1 person has only a Google key. Their pull requests would get no reviews." and "1 person has
    only a Google key. Muxxy can't run their easy tasks."
  - The line also shows at the top of AI models for as long as it is true. Someone may add their first key long after
    the save.
  - Saving works either way. Without a reviewer, a pull request waits for a person and never merges by itself.
- **The warning's button fixes it in the draft.** For reviews it adds one of the provider's coding models when that is
  enough, and otherwise all of them, since a model never reviews its own work. For a tier it adds the provider's newest
  active model that another tier uses, or opens the picker when there is none.
- **Problems show before Save.** Opening the review checks the draft and saves nothing.
- **The rest folds under More settings**: harness profiles, thinking levels, tier names and descriptions, adding and
  removing tiers, the classifiers, the default tier, and what happens when a tier fails.

### On a phone

![Both pages at phone width](simpler-ai-models/phone.png)

## Not doing

- **Blocking a provider for one repo**, such as when a client does not allow it. That is a repo setting, and needs its
  own spec.
- **The other Configuration tabs.**
- **A notice in each sysadmin's inbox.** The events that exist don't name the new models. The count on the tab is enough
  to start with.

## Suggested build plan

This is a suggestion, and the builder may split the work another way. Each step is one pull request that works by
itself. They go one at a time, since they share files.

| Step | What it builds | Why here |
|---|---|---|
| 1. Three menus in Settings | Part 1: the menus, how a saved list is read, and the order models are tried | It is small, and it unblocks Settings for people with an old pick |
| 2. Newer versions | Part 2: the panel, both Replace buttons and the default reply length. From part 4: the warning and its button | A swap can leave someone without reviews, so the warning comes with it |
| 3. Model names alone | Part 3: the pages, messages and pull request text, and who can open which Configuration pages | It touches many files but not how work runs, so it is easier to review by itself |
| 4. One list fewer | The rest of part 4: the checks stop reading `allowed`, then the list goes from the page, and More settings folds the rest | It needs the warning from step 2 |

**In step 4, the checks change before the page does.** Otherwise a save or a return to an old version could fail over a
list that nobody can see.

**If a release with step 1 is rolled back**, the older service runs the sysadmin's list for a person with a pick. That
person can't save Settings until the release is back. That is accepted.

## Tests

- A saved list of one model is the pick, and a longer one reads as Muxxy's choice.
- A pick the tiers no longer name, or for a tier that is gone, never blocks a save.
- A pick runs first, and the sysadmin's list for the tier follows, with no model twice.
- When the sysadmin replaces a model everywhere, a person who had picked the old one runs the new one.
- A person with only an OpenAI key sees an OpenAI model as Muxxy's choice.
- Every model name in the gateway's list gets the offer the test names for it, or none.
- Replace everywhere changes each job, tier and classifier that used the old model, in one version.
- Replace all leaves out a model that costs more.
- A model that `config/output_limits.json` does not name can be saved in a coding tier, and its run is sent 64,000.
- No page, message or pull request text shows a harness profile's name outside Configuration.
- A version with Talk with Muxxy off saves. Going back to a version that lists a retired model it does not use works.
- A version whose only problem is a missing reviewer saves. It warns when a person is affected, and not otherwise.
- A person with keys for two providers, neither of them in a tier, is counted as affected.
- When a person saves their first key and nothing can review their work, AI models shows the line.

Paths: src/meta_harness/overrides.py, src/meta_harness/planner, src/meta_harness/run_service, src/meta_harness/config,
src/meta_harness/access_levels.py, src/meta_harness/said.py, config/output_limits.json, config/provenance.json,
console/src/features/settings, console/src/features/config, console/src/features/tasks, console/src/features/admin,
console/src/components, console/src/terminal.ts, console/src/features/help/topics.ts, tests
