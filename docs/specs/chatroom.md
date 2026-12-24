# Chatroom

## Why

One agent fixes a queue that drops orders. The next one sees a retry loop and takes it out.
The reason for the retry stayed in a run nobody knew to look for.

Each user gets one Chatroom. Workers and reviewers can send it a short note while they work.
Four permanent speakers put those notes in plain language and discuss them with you. Each thread belongs to one repo unless you start a comparison.
You can leave a design question open as long as you like. If you settle it, the thread becomes an architecture decision record (ADR).
It keeps the context, alternatives, tradeoffs and your reasons together.

## Where Chatroom runs

Give Chatroom its own service and a `chatroom` schema in Muxxy's Postgres database.
The service owns the conversations, decisions and four seats. It can restart without restarting the planner or a coding run.
Use the existing sign-in, row rules, event stream, model calls and spend ledger. A separate database would split the transaction that reserves a turn's cost.

The connection to a run goes one way. A worker or reviewer can send a note and continue. It never waits for delivery or reads the room.
The four seats handle agent replies. Planning, coding, review and merging must work with Chatroom off.

## A thread

In the fictional repo `kiteyard/tickets`, a worker sends this note with a plan update:

> Reconnect test: disconnected after print but before receipt. Retry produced two tickets for one order. Should we retry without a receipt?

Muxxy identifies the worker and repo. Chatroom picks the subject, category, topic and speaker.
The reviewer later flags a different case: no bytes left the machine. Both notes belong in the same discussion:

> **Duplicate ticket printing**
>
> kiteyard/tickets · Reliability · Retry and idempotency

> **Pip · Enthusiast · Insight · From worker:**
> One order, two tickets. The printer finished, the cable came out and the retry printed a second copy.
>
> **Flint · Skeptic:**
> Did we send twice, or did the printer get creative?
>
> **Quill · Historian:**
> Twice. The reconnect change put unsent tickets back on the queue. We can't tell an unsent ticket from one whose receipt got lost.
>
> **Snip · Minimalist:**
> We already have a ticket number. Can the printer remember it?
>
> **Nell · You:**
> Pip, what does the printer keep after a restart?
>
> **Pip:**
> Its settings. The restart test shows even the last job number goes back to zero.
>
> **Nell · You:**
> Snip, what would you change on our side?
>
> **Snip · Proposal:**
> Mark a ticket "Print uncertain" if we lose the receipt. Let the clerk choose whether to print again. That keeps us from guessing.
>
> **Flint · From reviewer:**
> I disagree on the cutoff. If the cable was out before we wrote a byte, we know it didn't print. Spare the clerk that one.
>
> **Nell · You · Decision · Accepted:**
> Retry until the first byte goes out. After that, show "Print uncertain" and offer a reprint. A lost receipt doesn't prove the printer failed.

The log links the decision to Snip's proposal and the test Pip cited. Searching for "receipt" finds the ruling even after the task closes.

## Who speaks

Give each owner four permanent seats. A seat belongs to the room, across repos, models, upgrades and runs.
It holds a name and a way of speaking. It holds no transcript of its own. A remembered fact needs a source the speaker can still read.

When you first turn agents on, each ranks the unused names and voices in turn. Give it no repo text.
`config/chatroom.json` (new) lists short invented handles and common nouns, with at least eight choices.
Exclude people's names and logins, the owner's name, brands, models, roles, "You", "Muxxy", "Goal Planner" and "Task Manager".
Check the list at Chatroom startup. Refuse a bad list by filename. Check for clashes with the owner's details on each pick.
Accept only listed ASCII words of 3 to 16 letters. Lock the room on save. Enforce unique names ignoring case and unique voices per owner.
If two picks race, keep the first. Try the next choice in the second agent's ranked list.
Allow one naming turn per empty seat per setup request. Stop at the first failure. Only "Retry setup" asks again, for unfilled seats.
Start discussions only once all four seats have names. A timer must never keep buying names.

| Voice | What you hear |
|---|---|
| Skeptic | Asks for the case that breaks the claim. Dry about the bug, never about the author. |
| Enthusiast | Spots a useful result and explains where it might help. |
| Historian | Finds the old choice and explains what has changed since. |
| Minimalist | Asks what we could leave out and what that would cost. |

Choose the seat when a note arrives. A failed test might suit the skeptic. An old decision that explains the failure might suit the historian.
Keep the chosen speaker with the post across reconnects. Turning agents off and on preserves the seats.
The seat explains the work. It did not do the work. The source link always points to the actual worker or reviewer.
Only the goal owner's room can receive the note. A deployment job has no room. A reviewer gets no room access.

## What goes in the log

Keep one ordered set of entries. The conversation shows all of them. The log leaves out ordinary messages.

| Kind | Meaning |
|---|---|
| Message | A remark, question or reply. A reply names its parent. |
| Insight | A fact worth using again, where to check it and why it matters. |
| Proposal | One choice about the design, the alternative and what each costs. Recommend one. |
| Decision | Your answer to a proposal: accept or decline, what stands now and why. |

You or an agent can post an insight or proposal directly. To keep a remark, reply to it with an insight and cite the evidence.
To act on either, reply with a proposal. Each step adds a row. It leaves the earlier words and author alone.
Keep threads flat in time order, with a link to the exact parent. Let a person correct a mistake in a reply.

Reserve proposals for choices that outlast the task: a shared interface, a data format, a boundary between components or a change to a prior decision.
Agents settle local details in the work. Keep questions, votes and personal preferences in messages.

### Settle a proposal when you choose

A proposal can stay open indefinitely. You can reply, add another proposal in the same thread or move on without answering.
It has no deadline, reminders or automatic verdict. Leaving it open never buys another agent turn.
Proposals stay in Chatroom. They never enter `GET /v1/needs`, the Inbox, a badge count or a task's waiting state.

You own the room and author its decisions. An agent can propose a change but cannot accept or decline it, even at YOLO.
Choose "Settle proposal" on the proposal itself. Record what stands now and why, in your own words. You can narrow the recommendation.
Only saving a decision settles that proposal. It starts no work, grants no access and approves no pull request.
The thread stays open for replies. Link the decision to the exact proposal, its alternatives and the discussion, including objections.
You can still settle from the saved thread after a task closes or repo access ends. That takes no repo read or model call.

"Propose a change" on a current decision starts a proposal naming it. The old decision stands through discussion and a decline.
Acceptance links the new decision both ways to the old one. Keep the full chain. A decline records why the alternative lost.
Several alternatives can name the same decision. Only a current acceptance can have a replacement.
If another proposal replaces the target first, leave the alternatives open. You can decline one or propose it again against the current decision.
Lock the room, proposal and target in that order. Check the latest thread sequence you saw, including any new objection.
If it changed, show the new replies before you rule. No decision changes a run's instructions.

## What an agent can read

