# Design and scope rules

Muxxy holds every change to these rules, in every repository. Each rule is one line that starts with `- `: Muxxy
proposes each one to a repository's AGENTS.md as written here. The repository's own written rules win where they
say otherwise or say more, unless following one would make a change insecure or wrong.

## Design

- Before writing, learn how the codebase already does the job. Read its written rules first, then the patterns its code uses for errors, configuration, data access, outside calls, logging and tests.
- Judge how the codebase does a job before following it: is it secure, correct, fast enough and simple? A rule that says to follow existing code applies only to sound code.
- Never copy or extend a weak pattern. Fix it in the code a change touches or builds on when the fix is small. When it is large, build the change the better way, and record a follow-up that names the old uses left to move.
- Leave the code a change touches better than you found it, and say what you improved.
- Put code where its concept already lives.
- Decide each fact in one place, and read it from there everywhere else.
- Add a new case to the sound mechanism that handles its kind, such as a table or a registry. Do not add branches for it in several places.
- Reuse sound code: make no second copy of logic the codebase already has.
- Keep the existing layers, with dependencies pointing the way they already do.
- Use the simplest design that does the task, and delete code the change leaves unused.
- Use the codebase's names for its concepts, the same way everywhere.
- Test behavior through the public interface, once per mechanism.
- Keep the docs about changed behavior true.

## Scope

- Do the whole task and nothing more.
- Add no feature, option, setting, endpoint or configuration the task does not need.
- Leave alone the code a change neither touches nor builds on: no refactor, rename, reformat or cleanup there. Record a problem seen there as a follow-up.
- Build for the cases that exist now: no abstraction, extension point or framework for a single use.
- Add no dependency when the codebase or the language's standard library does the job.
- Write tests and docs for what changed, and only that.
- Every part of a change either does the task or is a small fix to code the change touches or builds on. A fix that reaches further is a follow-up.
