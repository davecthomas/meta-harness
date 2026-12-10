---
name: design-and-scope
description: Holds a change to sound design and to its task's scope, in any repository. Use it when writing or fixing code, and when reviewing a change. It learns how the repository does each job, judges that way before following it, applies the rules in rules.md, runs coherence-scan.py to list every not-moved list the change made longer, and reads the change for design breaks, carried-forward weaknesses and work the task did not ask for.
---

# Design and scope

`rules.md`, beside this file, holds the design rules, for the code a change writes, and the scope rules, for what a
change may hold. They apply in any repository. Read it first. The repository's own written rules win
where they say otherwise or say more. The exception is a rule that would make the change insecure or wrong: the
change does it right and says why in its summary.

## When to use it

- **Writing or fixing code:** before the first edit, to learn how the code does the job, and before finishing, to
  check the change.
- **Reviewing a change:** on the whole change, before the verdict.

## Step 1: learn how the repository does the job

Read the repository's guidance: `AGENTS.md` or `CLAUDE.md` at the root and in the folders the change touches. A
run started by Muxxy has that text at the end of its instructions already. Read the design or spec document a
rule names when the rule alone does not say what the interface is.

Note each rule that gives a job one way, such as "a service calls a model through `ai.ask` and nothing else" or
"`tests/test_x.py` lists the files still to move, and the list only shrinks". For each, note the job, the
interface that does it, and the check that guards it.

Then read the code near the change for what the guidance leaves out: how it handles errors, configuration, data
access, outside calls, logging and tests. A repository with no written rules still has these patterns, and
`rules.md` covers the rest.

Then find every place that does or shows the thing the task changes. Search for its name, its labels and
headings, the API fields it reads and the component that draws it. A list, a card or a form often has a second
copy on another page. Note each copy: the change reaches every one of them.

## Step 2: judge before following

For each way of doing a job that the change would follow, ask: is it secure, correct and fast enough? Follow it
when it is. When it is weak, never copy or extend the weakness. When the fix is small and in code the change already
edits, fix it there. Otherwise build the change the better way, and note a follow-up that names the old uses.

## Step 3: run the scan

```bash
python3 <this skill's directory>/coherence-scan.py --base origin/<base branch> --report
```

The script compares each list of exceptions the change touches with the same list on the base branch. It runs
git and nothing else, and changes no file.

| It reports | Meaning | What you do |
|---|---|---|
| `[decided]` | The change added an entry to a list of files still to move, such as `NOT_MOVED` | A break. Report it as given |
| `[confirm]` | The change added an entry to a list of allowed exceptions, such as `ALLOWED` or `EXEMPT` | Read the reason the list states. An entry that meets it stays; one that does not is a break |
| nothing | No list grew | Go on to Step 4: the scan reads lists, and you read the code |

A list the change creates starts guarding an interface from here on, so the scan has nothing to compare it with.

## Step 4: read the change for what the scan cannot see

For each file the change adds or edits, ask:

1. **A second way.** Does the new code do a job itself that the repository does one sound way? Its own HTTP
   client, its own read of the environment, its own retry loop, its own status code for an error, its own timer.
   Its own list, card or form, where the repository already has a component that draws one.
2. **A copy.** Does it repeat logic or a component a shared module already holds? Search the repository for the
   job before accepting a new helper or component: a function that formats, checks or decides something, or a
   component that draws a list, a card or a form, often exists already.
3. **A second source of truth.** Does it decide a fact the code already decides somewhere else?
4. **Logic in a central list.** Does it put behavior in a file that exists to register things: a route table,
   an event registry, a feature index?
5. **A weakness carried forward.** Does it copy or extend code that is insecure, wrong, slow or fragile?
6. **Every copy.** Does the change reach every place that does or shows the same thing? A change to one of two
   copies leaves the task half done. Search for the copies Step 1 lists, and for any it missed.
7. **Work the task did not ask for.** Does each part of the change do the task, or make a small fix to code the
   change already edits? A feature, option, setting, endpoint, dependency, refactor or abstraction the task does
   not need is outside its scope. Lines the change adds to AGENTS.md or CLAUDE.md because Muxxy asked for them, as
   its summary says, are part of the task.

A test, a fixture and the interface's own module are outside questions 1 to 4.

## Step 5: act on what you found

**Writing or fixing code.** Use the sound interface, and extend it in the same change when it lacks what the task
needs. Never add your file to a list of files still to move, and never raise a count in one. Take out any part
the task does not need. In your summary, say what you improved in code you edited, and list as follow-ups the
problems you saw and left alone. Run the scan again before you finish: it reports nothing decided.

Reaching another copy of what the change edits is a reason to change a file outside the task's `Paths:` line.
The summary names that file and says why, as AGENTS.md allows. When merging the copies is too big for the task,
the change still reaches each one, and the summary names them as a follow-up to merge.

**Reviewing.** Name the file and line of each finding, and the rule or the existing code it rests on.

- A design break blocks: a second way to do a job the code does soundly, a second source of truth, a copy of
  existing logic, behavior in a file that only registers things, or a dependency that crosses the layers the wrong
  way. An entry the scan decides blocks too.
- A copied or extended weakness blocks when it is about security or correctness. Any other is a follow-up.
- A change that adds a feature to one copy and not another blocks, by the `whole-task` rule: the person asked
  for the feature, not for one copy of it. Copies that stay separate, each with the feature, are a follow-up.
- A part of the change the task does not need blocks, and the fix run takes it out. A small fix to code the
  change already edits is in scope, and so are the lines Muxxy asked for in AGENTS.md or CLAUDE.md.
- A change that does a job a better way is no break when the old way is weak, the summary says how, and a
  follow-up names the old uses.
- Style and naming are follow-ups.
- Ask for nothing the task did not ask for. An idea for more is a follow-up.

End the review's summary with one line, so a reader sees the skill ran:

```
design-and-scope: 2 findings (scan 1, judged 1)
design-and-scope: clean
```

## What is not a finding

- An entry taken off a list, or a count lowered.
- Code in the interface's own module, or in a place the rule itself names as an exception.
- A `[confirm]` entry that meets the reason its list states.
- A weakness in code the change does not edit: it is a follow-up for another change. A copy of what the change
  edits is never code the change does not edit: a copy the change missed is a finding.

## Hard rules

- A finding names the rule or the existing code it rests on. One with neither is taste.
- Run the scan every time. A review that skipped it cannot say `clean`.
- A decided hit is not argued away. The fix is to use the interface, and to fix the interface in the same change
  when it is weak or lacks what the change needs.
