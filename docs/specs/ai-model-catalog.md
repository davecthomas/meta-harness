# Global AI catalog: one list of the models Muxxy may use

Part 1 of 2. [AI model deprecation alerts and replacements](ai-model-replacements.md) is Part 2 and needs this built
first.

A sysadmin sees every provider, and every model of a kind Muxxy uses. Muxxy uses text, embeddings, speech and
classifiers. It leaves the other kinds out.

The sysadmin turns a provider off, and none of its models stay allowed. For a provider left on, they check models one
by one. Each provider has Select all and Deselect all.

Muxxy needs at least one text model, one embedding model, one voice model and one classifier. A sysadmin cannot
turn off the last usable model of any of those kinds, even when no job uses it.

Every job, coding tier and classifier then picks from that one list. What exists, what it costs and whether its
provider still serves it come from the HTTP Gateway, the service that makes the calls.

## Why

- **There is no one place to allow a model.** Each job, each coding tier and the classifiers keep an allowed list of
  their own (`config/ai_models.py`). Allowing one new model for every job means editing every list.
- **Muxxy's list of models can be older than the gateway's.** The pickers and the save's checks read the
  `ai-api-unified` library installed with Muxxy (`config/models.py`, `config/classifiers.py`). `pyproject.toml` pins
  4.13.0. `deploy/vm/gateway.ref` names gateway image 3.2.0, and that image runs library 4.22.0. So Muxxy can't offer
  Opus 5.6, which the gateway serves, and shows `claude-sonnet-4-5` as deprecated when the gateway refuses it as
  retired.
- **A retired model can be saved.** The save checks only that the library knows the name. Today a save that gives
  Report on work `claude:claude-opus-4-1`, a retired model, passes.
- **Muxxy guesses what a model does from its name.** `embedding_catalog` looks for "embed" in the name, and `catalog`
  treats a priced model with an output price as a coding model. The library states no kind, so a video model priced
  by the token would show up as a coding model.

## What Muxxy needs before it can switch

The image Muxxy pins today lists text models one engine at a time. Its list can omit a retired model.
Muxxy needs a release with a complete catalog before it can use that catalog to check saves.

The planner reads `GET /v1/catalog`. It uses the provider, engine and model name, each kind of work the model
can do, input and output prices, status, sunset date and suggested replacement. It needs retired entries too.
For classifiers it also reads the engine's default and whether the engine lists its models.
The checks in Part 2 need the same catalog from an image without calling a provider.

## What we want

### 1. Muxxy keeps the gateway's catalog

A new module, `src/meta_harness/config/catalog.py`, is where Muxxy learns which models it can run.

- **Kept in one row.** A new table, `config.model_catalog`, has the columns `slot` (the primary key),
  `service_version`, `library_version`, `document` and `read_at`. One row, `current`.
- **Read by one pass.** The planner reads the catalog as soon as it leads, through `remote.connect("gateway", ...)`.
  A deploy swaps the gateway before the planner starts. The `why` for `passes.every("model catalog", ...)`:
  the gateway sends no event when a deploy replaces it.
- **Retry sooner while saves are blocked.** Give `passes.every` a function for the wait between turns.
  With no complete catalog saved, wait one minute after each failed or incomplete read. Once Muxxy has a
  complete catalog, wait an hour between reads, even if a later refresh fails.
- **A bad answer never replaces a good one.** The pass keeps the last row if the gateway fails or omits any
  required kind: text, embeddings, speech or classification. It records the failure even on the first read, when
  there is no row to keep. A catalog that reports a retirement still counts as complete, even for the last model
  of a kind. Muxxy needs that news to warn the sysadmin.
- **Each good answer updates `read_at`,** the same answer included. The page says when the list was last read once
  that is more than a day ago.
- **An event when it changes.** The pass emits `model_catalog_changed` (version 1: `service_version`,
  `library_version`, `from_service_version`) on the first complete read and when the document changes.
  Its kinds of change are `config` and `needs`, so open pages read again.
- **Every reader that decides what may run asks this module.** `catalog.current()` gives the kept catalog, and each
  process caches it by `read_at`. On a new deployment nothing is kept until the first read, and each reader still
  works:

| Reader | What it reads | With nothing kept |
|---|---|---|
| `config/ai_models.py` `known_for`, `known_for_tiers`, `known_classifiers` | What a job, tier or classifier may name | Keep the saved choices. The page says why it cannot check changes. A sysadmin can draft a typed name but cannot save model changes until the first complete read. |
| `chatroom/model.py` `_valid` | Whether a model does the kind of work Agent Chat needs. One the catalog lacks passes | It checks the shape of the name and that people can hold a key for its provider |

