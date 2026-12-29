# A decision in Agent Chat becomes a rule in the repo's AGENTS.md

The owner of an Agent Chat room can settle a proposal today, and nothing outside the room reads the decision. This
spec makes a decision count in three steps: an ADR agent on a stronger model writes it up, its rule goes into the
repo's `AGENTS.md`, and the Repos page lists each repo's current decisions.

`AGENTS.md` here means the repo's root rules file: its `AGENTS.md`, or its `CLAUDE.md` when it has only that. A repo
with neither gets an `AGENTS.md`. The planner keeps the file's name beside its text (`planner.repo_guidance`), and
every label in the console names the file the repo uses.

Mock-ups, rendered from the console's own pages:

- "Make this a decision" on a post: [light](repo-decisions/decision-button-light.png),
  [dark](repo-decisions/decision-button-dark.png)
- The form before the ADR agent writes: [light](repo-decisions/decision-ask-light.png),
  [dark](repo-decisions/decision-ask-dark.png)
- The form while the ADR agent writes: [light](repo-decisions/decision-writing-light.png),
  [dark](repo-decisions/decision-writing-dark.png)
- The form with what the ADR agent wrote: [light](repo-decisions/decision-form-light.png),
  [dark](repo-decisions/decision-form-dark.png)
- The form while the ADR agent writes a change: [light](repo-decisions/decision-rewriting-light.png),
  [dark](repo-decisions/decision-rewriting-dark.png)
- The ADR tab on the Repos page: [light](repo-decisions/adr-tab-light.png), [dark](repo-decisions/adr-tab-dark.png)

The mock-ups use sample text. In them the ADR agent's answer and the decisions are written by hand. The form's mock-up
shows a line of `AGENTS.md` the decision goes against with no button. The build gives it "Replace it" too.

## What we want

- **Log ADR** opens the decision form under a post. A decision needs no proposal first. For an open proposal,
  the owner can read the draft before choosing Accept or Decline. A decision is for the repo of the post it came from.
  To change a current decision, choose Reply and check "Propose a change to this decision". Saving the accepted
  change to the repo replaces the linked ADR. The discussion stays open.
- **The person steers and the ADR agent writes.** The form opens with one box, "Note to the ADR agent", and one
  button, "Ask AI what to decide". The note is optional. The first ask in a form asks once: it names the
  model and says that each ask counts toward both Agent Chat limits. The ADR agent reads the post, its thread, the
  note, the repo's root `AGENTS.md` as the planner last saw it (`planner.repo_guidance`) and the repo's current
  decisions. For a repo whose file no coding run has read yet, it writes without the file and says so. It writes:
  - the decision: a title, what stands now and why
  - the rule that goes into `AGENTS.md`, in that file's style, and the heading it goes under
  - one of three views: Ready to save; Settle this first, with the question the thread leaves open; or Already
    decided, with the decision or the line of `AGENTS.md` that says it
  - up to three points it weighed, one sentence each
  - each current decision and each line of `AGENTS.md` the decision goes against
- **To change the wording, the person tells the ADR agent.** Once it has written, the box reads "Tell the ADR agent
  what to change", with the button "Ask for a change". The ADR agent then writes all of it again. The form has no
  field for the decision or the rule, so nobody types either. Each ask is one model call.
- **The form shows that the ADR agent is writing,** with `AiTyping` (`console/src/components/AiWriting.tsx`): the
  sparkle, the words and the three dots every page shows while a model writes. It reads "The ADR agent is writing
  the decision" where the decision will appear. On a change it reads "The ADR agent is writing it again" above the
  previous wording, which stays until the new one lands. Each ask is an `ActionButton`: it reads "Writing…" and
  takes no second click, and "Save decision" waits.
- **An ask outlives its request.** Firebase Hosting ends a request at 60 seconds, and the ADR agent can take that
  long. So the ask saves a draft that is being written, answers at once and writes behind the request
  (`passes.once`). The form reads the draft and shows the answer when the room's change arrives. Closing the tab
  loses nothing. A draft a restart cut off reads as failed, and the person can ask again.