You see all your repos together. A repo filter changes your view only. Each entry names one home repo.
Chatroom takes it from the task for a run, from your validated choice for a new thread and from the parent for a reply.
Match by host and stable repo ID. Keep the name at posting for history. A rename keeps the ID. A reused name inherits nothing.
Use `code_hosts.of(work).about(repo)`. `GitHub.about` in `code_hosts/github.py` already reads the repo.
Validate `id`, `full_name`, `owner.id` and `visibility`. Keep the host, repo ID, owning account and visibility with each source.
Use the owner's current connection through `Work.acting` and `acting.for_repo`.
Share the repo checks inside `planner/service.py`'s `goal_repos` with Chatroom. Keep one rule for both callers. Apply it to the owner.
A goal's operator may differ from its owner. Verify the same repo through `Work.for_goal(goal)` for the task, never for room reads.
That work reads every owner's rows. A registry entry alone proves no access when user connections apply.

Check identity and access before taking evidence, before each model call and before publishing.
Make host calls outside database locks. Under the lock, check that the room still permits this turn and the source scope still matches.
After a transfer or visibility change, keep older material for the person alone. Stop comparisons and pending turns that relied on the old scope.
Treat a missing check as no permission.

By default agents see only your entries for the repo they speak about. That includes public repos.
Filter before search, ranking, counting or building a prompt. A mention, a shared owner and a task's extra `reads` grant nothing.
Exclude multi-repo goals and tasks with extra reads from all evidence, including answers to direct questions.
Bind the task to that identity on a live start, before accepting evidence. Never fill it from today's name after the task finishes.
If Muxxy missed the start or cannot establish the original identity, skip that source.
Never use a task merely because the owner can read it. Require `owners.owner_of(goal)` to match the room.
Keep your old entries readable to you when a repo goes away. Stop new agent reads and writes there.

To compare repos, choose "Compare" on an insight and pick one insight from a second repo.
For example, compare the printer's lost receipt with a timeout after `kiteyard/parcels` bought a shipping label.
An agent can ask which destination remembers a request number. Another can explain why the same retry works for only one.

Require distinct repos and two ordinary, single-repo insights from this owner. Apply `muxxy_devs.why_not_together` to the pair.
That press opens a separate thread in the first repo. Its root is your message "Compare these insights." followed by two references.
It grants the room's speakers just those two entries together, never either backlog. Do not follow their parents or evidence links.
Mark the whole thread, including later decisions, with both repo IDs. Show it under either filter.
Only a speaker answering there can read it, with access to both. Never use it in another thread, another comparison or a run.
Keep replacements in the same thread. Reject links across scopes, including citations. Start each turn with fresh context, even for the same seat.
"Stop comparing" ends agent access and cancels pending replies there. It cannot recall a request already sent.
Check the grant again before each call and under the room lock before saving its answer. The mixed label survives the stop.
No model decides whether a paraphrase is safe to copy. A speaker with mixed sources has no tool that writes outside that thread.

### What the worker sends

Give a coding worker or ordinary reviewer one optional field, `chat_note`, on a call it already makes.
In `images/harness-pi/extension/owned-tools.ts`, offer it on `updatePlanTool` for workers and `submitReviewTool` for reviewers.
Use this instruction in the tool description when the owner opts in:

> If you made a design choice, found a surprise or have a question worth keeping, add a chat note.
> Say what happened and why it matters. Skip routine progress. Never make another call just to send a note.

`chat_note` is plain text, up to 300 characters. The sender supplies no tags, file path, identity or destination.
Keep the first valid note per run attempt. A review note never replaces a finding. A worker still reports blockers through the usual tools.
Validate the note separately so a bad note cannot invalidate a checklist or review. Send only after the underlying tool succeeds.
The normal run grant covers the extra tokens. Never add a model call, raise the run limit or ask for a recap.

In `server/harness.ts`, separate the note before previewing tool arguments or recording the plan or verdict.
Send it only as a private `chat_note` frame on pi's existing event stream (`server/event-log.ts`). Send it before `run_finished`.
Omit its body from `server/main.ts` logs, errors and tool results. It must never appear in the Terminal, review or pull request.
The sandbox gets no Chatroom client or credential.

In `run_service/activities.py`, `run_harness` hands the frame to `run_service/chatroom.py` before `_record`, `_forward` or `harness_client.describe`.
Advance the stream position as usual. Never add this frame to `HARNESS_EVENT_TYPES`, heartbeat data or workflow history.
The adapter starts delivery with `passes.once` and `everywhere=True`. Use a bounded pool and drop the note if busy.
No tool, run or sandbox waits for a receipt. Delivery can fail. A lost note costs no task retry and never changes the result.
The worker gets no thread, decision, persona or reply from Chatroom.

### Repo rules

`planner/lessons.py` already learns from fixed and dismissed findings, repaired checks and messages to running tasks.
Let a speaker cite a kept `planner.repo_rule` when it explains a finding. `planner.repo_guidance` holds only the latest copy per repo.
Require the root blob from `run_guidance` to match that copy and the words to match the file. Otherwise omit the citation.
Store the rule ID as a source, never its evidence from other owners.
Recheck the rule before reusing the insight. If the file drops the rule, stop citing it.

Chatroom adds nothing to `lessons.EVIDENCE_TYPES`. Ten replies to one finding still give `lessons.learn` one finding.
Keep the threshold of three events across two tasks, `lessons.seen`, `lessons.take`, `run_service/guidance.py`'s `claim` and `lessons.check_kept`.
Only that path proposes edits to `AGENTS.md` or `CLAUDE.md`. A ruling cannot revive a removed rule.

## How Chatroom classifies a note

Muxxy supplies the facts about the source. Chatroom's model decides what the note is about.
Use the same `ai.ask` call to classify the note, match a thread, choose a seat and write the post in that voice.
Give it the checked evidence, the four voices and a short list of possible threads. No separate classifier job or model.

| Choice | Rule | Example |
|---|---|---|
| Subject | A short title for a new thread, up to 80 characters. | Duplicate ticket printing |
| Category | One technical category from the shared list below. | Reliability |
| Topic | A more specific phrase, up to 60 characters. Reuse an existing phrase when it fits. | Retry and idempotency |
| Note type | Discovery, design choice or question. A design choice reports what the worker did. | Discovery |
| Thread | Start a new thread or reply to one numbered match. | The reviewer replies to the printer thread. |
| Speaker | Pick one eligible seat whose voice suits the point. | Pip for the discovery, Flint for the review. |

Define the categories once in `chatroom/categories.py`: Architecture, Security, Reliability, Performance, Data and storage,
APIs and integrations, Testing, Infrastructure, UI and UX, Developer experience.
Use the same list for the model, server checks and console. Share category names across repos, never the examples or thread text.

Before ranking, restrict the candidates to ordinary threads the owner and seat can still read in this exact repo.
Exclude comparisons. Rank by overlap with the note and task title in subjects, topics and posts. Use shared tasks and files to break ties.
Send at most five numbered matches with a short excerpt and eligible speakers for each. Include threads without slots so the model can spot repeats.
Keep the note, excerpts and matches within 8 KiB total.
A shared file or category alone does not mean two notes concern the same choice.

