# AI model deprecation alerts and replacements

Part 2 of 2. It needs Part 1, [Global AI catalog](ai-model-catalog.md), built first: the gateway's catalog kept in
`config.model_catalog`, and the one allowed list.

Providers withdraw models. Muxxy tells a sysadmin before one it uses stops working, suggests the replacement, and
swaps it everywhere in one save. A new gateway that would stop a model in use waits until a sysadmin replaces that
model. The rest of the deploy goes ahead.

## Why

- **Nothing in Muxxy says a model is going away.** The gateway knows each model's status, sunset date and replacement.
  The console draws none of them.
- **A gateway update can stop a job.** The gateway refuses a model its library lists as retired, before it calls the
  provider (`model_retired`). So a job can work until the update and fail after it. Nobody who merges the update can
  see that coming.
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

A model is **in use** when a job, a tier or a classifier names it. A classifier that names an engine alone runs that
engine's default model. The library picks that one, so it never needs replacing here.

## What we want

### 1. The alerts

**A notice when a model's standing gets worse.** On each hourly turn, the catalog pass compares the standing of every
in-use model with the last one it told. When it is worse, the pass sends `model_standing_changed` (version 1: `model`,
`standing`, `was`, `sunset_date`, `replacement`, `used_by`).

- A new table, `config.model_told` (`model`, `standing`, `told_at`), holds the last standing told. `model` is the
  primary key. It starts empty, so a model that is already deprecated when this ships gets its notice.
- The pass compares every hour, since a sunset date can pass with no new catalog.
- It sends with `EventClient.append`, which fails when the event service doesn't take the event, and writes the row
  after that. A crash between the two can repeat a notice, and never loses one.
- A better standing, or `unlisted`, sends nothing.

A new entry in `informs.BUILDERS` turns the event into an Inbox item for every sysadmin, with `notify` on:
"claude-opus-4-5 stops working on Jan 22, 2027. Plan a goal and the complex tier use it." It links to AI models. The
date is written with `display.date` in `src/meta_harness/display.py`.

**A need when it's time to act.** Each in-use model gets one need (`actions.for_models`) while it is:

- `retired`: "claude-opus-4-1 no longer works. Report on work uses it."
- held by the next gateway (step 3): "The new HTTP Gateway no longer runs claude-sonnet-4-5, so Muxxy stays on the one
  it has. Review a pull request uses it. Replace it, and the next deploy brings the new gateway."
- `overdue`: "gemini-2.5-pro was due to stop working on Dec 1, 2026. Plan a goal uses it."
- `deprecated`, with 30 days or fewer to its date: "claude-opus-4-5 stops working on Jan 22, 2027. Plan a goal uses
  it."

They come in that order. The action is `replace_model`, its `ASKS` label is "Replace the model", and its button opens
AI models at the panel below. `needs.gather_both` calls `actions.for_models`, and the held-gateway need reads the
`next` row. Only a person who can change the `ai_models` area gets it. The 30 days are UTC days. Dates in the need
are written with that same helper. The planner's `watch` pass already reads the needs on a pace, so a model that reaches
its last 30 days shows with no event. The need goes when no job uses the model.

A deprecated model with no date, or with more than 30 days left, has the notice and the panel, and no need. The notice
stays in the Inbox for a week. After that the panel still shows the model, and a need comes when its standing or its
date calls for one.

### 2. The replacement panel

AI models shows **Models to replace** at the top, above Allowed models. It has one row for each:

- allowed model that is `deprecated`, `overdue` or `retired`.
- in-use model that the next gateway retires (step 3), whatever its standing now. So each need opens a page with its
  row.

| Column | What it shows |
|---|---|
| Model | Its name |
| Stops working | The date, "No date given", "Was due Dec 1, 2026", "With the next gateway", or "No longer works" |
| Used by | Each job, tier and classifier that names it, or "Nothing" |
| Replace with | A select, with the gateway's replacement already picked |
| Price per 1M tokens | Now, and after: "$5.00 in, $25.00 out → $4.00 in, $20.00 out" |

Amounts use `display.money` (`console/src/display.ts`). An embedding model shows its input price only. Dates in
"Stops working" use `display.date` from `console/src/display.ts`.

