# A decision in Agent Chat becomes a rule in the repo's AGENTS.md

The owner of an Agent Chat room can settle a proposal today, and nothing outside the room reads the decision. This
spec makes a decision count in three steps: an ADR agent on a stronger model reviews it, its rule goes into the
repo's `AGENTS.md`, and the Repos page lists each repo's current decisions.

Mock-ups, rendered from the console's own pages:

- "Make this a decision" on a post: [light](repo-decisions/decision-button-light.png),
  [dark](repo-decisions/decision-button-dark.png)
- The decision form with the ADR agent's review: [light](repo-decisions/decision-form-light.png),
  [dark](repo-decisions/decision-form-dark.png)
- The ADR tab on the Repos page: [light](repo-decisions/adr-tab-light.png), [dark](repo-decisions/adr-tab-dark.png)

The mock-ups use sample text. In them the ADR agent's answer and the decisions are written by hand.

## What we want

- **Make this a decision.** Every post in a thread has this button, unless the post is a decision. It opens the
  decision form filled from that post, so a decision needs no proposal first. A proposal keeps Accept and Decline,
  in the same form.
- **The form has four fields:** Title, What stands now?, Why, and Rule for AGENTS.md. The rule is one or two
  sentences that tell an agent what to do. The box "Add to the repo's ADR and AGENTS.md" names the repo and starts
  ticked. Saving asks once, and says that everyone who works in the repo can read the four fields. With the box
  clear, the decision stays in the room and changes nothing else, as today.
- **Ask the ADR agent.** This button in the form asks once, naming the model and both Agent Chat limits. The ADR
  agent reads the draft, the thread, the repo's root `AGENTS.md` as the planner last saw it
  (`planner.repo_guidance`) and the repo's current decisions. It answers with:
  - one of three views: Ready to save, Change it first, or Already decided
  - its own wording of the four fields
  - up to three points it weighed, one sentence each
  - each current decision and each line of `AGENTS.md` the draft goes against, or the line that already says it

  "Use this wording" puts its wording into the form. Only the person saves. Each ask is one model call, and an ask
  after an edit is another.
- **The ADR agent is no architect.** It has no seat, is never picked for an automatic reply, and speaks only when the
  form asks. Its review is saved as its reply in the thread, with the model line every agent's post has. It runs on
  the owner's keys and spends from both Agent Chat limits. Its model is a new job in Configuration, AI models,
  "Review an architecture decision", which starts on `claude-opus-5-5`. Its instructions are a new skill,
  `adr-review`, which `skill_chain.ask` runs before `speak-simply`.
- **A saved decision is a rule.** Agent Chat sends the four fields, through `outbound.prepare`, to the planner. The
  planner keeps each repo's decisions (`planner.repo_decision`) and adds the rule to `planner.repo_rule` with origin
  `decision`. It is a rule from the start, with no count of evidence. From there it takes a learned rule's path:
  - The next coding run that holds the repo's claim writes it into `AGENTS.md` in its pull request, and its summary
    names the decision.
  - The pass that checks kept rules marks it as in the file, or as taken out.

  A rule that `AGENTS.md` already says is marked as in the file at once, and no run is asked.
- **It applies at once.** Until its rule is in the file, every run in the repo gets the rule with the repo's
  guidance, marked as decided and not yet in the file (`run_service/guidance.py`).
- **A decision can replace a current one,** whoever made it. The form offers Replace beside each decision the ADR
  agent says the draft goes against. The run that writes the new rule replaces the old rule's line.
- **The Repos page gets an ADR tab,** after Activity. It lists each repo's current decisions, newest first: the
  title, what stands, who decided and when, and where the rule is: Waiting for a coding task, In a pull request,
  In AGENTS.md or Taken out of AGENTS.md. A row opens to the why, the rule, the decision it replaced and the ADR
  agent's model line. "Show replaced" adds the replaced decisions. "Propose a change" opens Agent Chat on a proposal
  that names the decision. Whoever sees a repo on the Health tab sees its decisions. Only the person who made a
  decision gets the link to its thread.
- **Agent Chat says when the rule lands.** The report of a change to `AGENTS.md` names each decision its rules came
  from.
- **An accepted decision from before** that is not in the repo's ADR shows "Add to the repo's ADR", which opens the
  same form.

## Decisions

- **`AGENTS.md` carries the rule.** Every run reads it, a review reports a change that breaks it, and other coding
  agents read it too. The repo gets no second rules file and no ADR files.
- **The record stays short.** Title 80 characters, What stands now? 600, Why 300 and the rule 300, as Agent Chat
  limits its posts. The discussion stays private in the room.
- **The person decides.** The ADR agent advises. It never saves, declines or replaces.
- **A rule reaches a run only after a person saved it.** It reads as the repo's guidance, which grants nothing
  (`guidance-preamble.txt`).
- **One call, and no code.** A review that opened the repo would be a task run, with a run's cost and wait. The
  thread and the rules are enough to find a conflict, a missed alternative or a rule nobody can follow.
- **No new limit.** A review spends from the two limits the room already has.
- **No approval step.** Whoever can post about a repo in Agent Chat can decide for it. The log says who and when,
  and a later decision replaces an earlier one.

## Build order

1. The planner keeps decisions and their rules, and runs get and write them: `planner.repo_decision`, origin
   `decision` in `planner/lessons.py`, the guidance text and the ask to write.
2. Agent Chat: "Make this a decision", the form's new fields, the ADR agent and the save to the planner.
3. The ADR tab on the Repos page, and the report that names the decision.

Paths: src/meta_harness/planner, src/meta_harness/run_service/guidance.py, src/meta_harness/run_service/activities.py,
src/meta_harness/chatroom, src/meta_harness/config/ai_models.py, config/planner.json, config/skills/adr-review,
config/prompts, console/src/features/chatroom, console/src/features/repos, docs/technical-design.md, tests

## Checks

- A planner test: a saved decision is a waiting rule at once. A coding run that holds the claim is asked to write
  it, and a decision that replaces another asks the run to replace the old line.
- A planner test: a rule the file already says is marked as in the file, and no run is asked.
- A planner test: a person who cannot reach a repo reads none of its decisions.
- A run service test: a run gets a decided rule with its guidance until the file says it, and not after.
- A chatroom test: a decision made from an insight needs no proposal, and one saved with the box clear reaches no
  other service.
- A chatroom test: the ADR agent's review is one call on the owner's keys under both limits. It gets no automatic
  reply and saves nothing.
- A chatroom test: the review's call names `adr-review` and `speak-simply`, in that order.
- A console test: "Use this wording" fills the four fields, and Replace names the decision the save replaces.
- A console test: the ADR tab shows each of the four places a rule can be, and "Show replaced" adds a replaced
  decision.
- `uv run pytest -q -n auto`, and `npm test` in `console/`, pass.
