# AI model deprecation alerts and replacements

Part 2 of 2. It needs Part 1, [Global AI catalog](ai-model-catalog.md), built first: the gateway's catalog kept in
`config.model_catalog`, and the one allowed list.

Providers withdraw models. The page lists only allowed models that are deprecated or sunsetted. The sysadmin
chooses active replacements from providers they have turned on. One save applies only the choices they made.

Sunsetted means the sunset date has passed (`overdue`) or the provider has withdrawn the model (`retired`).

## Why

- **Nothing in Muxxy says a model is going away.** The console doesn't show the status, sunset date or suggested
  replacement from Part 1's catalog.
- **Replacing a model by hand is slow and easy to get half right.** One model can be in several jobs, several tiers
  and the classifiers.
- **Shipped settings go stale too.** The files in `config/` name the models a new deployment starts with. No check
  looks at their status.

## When a model needs replacing

`catalog.standing(name)` answers one of these for a model, from the kept catalog and today's UTC date:

| Standing | When |
|---|---|
| `active` | The catalog lists it as active |
| `deprecated` | Deprecated, with a sunset date still to come or none given |
| `overdue` | Deprecated, and its sunset date has passed |
| `retired` | The catalog lists it as retired |
| `unlisted` | The catalog lacks it |

`overdue` is not `retired`, since providers move dates. The library listed `gemini-2.5-flash-image` as ending on
October 2, 2026, and library 4.22.0 lists March 15, 2027. So a passed date makes the alert urgent and refuses nothing.

`unlisted` is not `retired` either: the gateway still runs such a model. It raises no alert, and the page marks it.

With no catalog kept, no model has a standing, so there are no alerts.

A model is **in use** when a job, a tier or a classifier names it. This includes the embedding model that
Find similar goals inherits in older settings (Part 1).

## What we want

### 1. The alerts

**A notice when a model's standing gets worse.** The catalog pass starts comparing on the first complete read,
even if that read was a retry. It compares each in-use model's standing with the last one it told.
When it is worse, the pass sends `model_standing_changed` (version 1: `model`,
`standing`, `was`, `sunset_date`, `replacement`, `used_by`).

- A new table, `config.model_told` (`model`, `standing`, `told_at`), holds the last standing told. `model` is the
  primary key. It starts empty, so a model that is already deprecated when this ships gets its notice.
- After that, the pass checks every hour, even if it has to use the last good catalog. A sunset date can pass
  without a new catalog.
- It sends with `EventClient.append`, which fails when the event service doesn't take the event, and writes the row
  after that. A crash between the two can repeat a notice, and never loses one.
- A better standing, or `unlisted`, sends nothing.

A new entry in `informs.BUILDERS` turns the event into an Inbox item for every sysadmin, with `notify` on:
"claude-opus-4-5 stops working on Jan 22, 2027. Plan a goal and the complex tier use it." It links to AI models. The
date is written with `display.date` in `src/meta_harness/display.py`.

**A need when it's time to act.** Each in-use model gets one need (`actions.for_models`) while it is:

- `retired`: "claude-opus-4-1 no longer works. Report on work uses it."
- `overdue`: "gemini-2.5-pro was due to stop working on Dec 1, 2026. Plan a goal uses it."
- `deprecated`, with 30 days or fewer to its date: "claude-opus-4-5 stops working on Jan 22, 2027. Plan a goal uses
  it."

They come in that order. The action is `replace_model`, its `ASKS` label is "Replace the model", and its button opens
AI models at the panel below. `needs.gather_both` calls `actions.for_models`. Only a person who can change the
`ai_models` area gets it. The 30 days are UTC days. Dates in the need
are written with that same helper. The planner's `watch` pass already reads the needs on a pace, so a model that reaches
its last 30 days shows with no event. The need goes when no job uses the model.

A deprecated model with no date, or with more than 30 days left, has the notice and the panel, and no need. The notice
stays in the Inbox for a week. After that the panel still shows the model, and a need comes when its standing or its
date calls for one.

### 2. The replacement panel

AI models shows **Models to replace** at the top, above Allowed models. It has one row for each allowed model that is
deprecated or sunsetted. A deprecated or sunsetted model that is not allowed has no row. So each need opens a page
with its row.

| Column | What it shows |
|---|---|
| Model | Its name |
| Stops working | The date, "No date given", "Was due Dec 1, 2026", or "No longer works" |
| Used by | Each job, tier and classifier that names it, or "Nothing" |
| Replace with | "Pick a model" until the sysadmin chooses one |
| Price per 1M tokens | The current price, then both prices once the sysadmin picks a replacement |