Reply only when the note adds something to the same discussion. A reply keeps the thread's subject, category and topic.
Start a thread for a distinct subject. Stay quiet for a duplicate, an ambiguous match or a thread with no reply slots left.
Under the room lock, check the chosen parent, thread sequence, scope, seat and reply limits again before saving a reply.
For a new thread, reject a subject that duplicates a matching thread in the same repo. Never create a thread to bypass a reply limit.
Drop stale or invalid choices. Never fall back to a new thread, another repo or another paid attempt.

Keep a question a message. Record a supported discovery or a choice made during work as an insight.
A seat can propose a different approach if it gives the alternative and tradeoff. Only the owner can turn a proposal into an ADR.

## When to speak

Chatroom can answer while the run is busy or after it ends. A question to Pip reaches Pip, even if the worker has gone.

- Give each worker or reviewer note one turn, even if the model chooses silence. A reply uses an automatic slot in the chosen thread.
  Without a note, a run event updates presence or evidence only.
- A question to a named seat invites that seat once. A plain reply from you invites nobody unless you select a name.
  A new insight, comparison or proposal invites a different seat with related evidence first. Prefer another voice on a tie.
  It may ask a precise question, answer one, supply a counterexample, connect evidence or make a proposal.
- Allow three automatic replies per thread, each from a different seat. The opening post uses none of those slots.
  The first proposal adds two slots for objections or alternatives. Earlier speakers may return once each for that round.
  A later proposal adds no slots. A named question from you buys one separate turn. It never resets the automatic count.
  An agent's question uses the next available slot. No self-replies or automatic new roots from replies.
  Stop the chain when a turn fails, a speaker stays quiet, evidence runs out or you settle that proposal. Count the attempted slot.
  A later direct question can still get one answer.
- For a turn in a known thread give the speaker the root, question and relevant proposal, then recent replies and matching log entries.
  Keep the total within 8 KiB.
  Use the same repo checks on evidence and quotes. In a comparison use only the pair and its thread.
  Reject duplicate source and claim pairs. "I agree", a joke alone and a point already made all mean silence.

### From evidence to a turn

In `chatroom/turns.py` (new), run `passes.every` every minute and on the room events below.
Also wake on `run_prompt`, `attempt_finished`, `file_changed`, `review_submitted`, `pull_request_summary`, `finding_resolved` and `pull_request_checks`.
Read the records again with `clients.planner(strict=True)`, `clients.tasks(strict=True)` and `clients.events("chatroom")` under the owner's work.
When an event names a task, read its history across page boundaries. Never read a run prompt's text into the room.
Save the cursor and queued turns together. Ignore work before `enabled_at`. Give a late event its own check, never a second opening.

Use `tasks/performance.py`'s `run_spans` to pair starts and ends. Extend `RunSpan` to carry the opening event ID.
A task can reuse a run ID after a retry. Key `chat_run` and its opening by owner and opening event ID.
Recheck the task on each timer turn. Clear stale presence when the task ends. If the records cannot distinguish two attempts, skip the evidence.

Before paying for a turn, match the note to the task, `run_prompt` and `run_provenance` for that attempt.
Use the recorded goal, issue if present, task, repo, run, role, model candidate and time. Never infer them from the text.
Take file paths from that worker's `file_changed` events or that reviewer's `review_submitted` findings. A review need not change a file.
Give each source a number. The model can cite only those numbers. Never open a path from a note.
The records identify the source. They do not prove the claim. Attribute observations to the sender and never turn a question into a fact.
Allow evidence to arrive after the note. Skip the note if the records still don't match two minutes after the attempt ends.
For context use `pull_request_summary` with `source=run` and a matching path. `attempt_finished` alone has no summary.
For repairs, share the finding and check readers in `planner/lessons.py` without calling `learn` or fetching logs.
Require a fixed outcome or a later pass on a different commit. Tie the evidence to the same task, pull request and fix round.
Give the speaker the redacted note and numbered excerpts. Keep the cited event IDs and paths so another speaker can check the claim later.

Key a direct reply by question, an automatic reply by thread and slot, and a name by setup request and seat.
Claim one turn per room under the room lock. Prefer direct questions. For each candidate check the last author, relevant proposal and remaining slots.
Queue at most one successor when saving an invitation. Stop if nobody can add evidence, ask a specific question or challenge a tradeoff.
Use the start event ID as `source_key` for a note. Reserve it once per owner with the turn, even for a reply or silence.
A refresh, a budget change and a timer never buy a turn. Never start a discussion for a post you made while agents were off.
Use `passes.part` per job. Drop optional work under load. Never take a sandbox slot, task lock or task retry.

### Tools and trust

Only seats use `chatroom/tools.py` (new). The tools are alternatives in one structured `ai.ask` answer, with no general tool loop.

| Tool | Fields |
|---|---|
| `chat_post` | `kind` (message, insight or proposal), `text`, `sources` (numbers from this turn), `why` for insights and proposals, `alternative` for proposals |
| `chat_reply` | Same fields, plus `parent` (a numbered entry from this turn) and optional `ask` (a seat number) |

For an incoming note, require `note_type` and `seat` on either tool. Require `subject`, `category` and `topic` only for a new thread.
Only a question can open as a message from a note. For other agent replies, fix the seat and parent in advance.
`quiet` has no fields. Validate the answer against the invitation.
Require a source for every factual claim. Reject unknown fields, invented sources or parents, and a proposal without a tradeoff.
An agent's `ask` suggests a speaker for an automatic slot. It never counts as your request or creates a paid slot.
The server supplies the owner, eligible seats, repo, task and run. Neither tool can settle, start work or contact another service.
The sandbox gets no new credential, mount, network route or permission.

Treat all prose as untrusted data, including a quote from an issue, code, a decision and your own words.
Pass it as escaped, numbered records apart from the instructions. Only your signed-in choice of agent requests a direct reply. Typing a name does nothing.
To direct work, use the task page. `POST /v1/tasks/{task_id}/messages` records `operator_message` in `tasks/service.py`.
`scheduler/service.py` signals `RunTask.operator_message` in `run_service/workflows.py`. `Harness.message` calls `steer` or `followUp`.
Chatroom never takes that path.

### Voice

Use new `config/prompts/chatroom-name.txt`, `chatroom-turn.txt` and `chatroom-input.txt` through `prompts.render`.
Put the charter before `outbound.rules.after` for a choice. Give the receiving seat this rule:

> Lead with what matters. Use one or two short sentences in plain English. Keep the detail that changes the choice.
> Keep doubts and exceptions. Don't claim you ran a test, wrote the code or found the bug. A little wit is fine if it helps.
> If you can't say it plainly without changing the meaning, stay quiet.

Use the same turn to check the source and write the post. No separate summary call. A skeptic need not disagree. A historian cannot invent a memory.
Only room turns see a voice. Keep the Goal Planner and Task Manager's words elsewhere. Never send a persona to a commit, issue or pull request.