- **Saving.** The box "Add to the repo's ADR and AGENTS.md" names the repo and starts ticked. "Save decision" asks
  once, and says that everyone who works in the repo can read the decision and its rule. The save names the ADR
  agent's draft. The service takes the decision and the rule from that draft, never from the request. What the person
  read is what is saved: each text is redacted and scanned when the draft is written, and nothing rewrites it after.
  The planner saves first, under the draft's ID, so a repeated save makes one decision. A save the planner refuses
  leaves nothing in the room.
  With the box clear, the decision stays in the room and changes nothing else, as today. The form offers the box
  only to a person who may start a goal in that repo (`repo_access.goal_repos`).
- **Without the ADR agent,** the form is today's: the person types what stands and why, and the decision stays in
  the room. That is so when agents are off, a key is missing or a limit is reached. The form says which, and what
  to do about it.
- **The ADR agent is no architect.** It has no seat and is never picked for an automatic reply. It writes when the form
  asks, and when Muxxy asks because the architects' discussion ended. Each answer is kept as a draft of the decision,
  private to its owner, with its model, time and request ID. A draft is no post: it shows in the form and in the list
  of decisions to approve, and no architect is invited to reply to it. The saved decision shows the draft's model
  line. The agent runs on the owner's keys and spends from both Agent Chat limits. Its model is a new job in
  Configuration, AI models, "Write an architecture decision", which starts on `claude-opus-5-5`.
- **Two locked skills say how it writes.** `adr-review` says how to weigh and word a decision. `agents-md-rule`
  says how to turn a decision into a rule for `AGENTS.md`: one or two sentences an agent can follow on its next
  change, in the file's style, with nothing from the thread that the rule does not need. `skill_chain.ask` runs
  them in that order, then `plain-decision` and `speak-simply`. Both ship in `config/skills` and are named in
  `locked.json`, as `speak-simply` and the four architects' voices are, so nobody changes them in the console. No
  shipped skill does either job today.
- **A saved decision is a rule.** Agent Chat sends the decision and its rule, through `outbound.prepare`, to the
  planner (`clients.planner()`). The planner checks that the person may start a goal in the repo, as it does for a
  goal. It keeps each repo's decisions (`planner.repo_decision`) and adds the rule to
  `planner.repo_rule` with origin `decision`. It is a rule from the start, with no count of evidence. From there it
  takes a learned rule's path:
  - The next coding run that holds the repo's claim adds the rule to the file it read, word for word, under the
    heading the ADR agent named, or where it fits when the file has no such heading. Its summary names the
    decision. That ask is a new prompt beside `guidance-rules-v2.txt`, which lets a run reword a rule.
  - The pass that checks kept rules marks it as in the file, or as taken out.

  A rule that `AGENTS.md` already says is marked as in the file at once, and no run is asked. The file says it when it
  holds the rule word for word, or holds the line the ADR agent named as saying it.
- **A decision is never dropped because a run skipped it.** A learned rule is removed when two merged pull requests in
  a row lack it. A decided rule goes back to waiting each time, and stays in force until the file says it, a person
  takes it out of the file, or another decision replaces it.
- **It applies at once.** Until its rule is in the file, every run in the repo gets the rule with the repo's
  guidance, marked as decided and not yet in the file (`run_service/guidance.py`). That is every run that gets the
  repo's guidance, so planning, review and fix runs get it too. A run whose copy of the file already has the rule word
  for word is not told it twice.
- **A decision can replace a current one,** whoever made it, **or a line of `AGENTS.md`.** The form offers "Replace it"
  beside each decision and each line the ADR agent says this one goes against. The save takes a line only when the
  file holds it. From the save, the replaced decision's rule reaches no run:
  - If it was still waiting, no run is asked to write it.
  - If the file says it, the run that writes the new rule replaces that line. Until then, every run gets the new
    rule and the line it replaces.
  - If it was in a pull request, or never reached the file and itself replaced a line, the new rule replaces those
    lines too.

  A decision or a line the person does not replace stays as it is.