Amounts use `display.money` (`console/src/display.ts`). An embedding model shows its input price only. Dates in
"Stops working" use `display.date` from `console/src/display.ts`.

- **Offer active models** that can do the old model's work and come from a provider already on in Allowed models.
  A provider is on if the saved list includes at least one of its models. Mark a new choice that would join the
  list as "Adds to allowed models". If no model qualifies, say why and point to Allowed models.
- If any coding tier uses the old model, its replacement needs its own output limit under Part 1.
  Check this before showing a suggestion and again when saving.
- **Leave every row blank.** Show the gateway's suggestion first and mark it "Suggested" only if it qualifies.
  Offer "Remove from allowed" only for a model nothing uses. Never select a replacement or removal in advance.
- **Replace models** sends only the rows the sysadmin filled in. Clearing a choice leaves that model alone.
  Disable the button while no row has a choice.
- Rows sort as the needs do, then by date.
- Use Part 1's "What's this for?" buttons for the panel, each replacement picker, the price comparison and
  Replace models. Explain which jobs change, when a model joins the allowed list and why a choice may be missing.
  Keep the warnings about Agent Chat and embeddings visible before the save, outside the help.

`GET /v1/config/ai-models` gains `to_replace` on the response `page()` already returns, and keeps each job's name and
what it does. The page works out no row by itself. A person with read-only access sees the rows and help,
without pickers or the Replace models button.

**The save.** `POST /v1/config/ai-models/replace` takes `{"replacements": {"<old>": "<new>", "<unused>": null}}`. It
needs the change level on `ai_models`. The path stays under `/v1/config/ai-models`, which is already that area. The
server makes the change, so it always starts from the active version:

1. `store.change` takes the kind's lock and reads the active version. Check each choice against that version and
   the latest kept catalog, using the same rules that build `to_replace`. The old model must still have a row.
   The replacement must still qualify, or the model must still be unused for a removal. If any choice no longer
   fits, refuse the whole save and say why beside that row.
2. `ai_models.replaced(document, replacements)`, a pure function, makes the change:
   - The new model takes the old one's place in each list. A coding tier's pair keeps its harness profile. A
     classifier keeps its timeout.
   - A job's list that then names a model twice keeps the first. A tier keeps the first of two pairs with the same
     profile and model. Two pairs with the same model and different profiles both stay.
   - The new model joins `allowed`, and the old one leaves it.
3. Run the usual save checks, insert one version and return it. Its note lists the changes, for example
   "Replaced claude-opus-4-5 with claude-opus-5-5." A refusal lists each reason beside its row and saves nothing. For
   example, `one_provider` refuses a swap that leaves a pull request with no second model of its author's provider.
   Part 1's check protects the last usable model of each required kind. If the only voice and embedding models
   both retire, replacing either one can go ahead. The other stays on the panel.

The change makes one version and sends `config_changed`. Make active can restore the previous version if it
still passes Part 1's checks.

With changes staged on the page, the button first asks to save or discard them, as Make active does.

**What a replacement touches**

- **Work already started keeps its model.** Work that starts later reads the new version. A planning or review task
  that is waiting to start keeps the models it was created with, and tries its next one when the first can't run.
- **Agent Chat.** A new model turns each person's agents off until they confirm it, as any change of model does today.
  The row says: "Everyone who uses Agent Chat has to turn their agents on again."
- **Find similar goals.** Before saving, show: "The next search rebuilds embeddings for the open goals it checks.
  This can take longer and cost more. Check the similarity cut-off under Planning after the switch."
  Save the replacement as the job's single model, even when the old one came from Planning or the file.
  `planner.goal_embedding` stores the engine and model name with each vector. Keep `similar_goals.similar`'s
  existing rule: rebuild a vector from the goal's text before scoring if either name differs. If embedding fails,
  report the failed search. Never compare vectors from different models.
- **A person's own coding models in Settings.** One that names the old model stops applying, and their tier follows
  the sysadmin's list again when none is left. That is what happens today when a sysadmin removes a model.
- **Other harnesses.** It names models to compare prices, and runs none, so it is left alone.

### 3. Shipped settings stay current

`deploy/shipped_models.py` reads a catalog and each model the shipped files name:

| File | A retired model | A deprecated model |
|---|---|---|
| `config/models.json`, `config/planner.json`, `config/task_policy.json` | Fails | Warns, with its date and replacement |
| `config/other_harnesses.json`, which only compares prices | Warns | Warns |