- **What the select offers:** every active model in the catalog that can do all the work the old one does, the
  gateway's replacement first and marked "suggested". It includes models that are not allowed yet, since a replacement
  often isn't. With no suggestion, nothing is picked and the row says "Pick a model".
- **While a gateway waits,** the select offers only models that are active in both catalogs. It suggests the new
  catalog's replacement when that is one of them. So no pick is refused now, or holds the gateway again.
- **"Keep for now"** is also a choice, for a model that is `deprecated` or `overdue`.
- **A model nothing uses** starts on "Remove from allowed".
- **One button, "Replace models",** saves every row that has a choice other than Keep for now. It is off while no row
  has one. A row with no pick stays as it is and stops nothing.
- Rows sort as the needs do, then by date.

`GET /v1/config/ai-models` gains `to_replace` on the response `page()` already returns, and keeps each job's name and
what it does. The page works out no row by itself. A person who can only read the page sees the rows and no button.

**The save.** `POST /v1/config/ai-models/replace` takes `{"replacements": {"<old>": "<new>", "<unused>": null}}`. It
needs the change level on `ai_models`. The path stays under `/v1/config/ai-models`, which is already that area. The
server makes the change, so it always starts from the active version:

1. `store.change`, a new function, takes the kind's lock, reads the active version, applies the change, runs the
   checks a save runs, and inserts one version. Its note reads "Replaced claude-opus-4-5 with claude-opus-5-5." Two
   people who press at once make two versions, and neither loses the other's.
2. `ai_models.replaced(document, replacements)`, a pure function, makes the change:
   - The new model takes the old one's place in each list. A coding tier's pair keeps its harness profile. A
     classifier keeps its timeout.
   - A job's list that then names a model twice keeps the first. A tier keeps the first of two pairs with the same
     profile and model. Two pairs with the same model and different profiles both stay.
   - The new model joins `allowed`, and the old one leaves it.
3. The answer is the saved version. A refusal lists each reason beside the row it is about, and saves nothing. For
   example, `one_provider` refuses a swap that leaves a pull request with no second model of its author's provider.

The change is one version with a `config_changed` event, so Make active on the version before undoes it. That is
refused only when it would use a retired model the active version does not already use, as Part 1's check does.

With changes staged on the page, the button first asks to save or discard them, as Make active does.

**What a replacement touches**

- **Work already started keeps its model.** Work that starts later reads the new version. A planning or review task
  that is waiting to start keeps the models it was created with, and tries its next one when the first can't run.
- **Agent Chat.** A new model turns each person's agents off until they confirm it, as any change of model does today.
  The row says: "Everyone who uses Agent Chat has to turn their agents on again."
- **Find similar goals.** Each open goal's numbers are made again the next time it is compared, as `similar_goals`
  does now when the model changes. The match cut-off was set for the old model, so the row says: "Check the similarity
  cut-off under Planning after you replace this."
- **A person's own coding models in Settings.** One that names the old model stops applying, and their tier follows
  the sysadmin's list again when none is left. That is what happens today when a sysadmin removes a model.
- **Other harnesses.** It names models to compare prices, and runs none, so it is left alone.

### 3. A new gateway waits for a model in use

Before Muxxy moves to a new gateway, it checks that gateway's catalog against the models in use.

- `update_services` in `deploy/vm/services.sh` runs the check after the migrations, just before `swap_gateway`.
- It runs the new image's `python -m ai_api_unified_http.catalog` with no network and no keys, and gives the output to
  `mh deploy models`.
- `mh deploy models` keeps that catalog as the `next` row and sends `model_catalog_changed`. It then looks for each
  in-use model that is `retired` in the new catalog and not already `retired` in the current one.
- **When it finds one, only the gateway waits.** The command logs each model, where it is used and its replacement,
  and exits with a code of its own. The update skips `swap_gateway`, keeps the gateway it has, and deploys the rest. A
  security fix must not wait for someone to pick a model.
- **The next deploy checks again,** since the running gateway still differs from `gateway.ref`. So once a sysadmin
  replaces the model, the next merge brings the new gateway. Running the deploy workflow by hand does it at once.
- **A boot runs the same check,** after the migrations. A server can restart on its own while a gateway waits, and a
  deploy that changes the machine's size is a boot too. When a model holds the new gateway, the boot starts the
  release that the enabled slot names. A new server has none, so it starts the new gateway, and the need then says the
  model no longer works.