- **Agent Chat never stops for the catalog.** Its startup check reads the shipped order for shape alone, since a
  service that doesn't start rolls back the whole deploy. A call reads the saved list first, and the shipped order
  only when nothing is saved. Today it checks the shipped order before every call (`_models` calls `_filed` first), so
  one bad shipped model would stop chat for everyone. When nothing is saved and the shipped model is retired, the
  service stays up and the call fails with the existing no-model message.
- **Other harnesses keeps the installed library** (`costs/compare.py`), for its picker and its prices. It compares
  costs and runs no model. It needs the prices of cached reads, cache writes and long prompts, which this catalog
  leaves out. `GET /v1/config/models` goes on serving it.
- `GET /v1/config/embedding-models` and `/classifiers` answer from the kept catalog for pages opened before the
  deploy. A later pull request removes them.
- **Muxxy still decides which engines it uses for each kind.** One table in `catalog.py` holds them: `claude`,
  `openai-responses` and `google-gemini` for text; `openai`, `google-gemini` and `voyage` for embeddings;
  `openai-realtime` for speech; and every classification engine for classifiers. It ignores the other kinds.
- **The page hides two classifier engines,** `openai` and `anthropic`, so each model shows once. `openai` lists the
  same models as `openai-responses`. `anthropic` lists the Bedrock models whose names contain `anthropic.`, which
  `bedrock` also lists, and the page shows those under `bedrock`. A saved classifier that names `openai` or
  `anthropic` still works and still saves.
- **A text model with no price is never offered or accepted.** The gateway refuses a run whose cost it can't count.
  Muxxy leaves those models out today too.
- **Coding tiers need a limit for each model's reply.** Gateway 3.3.0 gives no output limits. Use the worker's
  `config/output_limits.json`. Check each new entry against the provider's published maximum. The default of
  8,192 tokens can cut off a tool call. Three cutoffs in a row end the run.
  Only offer a coding model with its own positive limit. Save and Make active must refuse a tier without one.
  Name the tier and model. Keep that model available for other jobs it supports.

The installed library still builds the router in the worker, and `check_tiers` still asks it whether a router loads.
That check does not import `ai_api_unified.pricing`. `classifiers.py` stops reading `DICT_MODEL_INFO`, and
`known_classifiers` reads the catalog. A classifier engine that only the gateway's newer library has is refused when
the router loads, with the library's reason.

### 2. One allowed list

The `ai_models` document gets one top-level `allowed` list. The lists on `router`, on each tier and on each job go
away.

```json
{
  "allowed": [
    "claude:claude-opus-5-5", "openai-responses:gpt-6-sol", "openai:text-embedding-3-small",
    "openai-realtime:gpt-realtime-2.1", "openai-decisions"
  ],
  "router": {"classifier": {}, "tiers": []},
  "jobs": {"plan": {"profile": "pi-plan", "models": ["claude:claude-opus-5-5"]}}
}
```

- A name is `<engine>:<model>`, or a classifier engine alone, which runs its own default model. Allowing a name allows
  it for each kind of work that model does.
- An engine alone follows its current default. Show that model's name, classifier rates and any deprecation warning.
  Keep the engine name alone in the saved list. The classifier engine `none` needs no entry.
- **A save is refused, with every reason, when:**
  - a job, tier or classifier uses a model that is not allowed. "Plan a goal uses claude-opus-5-5, which is not an
    allowed model. Allow it, or pick another."
  - the save gives a job, tier or classifier a retired model it did not already use. "Report on work uses
    claude-opus-4-1, which its provider no longer runs. Pick another. The gateway suggests claude-opus-5."
  - a job uses an allowed model of the wrong kind, such as an embedding model for Plan a goal.
  - the save adds a name to `allowed` that is retired or not in the catalog. An engine whose models the catalog can't
    know, such as `openai-compatible`, takes any name. That name is a classifier model, and the wrong kind for every
    other job.
  - a change removes the last usable model of a required kind from `allowed`. Name each kind the change would
    leave without a model: "Muxxy needs at least one embedding model. Leave one on."
  - the sysadmin changes model choices before Muxxy has a complete catalog to check them against.