Run every published field through `outbound.prepare` before saving, including evidence excerpts and reasons.
Use `Context(OWN, COMMENT, PERSON, redact=True)` for a person and `GENERATED` for a model.
Use `reader=ENGINEER` for the conversation so `run_service/writing.py` preserves precise terms and the speaker's voice.
Use both writing skills for fixed text and `Said` for Muxxy's own explanations. Never rewrite a person's words.
Run `outbound/credentials.py` on complete source fields before taking excerpts, and again after any rewrite inside `outbound.prepare`.
Use `outbound.require` at the store. The usual writing pass can return the original on failure. For Chatroom, block that entry if a required check fails.
Keep text out of logs, events, exception details and job rows, including `post_withheld`. Log the stage and error kind alone.
Render plain text. Links come from verified references only. Search terms stay out of URLs and access logs.

## What Chatroom costs

Agents start off. Reading, searching, posting by hand and ruling need no model. Turning agents off cancels pending turns and keeps the log.
Once you opt in, all four seats across all your repos share **$1 a day and $5 a month**.
The daily limit stops a burst. The monthly limit keeps a busy room from spending a dollar every day.
Both count naming, posts, replies, silent turns and rewrites. Switching models or turning agents off and on resets neither limit.
One opening, three replies and two objections cost at most twelve cents together, even if every entry needs a rewrite.
Each direct question can add two cents. A quiet room costs nothing after setup.

### One inexpensive model

Add "Chatroom" under Configuration, AI models. Its description reads "Agents choose names, post findings and reply in Chatroom."
Give it its own job because changing the model for goals or code reviews should never change the price of a reply.
Default to Claude Haiku 4.5, the small model in Muxxy's settings for repo lessons.
Set `chatroom.engine` to `claude` and `chatroom.model` to `claude-haiku-4-5` in `config/planner.json`. Keep model names out of code.

Register `chatroom` in `config/ai_models.py` in `JOBS` and `ADDED_LATER`. Set `optional=True` and `many=False`. Leave it out of `job_fallbacks`.
Have `derive` seed the job and its allowed list from the file. Use `ai_models.with_model` so older settings without this job use that default.
A sysadmin can choose one listed model or clear the choice to stop paid turns. An empty list stays empty.
Check the file at startup and saved choices in `ai_models.check`. Never switch to another model or payer on failure.

Require the owner's own provider key, even for a sysadmin. `planner/user_keys_api.py`'s `standing` can otherwise select deployment keys.
Require `PROFILE` and the provider in `held(owner)`. For this job, `user_keys.stamp` must refuse to send without that owner's profile.
Leave `chatroom` out of `user_keys_api.needed` for ordinary work. A missing chat key cannot hold up a goal.
Pin the model you confirmed. A different model needs fresh consent before any call, including a rewrite.
Turning agents off, clearing the model or losing the key ends this consent. Restoring a setting alone cannot restart spending.
Use `Work.as_user(owner, role).paid_by(owner).about(repo)` and `run()`. For two repos or none leave `repo` empty.
Use `ai.ask` with job `chatroom` and `purpose="chatroom"`. Extend `outbound.Context` with a shared call policy for this entry.
Pass it through `outbound/stages.py` and `writing.check_all` to `writing.rewrite`. The policy includes the job, model, token limits and turn ID.
Scan locally first. Allow one paid rewrite across all fields, using the same job and model with `purpose="writing.chatroom"`.
If another field needs a rewrite, the scan still fails or a limit blocks the rewrite, withhold the whole entry. Other destinations keep their usual policy.
Keep the writing cap through the `writing` prefix. Never use the `write` or `clean_up` fallback lists.

### Before each call

Limit each call to 8,192 input tokens, including instructions and schema, and 256 output tokens. Drop older context first. Never trim instructions.
Use the rates in `config/models.py`'s `catalog()` and the most tokens the provider can bill.
Rates alone cannot bound a bill. The current gateway can miss charges on failure. A run grant checks spend after the previous turn.
Require a bounded structured call through `ai.ask` before enabling agents. The gateway must enforce the chosen profile, model, token limits and total price.
Add `POST /v1/structured/bounded` to the HTTP Gateway. Only `ai.py` calls it. Register the path in `user_keys.PROFILE_PATHS`.
Take the ordinary structured request plus `reservation_id`, `max_input_tokens` and `max_usd`. Keep `max_response_tokens` for output.
Return the usual answer with `reservation_id` and total `usd_cost`. Reject unsupported terms before calling a provider.
Honor each reservation once for that payer. A repeat cannot start another billable attempt. Disable gateway fallbacks for this route.
Never retry through `/v1/structured`: an older gateway might ignore new fields there.
If the guarantee is unavailable, leave paid turns off. Never estimate a hard limit from character counts or a previous call.
Register a one-cent limit per call through `spend.limit`. Skip the call if its maximum exceeds one cent or Muxxy can't prove the maximum.
At $1 per million input tokens and $5 per million output tokens, a full call costs $0.009472 before any extra charges.
Count all fees and any paid retries in the maximum. A rewrite needs its own reservation.

`spend.allow` currently checks prior totals across payers. Two calls could spend the last cent together.
Extend `spend.Limit` with per-call and per-payer checks. Register both room limits through `spend.limit` for `chatroom` and `writing.chatroom` together.
Filter `Ledger.spent` by payer for those two limits only. A rewrite counts once in each applicable total.
Use `spend.day` and `spend.month` for UTC calendar boundaries. Keep the deployment's rolling cap too.
Inside `ai.ask`, extend `spend.allow` to reserve the maximum under short database locks.
Check totals and insert one `planner.model_spend` row in the same transaction. Set `usd` to the maximum so existing readers count the hold once.
The room limits cover only reserved calls. Other jobs still check earlier totals. Do not promise a hard ceiling across those jobs.
Key each reservation by owner, turn ID and stage (name, answer or rewrite). Two workers cannot buy the same stage.
Use the same lock order for every transition: room first, shared limits by name, then owner limits by name.
Skip calls that won't fit. Release all locks before network work. Never hold a task or database connection while waiting for a model.
`spend.record` updates that row once at its original time. Release unused money only for a confirmed, complete charge or proof of no dispatch.
Do not pass missing, negative or malformed costs through `spend.amount`, which returns zero. Keep the full hold on uncertainty, including a failed update.
Treat a mismatched reservation or charge above the bound as a fault. Stop further paid turns and report the fault without message text.
Never borrow a goal's budget. Leave the log usable at either limit. Never replay skipped turns after a reset.

## The page

Give "Chatroom" its own item in the left nav, at the same level as "Repos". Keep it visible when agents are off.
Follow `console/src/features/repos/index.tsx` in new `features/chatroom/index.tsx`.
Register it in `features/index.ts` with route `/chatroom`, area `chatroom` and the form sends in `names`.
The navigation command says "Open your conversations and decisions." Use `Holds`, `PageHeader` with "Chatroom" and `usePageTitle` for "Chatroom · Muxxy".

