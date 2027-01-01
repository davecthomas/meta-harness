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
  pi-careful`. A person wants to pick a model, and the harness means nothing to them. It means nothing to the sysadmin
  either, and AI models asks them to pair every coding model with a harness profile.
- **The same rule is written in many places.** The rule that a coding model needs a reply limit is in five. The console
  keeps its own copies of which models a job may take and of what uses a model (`catalog.ts`). It finds the field an
  error belongs to by reading the error's first words (`staging.ts`). So one change to a rule is made several times,
  and the pages drift apart.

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
  nothing to run. It runs on the tier's profile (part 3). It applies to tasks that start after the change, and a pinned
  task keeps its pin.
- **A pick follows a replacement.** When the sysadmin replaces a model everywhere (part 2), the same save changes the
  saved pick of each person who had picked the old model to the new one, whatever the new one is called. The person
  changes nothing, and their menu shows the new model.
- **A pick can't go stale or block a save.** The tiers can stop naming a pick another way, such as an edit by hand or a
  return to an older version. Muxxy then uses the newest version of the same model that the tiers do name. With none,
  it uses Muxxy's choice. The menu shows the model that runs.
- `overrides.check` no longer checks models or tiers. A pick for a tier that is gone is dropped.
- **A saved value never blocks a save of something else.** `overrides.check` judges only what the person changed.
  Spend limits have the same fault today: when the sysadmin lowers a ceiling below a person's saved limit, every save of
  that person's Settings fails. The limit is held to the ceiling when it is read, as now.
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
- A model that is going away and has no newer version keeps the list its replacement is picked from, as Models to
  replace has now.
- **People with work on the old model are told.** Each person with a goal underway that has run a task on the old model
  gets one notice, on whichever page they have open: "The sysadmin replaced claude-opus-5-5 with claude-opus-5-6. Work
  running now finishes on claude-opus-5-5. Work that starts next uses claude-opus-5-6." They close it. One save makes
  one notice for each person, and it names every replaced model their goals used.
  - It is a new kind in `planner/notices.py`, added with `notices.add`, as the notice of a sysadmin's Stop is. Its
    sentence is in `said.py`.
  - The run service says which goals ran a task on the old model, from the model each run records (`run.run`).
  - A run keeps the model it started on. A run that starts after the save takes the new one.
- **Events carry the swap to every open page.** `config_changed` reaches the pages that show the models.
  `user_settings_changed` reaches each person whose pick moved, so their Settings shows the new model.
  `user_notice_due` brings each notice. All three exist, and no page reads again on a timer.
- **Which model is offered:** the provider's own recommendation when the gateway's list has one
  (`recommended_replacement`). Otherwise it is the newest active model with the same provider and the same name without
  its version number. So `claude-opus-5-5` and `claude-opus-5-6` match, and `gpt-6-sol` and `gpt-6-luna` do not. A name
  with no number, or with a date in it, gets no offer.
- One row covers a model under every engine that uses it, such as `openai-responses` for a job and `openai-decisions`
  for a classifier. Where the newer one does not run on an engine, the row says which place keeps the old one.
- In the code, `replacements._rows` and `_check` take only models that are going away. They gain the newer versions as a
  second source. `_swapped` is reused.
- **A new model can code on the day it arrives.** Muxxy caps how long one reply can be. `config/output_limits.json`
  holds a number for each model and a default for the rest. A run already uses the default. But validation fails for a
  model that has no number of its own. Those checks go: in `routing.validate`, `kinds.check_tiers`,
  `replacements._problem`, `ai_models._tier_choices` and the console's `hasCodingLimit`. `_problem` keeps the line
  that maps coding to completions. Text that says a coding model needs a limit goes too.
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

**The sysadmin never pairs a model with a profile.** Today each coding model in a tier is saved with a profile
(`harness:pi-lean/claude:claude-opus-5-5`), and the page asks for both. A tier gets one profile, as each of Muxxy's
jobs that run in a task sandbox has now. The tiers Muxxy ships with already use one each.

- AI models shows models alone. A tier's profile and a job's show only under More settings, one menu for each, labeled
  **Tools and limits**.
- A model added to a tier runs on the tier's profile, and so does a person's pick. A new tier starts with the default
  tier's.
- A tier saved with more than one profile keeps running as saved. The page shows its first model's profile, and the
  next save gives every model in the tier that one.
- The saved form stays `harness:<profile>/<engine>:<model>`, which the router's library and an older service read. One
  function splits it and one writes it (`ai_models.split` and `pairs`). `overrides.py`, `replacements._swapped` and the
  console stop doing that themselves.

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
- **Each problem says where it belongs.** The check gives each reason and warning with the job or tier it is about. The
  page shows it there, and stops reading a sentence's first words to find out.
- **The rest folds under More settings**: tools and limits (part 3), thinking levels, tier names and descriptions,
  adding and removing tiers, the classifiers, the default tier, and what happens when a tier fails.

### On a phone

![Both pages at phone width](simpler-ai-models/phone.png)

## How the code changes

The two pages get simpler only if the code behind them does. Today the rules of AI models are spread over
`config/ai_models.py`, `replacements.py`, `kinds.check_tiers`, `routing.validate`, `overrides.py` and the console. The
console's share of the AI models page is 14 files and about 1,800 lines, and it decides much of what the service
decides again.

**One module answers every question about the models in use**: `config/ai_models.py`. It reads three things: the
document, the gateway's list, and the sets of keys people hold.

| Question | One function | What it replaces |
|---|---|---|
| Where is each model used? | `uses`, as now | The console's `catalog.uses` |
| What may go in this place? | `choices` | `_known`, `known_for`, `known_for_tiers`, `_tier_choices`, `known_classifiers`, `_Row.served`, the loop in `replacements.preview`, and the console's `entries`, `choices`, `hasCodingLimit` and `lostKinds` |
| What stops a save? | `check`, each reason with its place | `check_list`, the `allowed` half of `_check_allowed`, and `reasonTarget` for AI models and tiers |
| What should the sysadmin know? | `warnings`, each with its fix | `one_provider` |
| What can be replaced? | `offers`: newer versions and models going away, in one list | `replacements.to_replace` and the list `model_alerts.in_use` builds |
| Replace it | `swapped`, now `replacements._swapped` | `replaced` and `preview`, which are two paths to one swap |

- **One route gives the page its whole state.** `GET /v1/config/ai-models` answers for the saved version, and
  `POST /v1/config/ai-models/draft` for a draft. Each gives every job and tier with its models and its choices, the
  problems, the warnings and the offers. The console draws that and sends edits. It keeps no rule of its own.
- **One menu shows a model**, with its name and price (`ModelMenu`). Settings' three menus and every picker on AI
  models use it.
- **One function names a model for people**, in `display.py` and in `display.ts`. `SettingsPage.modelName`, which
  writes "on pi-lean", goes.
- **One function reads a person's pick**, `overrides.tiers`. A task's route, `routing.runs_on` and Settings all use it.
- **What goes:** `AllowedModels.tsx`, `ProviderModels.tsx`, `UnavailableProvider.tsx` and `ReassignModel.tsx`, the
  list of jobs in `staging.ts`, the profile half of each tier row in `TiersView.tsx`, and the five checks for a reply
  limit (part 2).
- **A test fails a second copy**: a console file that decides what a job or tier may take, a module other than
  `ai_models.py` that splits or writes a pair, and a page that reads an error's words to place it.
- **A page opened before the deploy still works.** It calls `preview` and `replace`, and reads `known` and
  `to_replace`. Those stay for one release, and a later pull request removes them.
- **The other Configuration pages still place an error by its words.** They move to reasons with a place later. The
  test lists them, and the list never grows.

## Not doing

- **Blocking a provider for one repo**, such as when a client does not allow it. That is a repo setting, and needs its
  own spec.
- **The other Configuration tabs**, the Harness profiles page included, apart from who can open it.
- **A notice in each sysadmin's inbox.** The events that exist don't name the new models. The count on the tab is enough
  to start with.
- **Announcing a model that replaces nothing**, such as the first of a new family. It is in every picker.

## Suggested build plan

This is a suggestion, and the builder may split the work another way. Each step is one pull request that works by
itself. They go one at a time, since they share files.

| Step | What it builds | Why here |
|---|---|---|
| 1. Three menus in Settings | Part 1: the menus and `ModelMenu`, the one reader of a pick, a pick on its tier's profile, and the check that judges only what changed | It is small, and it unblocks Settings for people with an old pick |
| 2. One module and its route | The server half of How the code changes: choices, reasons with a place, warnings, offers, one swap and the draft route. The checks stop reading `allowed`, and the reply-limit rule goes. A swap moves picks and tells people | Every later step draws from it, and the checks change before the page does |
| 3. AI models drawn from the route | The panel and both Replace buttons, the warning and its button, pickers with no Allowed models and no profile, and More settings. The console's copies go | It needs step 2 |
| 4. Model names alone | Part 3: the pages, messages and pull request text, and who can open which Configuration pages | It touches many files but not how work runs, so it is easier to review by itself |

**The checks change in step 2, before the page does in step 3.** Otherwise a save or a return to an old version could
fail over a list that nobody can see.

**If a release with step 1 is rolled back**, the older service runs the sysadmin's list for a person with a pick. That
person can't save Settings until the release is back. That is accepted.

## Tests

- A saved list of one model is the pick, and a longer one reads as Muxxy's choice.
- A pick the tiers no longer name, or for a tier that is gone, never blocks a save.
- A pick runs first, and the sysadmin's list for the tier follows, with no model twice.
- When the sysadmin replaces a model everywhere, each person who had picked the old one has the new one saved as
  their pick, whatever it is called, and their open Settings page shows it.
- A person with a goal underway that ran a task on the old model gets one notice for the save. A person with none
  gets no notice.
- A run going when a model is replaced finishes on the old one, and a run that starts after it uses the new one.
- A save of something else works for a person whose saved spend limit is above the ceiling.
- A person with only an OpenAI key sees an OpenAI model as Muxxy's choice.
- Every model name in the gateway's list gets the offer the test names for it, or none.
- Replace everywhere changes each job, tier and classifier that used the old model, in one version.
- Replace all leaves out a model that costs more.
- A model that `config/output_limits.json` does not name can be saved in a coding tier, and its run is sent 64,000.
- No page, message or pull request text shows a harness profile's name outside Configuration.
- Every model in a tier runs on the tier's one profile. A tier saved with two keeps running as saved.
- A problem with a job or a tier shows on that job or tier, from the place the check gives.
- A console file that decides what a job or tier may take fails a test. So does a module other than
  `ai_models.py` that splits or writes a pair.
- A version with Talk with Muxxy off saves. Going back to a version that lists a retired model it does not use works.
- A version whose only problem is a missing reviewer saves. It warns when a person is affected, and not otherwise.
- A person with keys for two providers, neither of them in a tier, is counted as affected.
- When a person saves their first key and nothing can review their work, AI models shows the line.

Paths: src/meta_harness/overrides.py, src/meta_harness/planner, src/meta_harness/run_service, src/meta_harness/config,
src/meta_harness/access_levels.py, src/meta_harness/said.py, src/meta_harness/display.py, config/output_limits.json,
config/provenance.json, console/src/display.ts,
console/src/features/settings, console/src/features/config, console/src/features/tasks, console/src/features/admin,
console/src/components, console/src/terminal.ts, console/src/features/help/topics.ts, tests