- **Check the whole change.** `ai_models.check` compares the active and proposed lists against the same kept
  catalog. `store.check` and `store.rollback` pass in the active version. Save, Make active and Part 2's Replace
  models all use this check. A model counts for each kind Muxxy can use it for. Deprecated models count;
  retired models do not. A sysadmin can add one model and remove another in the same save.
- **A provider can retire the last model of a kind.** Show which kind needs a replacement. A sysadmin can fix
  one kind at a time or change an unrelated job. No change may leave another kind without its last usable model
  or give a retired model a new use.
- **A model missing from the catalog is not retired.** The gateway runs a model its library doesn't list, and refuses
  only a retired one. After an older gateway comes back, a model in use can be missing from its list. It keeps
  working, and the page marks it "Not in the gateway's list".
- A deprecated model can still be allowed and used, and the page marks it.
- A retired model stays in `allowed` until a sysadmin removes it. The page marks it, and no picker offers it.
- The other checks stay as they are, `one_provider` included.
- **A model the gateway gains is offered, and never allowed by itself.** A new model can cost more, so a sysadmin
  allows it.

**Older versions.** `ai_models.upgraded` converts a document as it is read. The new list holds every model on any old
list and every model in use, so nothing a sysadmin allowed is lost. It gets wider: a model allowed for one job can now
be picked for any job of its kind. That runs nothing new, since only the ordered lists decide what runs. A job added
to Muxxy later joins an older document with its default models, and those join `allowed` too.

An older **Find similar goals** job can have an empty list and still run. When reading that version, fill in
the model the planner uses: Planning's saved `similar_goals.model`, or `config/planner.json` if Planning names none.
Read the saved Planning document directly. Calling `similar_goals.settings()` here would read `ai_models` again.
Include the inherited model in `allowed` and count it as in use. Never add it back to a proposed edit before
checking the save.

**Old and new code side by side.** The release before this one already reads a document with one top-level list and no
others. It fills each job's list from the models that job uses. A rollback to it has two effects:

- A model that is allowed and not used drops off the list at the next save, and a sysadmin allows it again.
- That release knows only its installed library's models. While a job uses a newer one, such as Opus 5.6 on library
  4.13.0, it refuses every save, and Agent Chat stops when its model is the newer one. The jobs themselves still run.
  The sysadmin moves to an older model before a planned rollback, or changes that job in the same save after one.

### 3. The page

Configuration, AI models starts with **Allowed models**, above Models for each job. The page lists only the kinds
Muxxy uses. A video model, or any other kind, is not on it.

- One block for each provider, by name: Anthropic, Google, OpenAI, and any other the catalog has models for.
- Gray out a provider when the deployment has no key for it. Opening that block explains why and links the
  sysadmin to **Google Cloud → Model providers**. If Muxxy has no setup for that provider, say so.
  Personal keys don't turn on a provider for the deployment.
- Keep existing assignments when a key goes missing. List the selected models in the gray block, without controls.
  Don't offer those models for new work or replacements,
  or count them toward the last usable model of a kind. Enforce this on save and rollback too.
- Each provider lists active models first, with higher version numbers first within each family. The gateway gives no
  release dates. Input cost and Output cost sort that provider's models in either direction. Missing prices stay last.
  Default order restores the list. No sort changes which models run or the order a job tries them.
- Each configured provider has a switch. Off clears every model of that provider. On shows its models, each with a checkbox.
- **Select all** checks every model in that block. **Deselect all** clears them and turns the switch off.
- The page stores no separate provider flag. A provider is on when at least one of its models is allowed.
- Turning a provider off or clearing all its models still names any jobs that must move first.
- Unchecking one model in use shows its jobs, tiers and classifiers. Offer an active replacement that fits all
  those uses from an enabled provider. Show the price and flag any model the change would add to Allowed models.
  **Replace everywhere** changes the draft, including its allowed list. Keep other edits for Review and save.
  Cancel leaves the draft alone. The search embedding still changes only under Models to replace.
- Check the result of a provider switch, Deselect all or a single checkbox against the whole list. If it would
  remove the last usable model of any required kind, leave the selection unchanged and say why under the list.
  This also covers clearing several models of the same kind at once.
- **Talk with Muxxy can be off.** Clearing that job's model turns off conversations. It doesn't remove the
  model from the catalog. Today only OpenAI supplies voice models Muxxy can use. When a provider supplies
  all the remaining voice models, explain beside its switch: "This provider has all your allowed voice models.
  Muxxy needs at least one, even when Talk with Muxxy is off."