- **A rollback skips the check** and never waits.
- **When the check can't run,** because the image has no such command, its output can't be read, no catalog is kept or
  the database doesn't answer, the update logs a warning and moves to the new gateway. A broken check must not hold a
  gateway back.
- **The `next` row never goes stale.** An update that finds the gateway unchanged deletes it, such as after someone
  reverts `gateway.ref`. The catalog pass deletes it once the running catalog's `service_version` equals the next
  row's.

A pull request that needs something only a new gateway has must merge once that gateway runs, as Part 1's order does.
A run that has already started on a model the new gateway retires fails that call once the new gateway is in. The
hold does not cover it.

A model the current gateway refuses too is no reason to wait: it already fails, and its need already says so. A model
the new catalog lacks is no reason either, since the gateway still runs it.

### 4. Shipped settings stay current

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
- The daily job never fails on a retired model. A failure there would stop the step that opens the issue, so nobody
  would hear of the new gateway. `smoke` stays as it is for the same reason.

## Order

1. `catalog.standing`, the table, the event, the notice and the need.
2. `store.change`, `ai_models.replaced`, the route and the panel.
3. The gateway check on a deploy and a boot.
4. The check of the shipped files and the workflow's list. This one can be built at any time after Part 1.

Steps 1 and 2 ship together: a need whose button opens a page with nothing to press helps nobody.

Paths: src/meta_harness/config, src/meta_harness/planner/actions.py, src/meta_harness/planner/needs.py,
src/meta_harness/planner/informs.py, src/meta_harness/events/types.py, src/meta_harness/cli.py,
console/src/features/config, console/src/features/goals/needActions.tsx, console/src/features/goals/needCommands.ts,
console/src/features/help/topics.ts, deploy/shipped_models.py, deploy/vm/boot.sh, deploy/vm/services.sh,
.github/workflows/gateway-image.yml, tests

## What this does not do

- **Muxxy never replaces a model by itself.** Another model costs a different amount and works differently, so a
  person chooses.
- It doesn't suggest a newer model while the one in use is still active.
- It doesn't check the gateway's own default models. The gateway refuses to start on a retired one, and the update
  rolls back.
- It doesn't hold a gateway for a task that is waiting to start on an old model. One stuck task would hold every
  gateway update.

## Tests

- `standing` for each row of its table, with the UTC date the day before, the day of and the day after a sunset. With
  nothing kept, no model has one.
- `model_standing_changed` is registered in `tests/events/registered_schemas.json`, and its fields are not changed
  later.
- The pass sends one event for a model already deprecated on its first turn, one when it becomes overdue with no new
  catalog, and one when it is retired. It sends none on a turn that changes nothing, none for a model nothing uses,
  and none for `unlisted`. When the event service refuses the event, the next turn sends it again.
- The needs list has one need for each model in the order above, none at 31 days and one at 30. A person who can't
  change AI models gets none. It clears once the model is replaced.
- Each need has a row in the panel, a model that only the next gateway retires included. While a gateway waits, the
  select leaves out a model the new catalog retires, and one the current catalog lacks.
- `replaced`: a model in two jobs, a tier and a classifier is swapped in each place, and the profile and timeout stay.
  A list that has both keeps the first. A tier keeps two pairs that differ only in profile. An unused model leaves
  `allowed`.
- The route refuses a replacement that is not active, is of the wrong kind or breaks a check, and saves nothing. With
  two retired models in use, replacing one saves. Two replacements at once both hold.
- The panel shows the server's rows, picks the suggestion, sends nothing for Keep for now, and shows a refusal beside
  its row.
- `mh deploy models` holds the gateway for a model that only the new catalog retires. It passes for one both retire
  and one the new catalog lacks, and passes with a warning when a catalog can't be read.
- `services.sh`: a hold skips the gateway and still swaps the other services. The next update checks again. An update
  with the gateway unchanged deletes `next`. A boot on a hold starts the slot's own release. A rollback skips the
  check.
- `shipped_models.py` fails on a retired model in each of the three files, and warns on a deprecated one and on any in
  `other_harnesses.json`. The daily job opens its issue when a shipped model is retired.