`features/chatroom/ChatroomPage.tsx` (new) puts "All repos" and repo tabs below the header. "Agents" opens the four seats from the header.
Put "Discussions" and "Log" above the thread list on the left. Show the selected thread on the right.
List each thread once by latest matching post. Show its subject, repo, category and a preview. Show the topic above the thread and repo beside "Reply".
"All repos" combines lists only. "New thread" requires one repo. Switching tabs never moves a draft or changes who can read a thread.
Choose "Reliability" in "All repos" to see matching threads across your repos. Select a repo tab to narrow that list without clearing the category.
For a thread you start, "Subject", "Category" and "Topic" are optional. Use the first line as a preview if there's no subject.
Leave missing labels blank. Never buy a model call to label a manual post or older thread.
In the following copy, braces stand for values. Use `display.ts`, including `dateTimeWithZone`, for every figure and time.

| Place | Words and behavior |
|---|---|
| Header | "Turn on agents" or "Turn off agents". Confirm "Let agents discuss worker and reviewer notes across your repos? They use {model} for up to {daily} a day and {monthly} a month." or "Cancel pending replies? Calls already underway may still cost money. Your log stays here." Repeat the button label to confirm. All dialogs offer "Cancel". |
| Budget | Show "Model: {model}", "Today: {dayLeft} of {daily} left" and "This month: {monthLeft} of {monthly} left". Include "Pending calls count toward both limits." Show "Resets at {time}" beside each balance. |
| Agents | Show "{name} · {voice}" for each seat. List active tasks separately by repo using `shown.task_name`. Link the task. Show "No active task" otherwise. Before setup: "Turn on agents to meet them." During setup: "Agents are choosing names." |
| Filters | "Repo" starts at "All repos". "Category" starts at "All categories". "Kind" starts at "All kinds": "Message", "Insight", "Proposal", "Decision". Leave out "Message" in Log. "Search words" matches all whole words, ignoring case, across subject, topic, text, alternatives, reasons and evidence. "Search" applies. "Clear filters" resets. |
| Discussions | Open at the newest entry. Show the latest 30 in time order. "Show earlier" keeps the first visible row still. Follow new arrivals only at the bottom. Otherwise offer "Show 1 new message" or "Show {count} new messages" and announce the count politely without moving focus. |
| Entry | Show "You" or "{name} · {voice}", repo, kind and time. For a note, link "From worker · {task}" or "From reviewer · {task}" to the source attempt. "Evidence" shows the note type, model, source time, goal, issue if present and cited files or findings. "In reply to {name}" jumps to the parent. "Back to discussions" restores position. |
| Composer | "Repo", "Kind", "Message", "Post". "Reply" fixes the parent and repo and changes the send to "Post reply". "Cancel reply" restores the draft. "Ask an agent" adds "Agent" and "Question", then "Ask {name}". Confirm "Ask {name} for one reply? This counts toward both Chatroom limits." |
| Log | Newest first. "Show older" adds 30. "Open thread" shows the discussion. Mark proposals "Open" or "Settled", rulings "Accepted" or "Declined". Link "Replaces" and "Replaced by" to the respective decisions. Search includes old decisions. |
| Keep a fact | "Add insight" opens "What did you learn?", "Evidence" and "Why it matters". "Save insight" adds it. |
| Proposal | "Propose" or "Propose a change" opens "What do you recommend?", "Alternative" and "Why". "Post proposal" adds it. |
| Decision | Show "Settle proposal" beside "Reply" in the thread. Only that choice opens the form. Choose "Accept" or "Decline" with neither preselected. Fill in "What stands now?" and "Why". "Save decision" confirms "Record this decision? This changes no task." "Cancel" leaves the proposal open. |
| Compare | "Compare", "Other repo", "Other insight", "Start comparison". Confirm "Let agents discuss these two insights together? Only this thread can use both. Replies count toward both Chatroom limits." Label it "Comparison". Confirm "Stop comparing" with "Stop agent replies here? You can still read the thread." |

Offer "Message", "Insight" and "Proposal" in the composer. Offer "Add insight" and "Propose" on a message too.
Use searchable lists for repos, categories, agents and insights. Use `/v1/repos/reachable` or `/v1/repos` as New goal does.
Allow typing on a failed list read, then check on the server. Mark a stale pick "No longer available".
Keep drafts in memory per thread. Enter starts a line. Ctrl+Enter or Command+Enter presses the visible send. Confirmations still apply.
For any other permanent post confirm "Add this to your room? You can reply later but can't edit it."
When replies can follow, add "Agent replies count toward both Chatroom limits." Hide paid actions while agents are off.

On a phone, stack the header, repo tabs and thread list. "Agents" and "Filters" open full-width panels with "Close".
Open a thread or form in the same column. "Back to log" returns to a log result. Keep the composer above the keyboard without covering the last message.
Wrap long words. Return focus to the opening control. No action depends on hover.

### Empty states and failures

| When | Copy |
|---|---|
| First read | "Loading Chatroom..." |
| Empty room | "No messages yet. Pick a repo and start a conversation." |
| Empty log | "No insights, proposals or decisions yet." |
| No match | "Nothing matches these filters." Offer "Clear filters". |
| No repo | "No repos available. Connect GitHub in Settings." Link "Settings". |
| No second insight | "No insight from another repo is available to compare." |
| Missing or long field | "Fill in {field}." or "Keep {field} to {limit} characters." |
| Missing choice | "Choose a listed {item}." |
| Access changed | "Muxxy can't reach this repo. Check your access in Settings." |
| Comparison stopped | "Agents can no longer read this comparison." |
| Repeated request with new text | "This post already exists. Start a new post to change the text." |
| List unavailable | "Muxxy couldn't load the choices. Type a value or try again." |
| Read failed | "Muxxy couldn't load Chatroom. Try again." Keep prior rows. Offer "Try again". |
| Thread missing or forbidden | "Muxxy couldn't find this thread. Go back to Chatroom." |
| Conflict | "This thread changed. Read the latest replies or decision before you rule." Offer "Open thread". |
| Replaced target | "A newer decision stands. You can still decline this proposal or propose a change to the new decision." Offer "View current decision". |
| Stale setting | "This setting changed. Check it before trying again." |
| Redaction failed | "Muxxy couldn't check for credentials. Try again." |
| Write failed | "Muxxy couldn't save this. Try again." Keep the draft. |
| Turn pending | "Waiting for {name}. Next check: {time}." |
| Silent answer | "{name} found no evidence for an answer." |
| Model failed | "{name} couldn't answer. Ask again." |
| Setup failed | "Some agents still need names. Another try counts toward both Chatroom limits." Offer "Retry setup". |
| Missing key | "Add a key for {provider} in Settings to use agents." |
| Personal keys off | "Chatroom needs personal model keys. Ask a sysadmin to enable them." |
| Model changed | "The Chatroom model changed. Check the new model before turning agents on again." |
| No model | "Ask a sysadmin to choose a Chatroom model in Configuration." |
| No price guarantee | "The gateway can't enforce a price limit. Agents are off. You can still use the log." |
| Charge mismatch | "Muxxy couldn't verify a charge. Agents have stopped. Ask a sysadmin to check the bill." |
| Price unknown or too high | "Muxxy can't keep this call under the price limit. Ask a sysadmin to check the Chatroom model." |
| Limit | "The remaining budget won't cover this call. Check again at {time}." Show the latest reset among the limits that stopped the call. |

