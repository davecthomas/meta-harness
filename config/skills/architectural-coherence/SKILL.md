---
name: architectural-coherence
description: Keeps a change on the shared interfaces its repository has chosen. Use it when writing or fixing code in a repository, and when reviewing a change. It finds the repository's rules of the form "this job is done one way", runs coherence-scan.py to list every not-moved list the change made longer, and reads the new code for a second way of doing a job the repository already does one way.
---

# Architectural coherence

A repository decides how a job is done: one module calls the model, one reads the environment, one client talks
to another service. The decision holds only while every change uses that one way. This skill checks a change
against the repository's own decisions. Every rule it applies comes from the repository.

## When to use it

- **Writing or fixing code:** before the first edit, to learn the shared interfaces, and before finishing, to
  check the change.
- **Reviewing a change:** on the whole change, before the verdict.

## Step 1: find the repository's shared interfaces

Read the repository's guidance: `AGENTS.md` or `CLAUDE.md` at the root and in the folders the change touches. A
run started by Muxxy has that text at the end of its instructions already. Read the design or spec document a
rule names when the rule alone does not say what the interface is.

List each rule that gives a job one way. They read like these:

- "A service calls X through `module.function` and nothing else."
- "The environment is read in one module."
- "Every error class derives from a kind in `errors.py`."
- "`tests/test_x.py` lists the files still to move, and the list only shrinks."
- "A new feature is new files. Add to a central list only to register them."

For each rule, note three things: the job, the interface that does it, and the check that guards it.

A repository that states no such rule has nothing for this skill to check. Say so and stop. Check only rules
the repository states.

## Step 2: run the scan

```bash
python3 <this skill's directory>/coherence-scan.py --base origin/<base branch> --report
```

The script compares each list of exceptions the change touches with the same list on the base branch. It runs
git and nothing else, and changes no file.

| It reports | Meaning | What you do |
|---|---|---|
| `[decided]` | The change added an entry to a list of files still to move, such as `NOT_MOVED` | A break. Report it as given |
| `[confirm]` | The change added an entry to a list of allowed exceptions, such as `ALLOWED` or `EXEMPT` | Read the reason the list states. An entry that meets it stays; one that does not is a break |
| nothing | No list grew | Go on to Step 3: the scan reads lists, and you read the code |

A list the change creates starts guarding an interface from here on, so the scan has nothing to compare it with.

## Step 3: read the change for what the scan cannot see

For each file the change adds or edits, ask of each rule from Step 1:

1. **A second way.** Does the new code do the rule's job itself? Its own HTTP client, its own read of the
   environment, its own retry loop, its own spend limit, its own status code for an error, its own timer.
2. **A copy.** Does it repeat a rule a shared module already holds? Search the repository for the job before
   accepting a new helper: a function that formats, checks or decides something often exists already.
3. **Logic in a central list.** Does it put behavior in a file that exists to register things: a route table,
   an event registry, a feature index?
4. **A second interface.** Does it add another entry point for a job that has one?

A test, a fixture and the interface's own module are outside these questions.

## Step 4: act on what you found

**Writing or fixing code.** Use the interface. Never add your file to a list of files still to move, and never
raise a count in one. When the interface lacks what the task needs, extend the interface in the same change and
say so in your summary. Run the scan again before you finish: it reports nothing decided.

**Reviewing.** Each confirmed break is a finding. Name the file and line, quote the repository's rule, and name
the interface the code should use. It blocks: the repository chose one way, and a second way is one more copy to
keep right and to move later. Fixing it now costs a few lines.

End the review's summary with one line, so a reader sees the skill ran:

```
architectural-coherence: 2 breaks (scan 1, judged 1)
architectural-coherence: clean
```

## What is not a break

- An entry taken off a list, or a count lowered.
- Code in the interface's own module, or in a place the rule itself names as an exception.
- A `[confirm]` entry that meets the reason its list states.
- A job the repository has no rule for. A third copy of the same code with no shared module is worth one line
  in the summary as a follow-up, and it never blocks.

## Hard rules

- The repository's rules decide. Quote the rule a finding rests on; a finding with no rule behind it is taste.
- Run the scan every time. A review that skipped it cannot say `clean`.
- A decided hit is not argued away. The fix is to use the interface.