- Search includes the current model behind each classifier default. Label its checkbox with both names, for example
  "OpenAI Decisions default: gpt-6-luna". Explain that an update can change this default.
- Show the gateway's `description` in a **Description** column beside the model name. On narrow screens put it
  below the name. Search includes the full text, even when the row shows only the first lines.
- **More** shows the full text and a **Provider page** link when the gateway gives a valid HTTPS `description_url`.
  The link opens in a new tab. Show text or a link on its own if only one is available. Omit the column
  when the provider has neither. A missing description or link never changes which models Muxxy offers.
- An engine whose models the catalog can't know has a block where the name is typed. A typed name is offered only to
  the classifiers.
- A checkbox shows the model's name, what it does when that is not text (`embeddings`, `speech`, `classifier`), and its
  price: "$4.00 in, $20.00 out per 1M tokens". An embedding model shows its input price only. A deprecated one adds
  "deprecated, stops working Jan 22, 2027". A retired one is not offered, so Select all cannot turn it on. Prices use
  `display.moneyAsSet` and dates use `display.date` (`console/src/display.ts`). The examples are the en-US reading.
- A chosen model that is deprecated, retired or not in the gateway's list says so beside its checkbox.
- Before adding a deprecated model to Allowed models, a job, a coding tier or a classifier, ask for confirmation.
  Show its name and when it stops working, even if that date has passed. Say when no date is known.
  Select all asks once for all newly selected deprecated models, including any a filter hides. Cancel changes nothing.
  Keep a red mark beside each checked deprecated model.
- Under the blocks: "Every job, tier and classifier below picks from these models."
- The refusal reasons about the list show under it (`staging.ts` gains the target `allowed`).
- The allowed lists on each job, each tier and the classifiers are gone. Every picker offers the allowed models that
  can do its work. The page stops reading `known` and `router_known` from `GET /v1/config/ai-models`. `page()` keeps
  each job's name and what it does. The pickers use `GET /v1/config/catalog` and `allowed`.
- Show provider, model, input cost and output cost on each assignment and in the picker, including replacements.
  Quote rates per million tokens. For voice, use audio tokens. For embeddings, show only input cost.
  Keep fractions of a cent and distinguish a missing price from zero.
- Show a short description and the same **More** control for each assignment and alternative in an open job,
  coding tier, classifier or replacement list. Reading details or opening the provider page leaves the choice
  and draft alone. A classifier default shows the description of the model it uses today.
- For text models, the catalog includes `coding_output_limit`. Explain why a model without a limit cannot join
  a coding tier. Mark any such model already in a tier. Do not change a saved choice on read.
- **Models for each job** starts with each job collapsed. Show its name and models in the order Muxxy tries them,
  or "Off" for an optional job with none. Expand a job to see what it does and use its existing controls.
  Omit models already on that job from its picker, including the current choice. Other jobs can still use them.
  Collapsing it keeps the draft order and leaves any error visible. This includes Agent Chat.
- **Add a model** opens the picker. Add a row only after the sysadmin picks a model and confirms any warning.
  This also applies to coding models and classifiers. Canceling leaves the draft alone.
  Reject blank entries in Edit JSON. A save that receives a blank job model names the job and the row.
- Label the active version separately from the draft. After the first edit, move **Edit draft JSON** to the
  unsaved changes bar. Show which version the draft will become if the save succeeds.
  **Show draft JSON** shows the whole draft. **Compare JSON** marks additions and removals against the active version.
  Keep the note when the sysadmin goes back to editing. Once the draft changes, clear errors from the earlier save.
- **Find similar goals** keeps its single, read-only model and has no fallback. Allowing another embedding model
  does not switch the search to it. If the current model is deprecated or sunsetted, use Part 2's Models to replace.
- A person who can read the page and not change it sees the same blocks, read-only. The switches and the Select all
  and Deselect all buttons do nothing.

**What's this for?** Put an info button beside each group of controls: search and filters, provider switches,
bulk selection, individual models, jobs, tiers, classifiers, fallback order, review and save, and version history.
Use the same button in Part 2. Explain what the choice changes and why it might be blocked. A click, tap or
keyboard press opens the help, even in read-only mode. Escape or a press outside closes it without changing a choice.

`GET /v1/config/catalog` serves the kept catalog, its versions and `read_at`. It joins `OPEN_CONFIG`, as the lists it
replaces are open to every user.

Help's "For the sysadmin: AI models" (`console/src/features/help/topics.ts`) describes the provider switches, the one
list, and that each required kind keeps one model.

## Order