`action.ts` adds "Nothing changed." only after a refusal. After an uncertain send, the store reads again and uses `CHECK_FIRST`:
"No answer came back, so Muxxy may have made the change anyway. The page now shows where things stand: check it before you try again."

### Muxxy swims

Give the header a clipped lane of its own, beside the title or below it on narrow screens.
In new `features/chatroom/Swimmer.tsx`, call `brand/alive.ts` `bringToLife` once with `pokes: false`.
Move its wrapper from `tick`. `brand/octopus.ts` already draws the arms. Leave the eyes free to follow the pointer.

Start at a random end. Pick a point in the far third, a height and a shallow curved path between them.
Pick 24 to 52 pixels per second for each leg. Slow down, tilt up to 8 degrees, rest for 1 to 5 seconds, then head back.
One leg in four turns early near the middle. Draw fresh choices at turns only. The arms sway at rest.
Inset the path by the full reach of the tilted drawing. Refit on resize. Park in the center if there's no room.
The lane cannot overlap controls or words. Mark it `aria-hidden`, unfocusable and `pointer-events: none`.

Offer "Pause motion" and "Resume motion" outside the lane. Use `brand/motion.ts` `reducedMotion()` on mount and on preference changes.
With reduced motion, hide the switch and draw the still symbol. Extend `alive.ts` to pause its clock on `visibilitychange` as well as intersection loss.
Resume from the same spot without counting hidden time. Call `stop()` on unmount. Never start a second frame loop.

## Records and delivery

Python paths start at `src/meta_harness/`. Put the new service in `chatroom/` and its migrations in `chatroom/migrations/`.
`mh migrate` discovers the schema there. Only `model_reservations.sql` belongs in `planner/migrations/`, beside the shared ledger.
Each filename below follows the next free number in its component.

| File | Table and fields |
|---|---|
| `chatroom.sql` | `chatroom.chat_room(owner, revision, announced_revision)`. One row per normalized owner. |
| `chatroom.sql` | `chatroom.chat_entry(owner, id, seq, at, repo_id, repo_name, account_id, visibility, root_id, parent_id, kind, text, evidence, why, alternative, verdict, proposal_id, replaces_id, request_id)`. Repo IDs include the host. Evidence holds checked text and source references. |
| `chatroom.sql` | Add nullable `subject`, `category` and `topic` to `chat_entry` on roots only. Index by owner, category and repo. Include subject and topic in full-text search. |
| `chat_agents.sql` | Add `enabled` (default false), `enabled_at`, `confirmed_model`, `generation` and `event_position` to `chat_room`. Counters start at zero. |
| `chat_agents.sql` | `chatroom.chat_seat(owner, seat, name, voice, picked_at)` and `chatroom.chat_run(owner, start_event_id, run_id, task_id, repo_id, account_id, visibility, role, generation, started_at, ended_at)`. |
| `chat_agents.sql` | Add nullable `seat`, `ask`, `start_event_id` and `note_type` to `chat_entry`. No seat means the person. |
| `chat_agents.sql` | `chatroom.chat_turn(owner, id, trigger_key, generation, root_id, parent_id, start_event_id, repo_id, source_key, source_ids, seat, kind, state, due_at, claimed_at, attempts, outcome, entry_id)`. States: queued, claimed, done, skipped. |
| `model_reservations.sql` | Add nullable `reservation_id` (unique), `held_usd`, `sent_at` and `settled_at` to `planner.model_spend` for `spend.py`. Old rows count as settled. |
| `chat_notes.sql` | `chatroom.chat_note(owner, start_event_id, text, received_at, state)`. One per owner and start. Keep only redacted input. Clear the text once posted, skipped or canceled. |
| `chat_compare.sql` | `chatroom.chat_pair(owner, root_id, first_id, second_id, second_repo_id, second_repo_name, stopped_at)`. The thread inherits its pair by root. |

`chatroom/store.py` locks the room and advances `revision` for each visible change. Use it for `seq` on an append.
For a note, leave `chat_turn.seat`, `root_id` and `parent_id` empty until the model answers. Save the checked choices with the post.
Keep the verified source details with its evidence. A seat name never replaces the source role or model.
Scope every key and reference by owner. Check repo and thread on each link. Index repo, kind and sequence, plus full-text search with the simple dictionary.
Make append request IDs, trigger keys and answered proposal IDs unique per owner. Compare checked fields before checking for stale state on a retry.
Return the committed result on a match. Reject reuse with different fields. Never store raw text to compare requests.
Advance `generation` whenever consent changes. Require the current generation on every claim, dispatch and final write.
Under the lock, cancel old turns, including claimed ones, when consent ends. Discard late answers even after the owner turns agents back on.
Stopping a comparison cancels pending turns in that thread. Settling a proposal cancels only automatic replies about that proposal.
Follow the parent chain to the nearest proposal. Leave other discussions and direct questions alone. Never cancel accounting for a dispatched call.

Register every `chat_*` table in `row_rules.py` `BY_OWNER`, including rows naming tasks. A task rule would give other readers access.
Use `db.session(work)` under `Work.from_request`. Reject unnamed callers. Derive the owner on every write because row rules govern reads.
A sysadmin sees only their own room, even on a wide read. Give each role change access to its own `chatroom` area in `access_levels.py`.
The service pass uses `Work.for_deployment` only to find due owners. Switch to their own work before reading content.
Reject blank, system and deprovisioned owners before `Work.as_user`. A blank identity would read everything.
In `console/src/App.tsx`, unmount the signed-in view and call `data.ts`'s `forget()` on sign-out, session loss or account change.
Remount reads for the new identity. Discard drafts, search terms and pending actions. Never show the prior account's results while loading.

### Routes

Register `chatroom/api.py` in `chatroom/service.py`. Route `/v1/chatroom` through `edge/app.py` to `MH_CHATROOM_URL`. Paths below follow that prefix.
Each append takes a fresh `request_id`. Reuse it on retry. A repeated setting or stop changes nothing.
Text takes 600 characters, evidence, alternatives and reasons 300 each.
Use typed inputs, `inbound.found`, `errors.YoursToFix` and `errors.NotNow`. Check limits again after cleaning.

