# Design and scope rules

Muxxy holds every change to these rules, in every repository. Each rule is one line that starts with `- ` and ends
with its key in a comment. The key stays when someone rewords the rule, so Muxxy never offers a rule again to a
repository that took it out. Muxxy offers each rule to a repository's AGENTS.md or CLAUDE.md, which words it in its
own style. The repository's own written rules win where they say otherwise or say more, unless following one would
make a change insecure or wrong.

## Design

- Before writing, learn how the codebase already does the job. Read its written rules first, then the patterns its code uses for errors, configuration, data access, outside calls, logging and tests. <!-- learn-first -->
- Judge how the codebase does a job before following it: is it secure, correct and fast enough? A rule that says to follow existing code applies only to sound code. <!-- judge-first -->
- Never copy or extend a weak pattern. When the fix is small and in code the change already edits, fix it there. Otherwise build the change the better way, and note a follow-up in the change's description that names the old uses left to move. <!-- no-weak-copies -->
- Leave the code a change edits better than you found it, with small fixes only, and say what you improved. <!-- leave-it-better -->
- Put code where its concept already lives. <!-- placement -->
- Decide each fact in one place, and read it from there everywhere else. <!-- one-source -->
- Add a new case to the sound mechanism that handles its kind, such as a table or a registry. Do not add branches for it in several places. <!-- extend-mechanism -->
- Reuse sound code: make no second copy of logic or of a component, such as a list, a card or a form, that the codebase already has. <!-- no-copies -->
- Before changing how the code does or shows something, find every place that does or shows the same thing, and make the change reach each one. Two copies are one weakness: make them one when that is small, else name the other copies as a follow-up. <!-- reach -->
- Keep behavior out of files that only register things, such as a route table or an event registry. <!-- thin-registries -->
- Keep the existing layers, with dependencies pointing the way they already do. <!-- layers -->
- Use the simplest design that does the task, and delete code the change leaves unused. <!-- simplest -->
- Use the codebase's names for its concepts, the same way everywhere. <!-- names -->
- Test behavior through the public interface. One test can cover every entry a table or registry holds. <!-- tests -->
- Keep the docs about changed behavior true. <!-- docs -->
- Write every string a person reads, such as interface text, a message, an error or help, in plain words: short sentences, everyday words, no jargon or hype. When the speak-simply and no-ai-slop2 skills are at hand, run both on it and use the rewrite. <!-- plain-strings -->

## Scope

- Do the whole task and nothing more. <!-- whole-task -->
- Add no feature, option, setting, endpoint or configuration the task does not need. <!-- no-extras -->
- Leave alone the code a change does not edit: no refactor, rename, reformat or cleanup there. Note a problem seen there as a follow-up in the change's description. <!-- leave-alone -->
- Build for the cases that exist now: no abstraction, extension point or framework for a single use. <!-- no-speculation -->
- Add no dependency when the codebase or the language's standard library does the job. <!-- no-new-dependencies -->
- Write tests and docs for what changed, and only that. <!-- tests-and-docs -->
- Every part of a change either does the task or is a small fix to code the change already edits. A fix that reaches further is a follow-up. <!-- in-scope -->