- **On a pull request,** the `gateway image` workflow runs it as a step of its own, with the catalog of the image
  `gateway.ref` names. Those four files join the workflow's paths, so a pull request that ships a retired model fails
  too.
- **Each day,** the same workflow compares the pinned image's catalog with the newest one's. The issue it opens gains
  a list, "Models that change": each text, embedding, classifier or speech model that became deprecated or retired,
  with its date and replacement. It marks the ones the shipped files name.
- **Before the merge,** the issue tells the person taking the update: "Compare Models that change with
  Configuration → AI models. Check every job, coding tier and classifier, even for models the shipped files
  don't name. A model the new image retires can stop work as soon as you merge."
  The workflow checks files, not the deployment's saved choices. Inbox alerts use the running image.
- The daily job never fails on a retired model. A failure there would stop the step that opens the issue, so nobody
  would hear of the new gateway. `smoke` stays as it is for the same reason.

## Order

1. `catalog.standing`, the table, the event, the notice and the need.
2. `store.change`, `ai_models.replaced`, the route and the panel.
3. The check of the shipped files and the workflow's list. This one can be built at any time after Part 1.

Steps 1 and 2 ship together: a need whose button opens a page with nothing to press helps nobody.

Paths: src/meta_harness/config, src/meta_harness/planner/actions.py, src/meta_harness/planner/needs.py,
src/meta_harness/planner/informs.py, src/meta_harness/events/types.py, console/src/features/config,
console/src/features/goals/needActions.tsx, console/src/features/goals/needCommands.ts,
console/src/features/help/topics.ts, deploy/shipped_models.py, .github/workflows/gateway-image.yml, tests

## What this does not do

- **Muxxy never replaces a model by itself.** Another model costs a different amount and works differently, so a
  person chooses.
- It doesn't suggest a newer model while the one in use is still active.

## Tests

- `standing` for each row of its table, with the UTC date the day before, the day of and the day after a sunset. With
  nothing kept, no model has one.
- `model_standing_changed` is registered in `tests/events/registered_schemas.json`, and its fields are not changed
  later.
- The pass sends nothing before the first complete read, then one event for a model already deprecated on that read.
  It sends one when the model becomes overdue without a new catalog, and one when the provider retires it.
  It sends none on a turn that changes nothing, none for a model nothing uses, and none for `unlisted`.
  When the event service refuses the event, the next turn sends it again.
- The needs list has one need for each model in the order above, none at 31 days and one at 30. A person who can't
  change AI models gets none. It clears once the model is replaced.
- Each need has a row in the panel. A deprecated or sunsetted model that is not allowed has no row. A deprecated
  replacement is not in the select.
- `replaced`: a model in two jobs, a tier and a classifier is swapped in each place, and the profile and timeout stay.
  A list that has both keeps the first. A tier keeps two pairs that differ only in profile. An unused model leaves
  `allowed`.
- The route refuses a replacement that is not active, is of the wrong kind or breaks a check, and saves nothing.
- A suggested text model without its own limit can replace a report writer. If a coding tier also uses the old
  model, the panel leaves that suggestion out and the route refuses it.
- Removing the last usable embedding model fails even if no job names it. When the only embedding and voice
  models both retire, fixing either one first works. The other still needs attention.
- With a suggestion and an unused model on screen, the button starts off. Picking one replacement sends only
  that row. Clearing it disables the button again. Removing an unused model takes an explicit choice.
- Opening help neither picks a suggestion nor clears a choice. A read-only viewer can open help but cannot replace a model.
- A disabled provider's models never appear, even as suggestions. If a sysadmin disables the provider after
  another opens the panel, the server refuses the stale choice and saves nothing. It also refuses to remove
  a model a job now uses. Two simultaneous replacements of different models both take effect when still valid.
- A deprecated embedding model inherited from older settings shows Find similar goals under Used by. The panel
  warns before the save. After replacement, the next search uses the new model for both the query and open goals.
  Test a provider switch with equal vector lengths and a model switch with different lengths. A failed rebuild
  returns no scores. A later successful search rebuilds the missing vectors, then the next search reuses them.
- `shipped_models.py` fails on a retired model in each of the three files, and warns on a deprecated one and on any in
  `other_harnesses.json`. The daily job opens its issue when a shipped model is retired.
- Compare two sample catalogs where the new one retires a model absent from the shipped files. The issue
  lists it and tells the operator to check AI models before the merge step.