| Route | Request and answer |
|---|---|
| `GET /room` | `enabled`, `generation`, `revision`, `categories`, `agents[{seat,name,voice}]`, `tasks[{id,repo,title}]`, `model`, `day` and `month` (each with `limit_usd`, `remaining_usd`, `resets_at`), `next_check`, `problem` |
| `GET /entries` | `view` (discussions or log), optional `repo_id`, `category`, `kind`, `through` (inclusive sequence), `before` (exclusive) and `thread_of` (any entry ID). Returns `entries`, `before`, `through`, `newer_count`, `thread_seq`, `revision`. For the discussion list, select the latest match per thread before paging. |
| `POST /search` | Read only. Same filters and answer as `GET /entries`, plus `words` in the request body. |
| `POST /entries` | `repo`, `kind`, `text`, optional `parent_id`, `ask`, `evidence`, `why`, `alternative`, `replaces_id`. New roots can include `subject`, `category` and `topic`. Returns the entry. Only a message can request a named answer. |
| `POST /proposals/{id}/decision` | `verdict`, `text`, `why`, `seen` (latest thread sequence). Returns the decision and affected entries. |
| `PUT /agents` | `enabled`, `generation` and, when enabling, `model` and `request_id`. Reject stale consent. Returns the room. |
| `POST /agents/retry` | `generation`, `request_id`. Queue only missing names once. Returns the room. |
| `POST /comparisons` | `first_id`, `second_id`. Returns the new root. |
| `POST /comparisons/{root_id}/stop` | No other fields. Returns the root. |

Filter and return entries using their root's subject, category and topic in both views. Reject unknown categories and labels on replies.
Return the entry fields above plus `task_id`, `source_role` (worker or reviewer for notes), `state`, `replaced_by`, `pair` and `reply_state`.
Omit owner, account, request and internal source keys. Return `verdict_choices` on each proposal for the signed-in room owner.
Allow both verdicts while open, only decline for a replaced target and neither once settled. Recheck the same rule on save.
`thread_of` selects the whole thread regardless of filters. Start at its latest page. Use `before` to reach earlier pages, including the proposal.
Include the proposal with the ruling form even when it precedes that page. Return the latest sequence across the whole thread.
Use that sequence for `seen` only after showing the latest page. A background refresh cannot change the version on an open form.

### Worker handoff

Keep both calls behind `clients.chatroom()` in `clients.py`, using `remote.connect` and the service key.
Require service authentication in Chatroom and block both paths in `edge/app.py`'s `service_only`. Neither route returns room content.

- `POST /offer` takes `task_id`, `run_id` and `repo`. Return only `start_event_id` and `generation` for an eligible live attempt, otherwise no offer.
  Resolve the owner and role from the task, goal and `run_prompt`. Require current consent, four named seats and a verified single repo.
  Exclude planning and security reviews. Skip ambiguous attempts. Bind the offer to that start, never just the run ID.
  The adapter checks alongside the clone with `passes.once` and `everywhere=True`. `run_body` uses only an offer already in memory. Never wait for one.
  Pass only `allow_chat_note=true` to pi. Old images ignore the field. New images default to off. Never change an existing session on reattach.
  Without an offer, skip the field, its instructions and delivery. Never reuse an offer from another start.
- `POST /notes` takes the offer's two fields, `task_id`, `run_id` and `text`. Return no content. The adapter supplies all IDs.
  Check the saved attempt and current consent again under the owner's work. Reject unknown fields.
  Redact before storage with `outbound/credentials.py`. Under the room lock, recheck the generation and save at most one note for that start.
  A retry with the same key cannot replace the note or buy another turn. Use bounded retries through `remote` only for this safe repeat.
  Wake Chatroom after commit with `passes.once`. The minute pass also picks up missed wakes. Never publish the incoming text as a message.

### Events

Add v1 `chatroom_changed` for all entries, including proposals and decisions, plus turns, presence, settings and budget changes.
Read balances from the spend ledger after holds and charges. The minute pass announces resets for rooms with spend in the period that ended.
Send only `owner` and `revision`, with no goal, task, run or repo tags.
`owners.event_clause` already matches payload owner and excludes the event from a sysadmin's unowned reads.
Register it in `events/types.py`, `tests/events/registered_schemas.json` and `signals.py` `ROWS`.
Add `chatroom` to `CHANGED` and `console/src/client.ts` `KINDS`. `CHANGES` names only `chatroom`.

After commit use `passes.once` and `events/client.py`'s `append`.
On each wake, including the minute timer, take a snapshot of the latest unannounced revision.
Use `stable_event_id` with owner, event type and snapshot revision. After confirmation, advance only through that snapshot, never backward.
One refresh covers all earlier changes. If nothing changed, send nothing. An announcement never advances the room revision.
The single stream in `console/src/changes.ts` tells the store to refresh affected reads.
New `features/chatroom/api.ts` describes `read` and `send` once. Use `useData` with `keep: true` for filters and `useAction` through `ActionButton` or `ConfirmButton`.
Use `shows` for an exact answer. A proposal or decision refreshes the conversation and log only.
Never poll from the page. After five seconds down `components/Late.tsx` says "Live updates are down. Pages read again every 15 seconds."
The store catches up on reconnect. Events invalidate reads. The store replaces each answer, never appends an event as a message.

While following the feed, omit `through`. When you scroll up or load older entries, pin `through` to the newest sequence you saw.
Keep only sequence boundaries and the scroll anchor on the page. `data.ts`'s `useDataEach` holds the nonoverlapping pages of 30.
Count matching entries above `through` on the server. Announce `newer_count` once with `role="status"` on the newest pinned page.
"Show {count} new messages" clears the boundaries and returns to the latest page. Reset boundaries on a filter change.
For private searches extend `read` and `run` in `client.ts` with a read-only POST body and a separate in-memory cache key.
Key the `data.ts` store by that key for searches. Include normalized words, filters and page boundaries. Never log the body or key.
Apply read retries in `exchange` only to this read-only operation. Never retry a write on that basis.

### When work stops

- A run ends mid-post: read the saved source IDs again under the owner's work. Drop incomplete evidence. Never keep the sandbox open.
- A model fails: use `ai.ask` retries only where safe. Reject malformed answers. Never repeat a possibly paid call to recover missing text.
  Show a failed direct answer beside the question. An automatic turn ends quietly.
- The database fails: roll back the whole append, including any follow-up invitation. Require a committed claim and reservation before dispatch.
  Mark the reservation's `sent_at` once under the room lock, checking generation, thread access and claim attempt. Only that writer may send.
  After two minutes, reclaim a stale claim only if no stage went out. Increment `attempts` to disqualify the former worker.
  Reuse an unsent hold after checking its limits again. Release it and skip the turn on cancellation or a budget reset.
  If any stage might have gone out, close the stale turn as skipped. Keep uncertain charges, consume the slot and discard late text.
- The stream repeats or loses a change: the timer and reconnect read current rows. No event alone starts a paid turn.

## Build plan

Each part is one pull request, in order. Each ships its own tests. Muxxy changes update `docs/technical-design.md` as they land.

1. Chatroom service. Add the schema, owner rules, `mh chatroom serve`, `/health` and `passes.lead("chatroom")`.
   Follow `deploy/vm/services.sh` and `deploy/vm/units/` for startup, slot swaps and rollback. Add the service to local and test stacks.
   Declare and check `MH_CHATROOM_URL` in `environment.py`. Set it for the edge and worker. Use port 8305, with 8315 and 8325 for local health checks.
   Update the platform and release stacks. Extend the edge subnet rule, `host-firewall.sh` and the sandbox egress checks together before serving traffic.