1. Merge the specs alone. In a separate pull request to `main`, pin the image in `deploy/vm/gateway.ref`.
   Add `/v1/catalog` to `ROUTES` in
   `deploy/gateway_image.sh` so the smoke check proves the image serves it.
2. Wait for that deploy to finish before merging the app changes. They add `catalog.py`, its table and its
   pass and move the readers to it.
3. Ship the one allowed list, the page and Help together, since each needs the others.

Paths: config/output_limits.json, src/meta_harness/run_service/routing.py, src/meta_harness/config,
src/meta_harness/chatroom/model.py, src/meta_harness/run_service/fake_gateway.py,
src/meta_harness/planner/service.py, src/meta_harness/events/types.py, src/meta_harness/access_levels.py,
console/src/features/config, console/src/features/help/topics.ts, deploy/gateway_image.sh, deploy/vm/gateway.ref, tests

## What this does not change

- Which model any job runs. The ordered lists stay as saved.
- Whose keys pay, and which keys a person must give.
- What a person picks in Settings: they still choose from the models the coding tiers name.
- The library version Muxxy pins.

## Tests

The gateway is a fake. Tests read a recorded catalog that a fixture keeps in the table, and the fake gateway of the
zero-cost check serves the same one.

- The pass keeps a new catalog and emits the event once. The event's schema is registered in
  `tests/events/registered_schemas.json` and is not changed later. The same answer again emits nothing and moves
  `read_at`. An unreachable gateway, a refusal or a missing required kind (including classification) leaves the
  kept row as it was. The pass rejects an incomplete first answer. It accepts a complete catalog even when the
  provider has retired the last voice model.
- A save that adds a retired model, uses a model that is not allowed, or uses one of the wrong kind is refused, and
  the reason names the job. A deprecated model saves.
- Save and Make active refuse to drop the last usable text model, embedding model, voice model or classifier.
  Each reason names the kind. A retired model does not count. A deprecated model does. A swap that keeps all
  four kinds passes.
- With a retired model already in use, a save that changes another job passes. A save that adds the retired model to
  another job doesn't. Make active of a version that uses a retired model the active version does not use is refused.
  Make active of a version that uses only that same retired model passes.
- A model in use that the catalog lacks refuses nothing. A model added to `allowed` that the catalog lacks is refused.
- The shipped document saves unchanged, its classifier with no model included.
- Every shipped coding candidate has its own limit. A text model with only the default can still write reports.
  The tier picker leaves it out. Save and Make active refuse it even as a fallback.
- A document from each earlier shape (one list, and a list for each job) reads with every model it allowed or used,
  and saves with no reason.
- A document that lacks a job Muxxy added later reads with that job's default models allowed.
- For an older empty Find similar goals list, test both a saved Planning model and the file default.
  The page shows the one search uses. Allowing another leaves it unchanged. Removing the one in use fails.
- A document in the new shape passes the check of the release before this one: a recorded copy of that release's
  `upgraded` reads it.
- Before the first complete read, the page accepts a draft. Neither a save nor Make active can change the saved
  models. Agent Chat starts and answers. After a failed refresh, saves still use the last complete catalog.
- Start with no catalog. Have the fake gateway fail, return an incomplete list, then return a complete one.
  Check the pass's next wait after each turn: one minute, one minute, one hour. The first complete read
  tells the open page it can check edits. A later failure still leaves an hour until the next read.
- With a shipped Agent Chat model retired, chat starts, and answers on a saved list that is good. With nothing saved,
  chat starts, and a call fails with the existing no-model message.
- A guard test fails any module that imports `ai_api_unified.pricing` or reads `/v1/catalog`, except `catalog.py`, and
  `config/models.py` and `costs/compare.py` for Other harnesses. `classifiers.py` is not an exception.
- Console: the blocks group by provider. The switch, Select all and Deselect all change that provider's checkboxes. A
  job's picker offers only allowed models of its kind. A retired model, an unpriced model, and a kind Muxxy does not
  use are never offered. No per-job allowed list is drawn. A checkbox cannot clear the last usable model.
  With Talk with Muxxy off and both remaining voice models at one provider, the page explains why it must stay on.
  Neither Off nor Deselect all clears the block. Save and Make active enforce the same rule.
- Expand Agent Chat, reorder its models and collapse it. The summary shows the draft order. Reopening it keeps
  the edits. A collapsed job still shows a save error.
- Open and dismiss help by pointer and keyboard for each group, including read-only controls. No choice changes.