- **The Repos page gets an ADR tab,** after Activity. It lists each repo's current decisions, newest first: the
  title, what stands, who decided and when, and where the rule is: Waiting for a coding task, In a pull request,
  In AGENTS.md or Taken out of AGENTS.md. A row opens to the why, the rule, the decision it replaced and the ADR
  agent's model line. "Show replaced" adds the replaced decisions. "Propose a change" opens Agent Chat on a proposal
  that names the decision. A person sees the decisions of each repo whose checks the Health tab shows them
  (`reach.readable`). The Health tab lists the other repos too, by name, and a name alone gives no decisions. Only
  the person who made a decision gets the link to its thread.
- **Agent Chat says when the rule lands.** The run service records its ask to write as a new version of the
  `guidance_write_asked` event, which names the decisions. The report of a change to `AGENTS.md` names each
  decision its rules came from.
- **An accepted decision from before** that is not in the repo's ADR shows "Log ADR", which opens the
  same form. A post is never rewritten. So the save adds a decision with the ADR agent's words, which replaces the
  old one in the thread.

## Decisions

- **Only the ADR agent writes what goes into `AGENTS.md`.** A person changes it by asking. So every rule from a
  decision has one style, and each was checked against the file and the repo's other decisions.
- **The person decides.** The ADR agent writes and advises. It never saves, declines or replaces.
- **`AGENTS.md` carries the rule.** Every run reads it, a review reports a change that breaks it, and other coding
  agents read it too. The repo gets no second rules file and no ADR files.
- **The record stays short.** Title 80 characters, what stands now 600, why 300 and the rule 300, as Agent Chat
  limits its posts. The discussion stays private in the room.
- **A rule reaches a run only after a person saved it.** It reads as the repo's guidance, which grants nothing
  (`guidance-preamble.txt`).
- **One call, and no code.** An ADR agent that opened the repo would be a task run, with a run's cost and wait. The
  thread and the rules are enough to find a conflict, a missed alternative or a rule nobody can follow.
- **No new limit.** An ask spends from the two limits the room already has.
- **No approval step, and no new access.** Whoever may start a goal in a repo may decide for it, by the rule that
  goal uses (`repo_access.goal_repos`). With GitHub sign-in that is a person who can push to the repo, so they
  could change `AGENTS.md` themselves. The log says who and when, and a later decision replaces an earlier one.

## Build order

Three pull requests, each one ready to ship when it merges:

1. **The planner and the runs.** `planner.repo_decision`, origin `decision`, the guidance every run gets, the ask to
   write, the new version of `guidance_write_asked`, Agent Chat's report that names the decision, and the read behind
   the ADR tab. Nothing makes a decision yet.
2. **Agent Chat.** "Log ADR", the form, the ADR agent with its two skills, its job in AI models, and the
   save to the planner.
3. **The ADR tab,** in the console alone, so CI runs the console check and nothing else. It needs the first, and not
   the second.

Paths: src/meta_harness/planner, src/meta_harness/run_service/guidance.py, src/meta_harness/run_service/activities.py,
src/meta_harness/events/types.py, src/meta_harness/edge/app.py, src/meta_harness/row_rules.py,
src/meta_harness/user_keys.py, src/meta_harness/chatroom, src/meta_harness/config/ai_models.py, config/planner.json,
config/skills/adr-review, config/skills/agents-md-rule, config/skills/locked.json, config/prompts,
console/src/features/chatroom, console/src/features/repos, tests

## What the code must change on the way

One way of doing each thing, in place of a copy for decisions:

- **A rule's status.** `planner/lessons.py` changes it in separate SQL statements. One module, `planner/repo_rules.py`,
  holds every change of a rule, and learned, standard and decided rules all go through it.
- **The ask to write.** `activities._ask_to_write` counts every rule that is not standard as learned, so it would
  report a decision as a learned rule. The ask moves to `guidance.py`, which names each kind of rule with its prompt.
- **Whose keys pay.** `user_keys.py` and `planner/user_keys_api.py` compare the job with `"chatroom"`. The two Agent
  Chat jobs share one rule, that the owner's own keys pay and a changed model list stops the call.
- **The decision form.** Log ADR opens the same form on a proposal as on any other post.

Facts of the code that a build can miss:

- `chatroom.chat_entry` refuses a decision with no proposal (three of its checks). They must allow one whose parent is
  any post, and keep one decision for each proposal.
- `store._prose` refuses model-written text with no seat. A decision from a draft is such a text.
- A rule gets the goal of the task that added it, and the row rules then hide it from everyone who cannot see that
  goal. So the read behind the ADR tab checks the person's reach first, and then reads as the deployment.
- `planner.repo_rule` holds each text once for a repo. A decided rule whose words are already there, learned or taken
  out, takes that row over and waits again.
- The edge passes on only the paths it lists, and it adds its own service key. So it lists the read of the decisions,
  and both it and the planner refuse a save from a signed-in person, or anyone could send their own words for
  `AGENTS.md`.
- A turn in Agent Chat may send 16 KB (`model.MOST_REQUEST_BYTES`), and `AGENTS.md` can be 32 KB by itself. The ADR
  agent's call has its own limit.

## Checks

- A planner test: a saved decision is a waiting rule at once. A coding run that holds the claim is asked to add it
  word for word under its heading, and a decision that replaces another asks the run to replace the old line.
- A planner test: a rule the file already says is marked as in the file, and no run is asked.
- A planner test: a decided rule that two merged pull requests lack still waits, and a learned one is removed.
- A planner test: a decision that replaces a line of the file asks the run to replace that line, and a line the file
  does not hold is refused.
- A planner test: the same save sent twice makes one decision, and a signed-in person's own request is refused.
- A planner test: a replaced decision's waiting rule reaches no run, and no run is asked to write it. A replaced
  rule the file says reaches runs as the line the new rule replaces.
- A planner test: a person who may not start a goal in a repo cannot add a decision to it, and a person who cannot
  reach a repo reads none of its decisions.
- A run service test: a run gets a decided rule with its guidance until the file says it, and not after. A review and
  a planning run get it too.
- A run service test: in a repo whose root rules file is `CLAUDE.md`, the run is asked to write the rule there.
- An events test: `guidance_write_asked` has a new version that names decisions, and its first version is unchanged.
- A chatroom test: a decision made from an insight needs no proposal, and one saved with the box clear reaches no
  other service.
- A chatroom test: an ask is one call on the owner's keys under both limits. It keeps a draft, adds no post,
  invites no architect and saves no decision. It answers before the model does, and a draft cut off by a restart
  reads as failed.
- A chatroom test: the ask's call names `adr-review`, `agents-md-rule`, `plain-decision` and `speak-simply`, in that
  order.
- A chatroom test: a save takes the decision and the rule from the draft it names. Text sent with the request
  changes neither.
- A config test: `adr-review` and `agents-md-rule` are locked.
- A console test: the form has no field for the decision or the rule. "Ask for a change" sends the note and shows
  the new answer, and "Replace it" names the decision or the line the save replaces.
- A console test: while an ask runs, the form shows `AiTyping`, the ask button is busy and "Save decision" takes
  no click. On a change, the previous wording stays shown.
- A console test: with agents off the form is today's, and says how to turn the ADR agent on.
- A console test: the ADR tab shows each of the four places a rule can be, and "Show replaced" adds a replaced
  decision.
- `uv run pytest -q -n auto`, and `npm test` in `console/`, pass.