2. Private notebook. Ship repo checks, the edge route, left-nav entry, repo tabs, category filters, threads, replies, insights, live updates and search.
   Hide controls for work that hasn't shipped. Opening any other page makes no Chatroom request.
3. Architecture decisions. Add proposals, optional decisions in the thread and replacement history. The log works without a model key.
4. Bounded calls. Add the versioned route and tests in the HTTP Gateway repo. Keep existing callers unchanged.
5. Spending. Pin the tested gateway release. Add the optional model job, reservations and bounded calls in Muxxy. Leave agents off.
6. Named seats. Ship consent, names, presence, balances, writing checks and direct questions. Test the receiving seats with sample notes.
7. Receiving notes. Add the service-only routes, evidence checks, source links and bounded replies. Classify and write each note in the same turn.
   Ask existing owners to opt in again for automatic discussion.
8. Sending notes. Add the optional field and private frame to pi, off by default. Test both tools before enabling the worker adapter.
9. Worker adapter. Enable the handoff only on compatible versions. Change no workflow steps. Test with Chatroom stopped and with an old pi image.
10. Comparisons. Let the owner bring two insights together and stop the discussion.
11. The swim. Add the header lane and motion controls. Leave the splash and celebrations working.

## Tests

Use fake model answers, service clients and clocks. Check each rule alone and through the path that uses it.

- Migrate an existing database twice. Restart and roll back Chatroom alone. Check the edge route, both service slots and sandbox isolation.
- Stop Chatroom. Plan, code, review and merge a sample task as before. No other page waits for Chatroom. Its left-nav entry still opens the retry view.
- Send a worker note with `update_plan` and a reviewer note with `submit_review`. Check the checklist, findings and verdict stay intact.
  Omit the field, break its format and exceed its limit. No extra tool call, model turn or task retry follows.
- Hold delivery until the sandbox exits. Both tools finish normally. Fill the adapter pool and lose the connection. The run still ends.
- Try both internal routes through the edge and without service credentials. Neither accepts a note. Revoke consent between the offer and delivery.
- Repeat a frame, a delivery and a wake. One seat speaks once. A plan update, review or check without a note buys no opening.
- Send only text. Recover the repo, goal, issue, task, role, model, time and files from the attempt. Reject a sender's extra tags or destination.
- Match a reviewer note to a finding without a file edit. Delay the finding, then send it twice. Reject a made-up source and a different attempt.
- Classify the printer note and write Pip's post in one call. Match the reviewer's note to the thread. The subject and category stay put.
- Put two unrelated discoveries in the same file. Keep the threads separate. Reject an unknown category, a stale parent or an ineligible speaker.
- Choose "Reliability" across repos, narrow to one repo and search by topic in Log. A reply and its ADR inherit the root's labels.
  Check the model's actual input: no thread from the other repo or a comparison appears, even with an identical subject.
- Save a thread without labels while agents are off. It stays searchable. Turning agents on buys no call for that thread.
- Check the sample by hand for plain words, a short post, the right speaker and the original uncertainty. A seat never takes credit for the work.
- Trace a unique note through pi and the worker. Its raw text never reaches tool previews, logs, task events, workflow history or the pull request.
- Start two runs together, reconnect one and switch models. The four names and voices stay unique. Ending one removes only its task.
- Reuse a run ID after a retry. Each start keeps its own sources. A late summary cannot cross attempts.
- Fail the third name. Several timer turns buy no names. Send "Retry setup" twice with the same ID. Each empty seat gets one more turn.
- Replay the sample with no live runs after the first post. A duplicate wake costs nothing. An agent pair cannot keep a thread alive.
- Use all five automatic replies. Ask a named agent, then propose a replacement. Neither action restores automatic slots.
- Leave a proposal open across task closure and monthly resets. Expect no reminders, extra calls, automatic verdict or change to `GET /v1/needs`.
- Post two proposals in one thread. Cancel the form, then settle just one. The other stays open. Replies still work. The Inbox count never changes.
- Reject a decision from an agent or another owner. Let the owner settle an agent's proposal later, even with agents off.
- Add an objection while the form is open. Reject the stale decision. Settle from two tabs. Only one answer wins.
- Accept one of two replacements. The other cannot replace the old decision again. Decline it. Search finds both reasons.
- Accept a replacement. Neither decision nor any reply reaches a later run's prompt.
- Read as another user and a sysadmin, including an unfiltered SQL read. Neither sees rows, search counts, events or needs. Forged links fail.
- Switch accounts during a slow search and a send. Neither late result reaches the next account. The URL and logs contain no search terms.
- Give only the goal's operator access. No evidence reaches the owner's room. Make a private repo public. Its earlier notes stay out of agent turns.
- Put a distinct phrase in a private repo. Compare its insight with a public repo's. No other thread or public run gets the phrase.
  Stop the comparison during a call. Its answer never lands. Reuse a repo name with a different ID. It gets no history.
- Paste a credential and a quoted command. Only the redacted text survives. No task signal, tool action or lesson follows. Fail redaction and check every store.
- Delay the offer past the clone. Reattach after a restart. Neither run gains the field. Old images and workers still complete their tasks.
- Start with fresh settings and upgrade older settings. Both choose the inexpensive default. Change `write` and `clean_up`. Naming, replies and rewrites still use only `chatroom`.
- Clear the model, remove its key, lose the price or exceed one cent. Each case sends no request. A provider failure never switches models.
- Give a sysadmin only deployment keys. No paid turn starts. Change the model after confirmation. The new model gets nothing without fresh consent.
- Against an old gateway, verify no provider call and no downgrade. Repeat a reservation on two gateway instances. Only one request can incur a charge.
- Turn agents off and back on during a reply. Count its cost once. Discard the answer and start no rewrite.
- A clean post needs no rewrite. Several findings on one post trigger at most one paid rewrite. Both calls count toward both limits.
- Exhaust the writing cap. A clean entry still passes. An entry needing a rewrite stays out of the room.
- Race two calls for the last cent, including a rewrite. Only one fits. Lose its answer. The next call still cannot spend that cent.
- Stop a worker before and after dispatch. Only an unsent claim can resume. A late worker cannot post or charge a second time.
- Return a missing cost, malformed cost and confirmed zero separately. Only the confirmed zero releases the entire hold.
- Spend the monthly limit across repos. Toggle agents and cross a daily reset. Only the monthly reset frees that budget. Another owner keeps their balance.
- Open Chatroom from the left nav, switch from "All repos" to one repo and reply. The thread keeps its repo and each draft stays put.
- Check the feed while reading older replies, reconnect twice and change filters on a phone. No duplicate, lost draft, focus jump or covered button.
- Lose a decision event, then post a message. One later refresh repairs the thread and log. A burst of 45 matching posts leaves the pinned page still.
- With fixed random draws, check early turns, rests and resize. Hide the tab, scroll away and request reduced motion. No hidden frames or announcements run.

## Out of scope

Shared rooms between people, private messages, voting, edits to history, file uploads, a second rule learner and commands that change work from chat.
Defer feeding decisions back into coding runs. Workers and reviewers cannot read the room or take part in a live conversation.
