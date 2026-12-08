# Prompts in one folder

Status: built, as the owner asked on 2026-12-07. Two texts stay in the run workflow's code, which reads no
file: `workflows.RESUMED` and `base_checks.said_to_run`.

## Requirements

1. Every prompt Muxxy sends a model is a file in one folder of the repository.
2. Code holds no prompt text. A test fails code that does.
3. A prompt changes by pull request, so its checks and review cover it.
4. Every model call records which prompt it used.

## Prompts today

- **`config/charter.txt`**: the principles, added to every prompt that decides.
- **`src/meta_harness/run_service/prompts/`**: the templates of the task, fix, review, already-done, security
  review and plan runs. It holds 23 files for 8 templates. Nothing in `src` reads 15 of them: they are older
  versions.
- **20 modules** hold prompt text as Python strings: 16 in `planner/`, 2 in `health/`, 1 in `run_service/`
  and 1 in `supervisor/`.
- The planning prompt is in two places. `plan-v1.txt` holds its frame, and `planner/planning.py` builds the
  rest, about 120 lines of rules, as the frame's `$description`.

A change to how Muxxy plans, sizes or reviews is spread over those places. A reader has no one place to see
what a model is told, and a run's record names a template only for the run service's prompts.

## Design

- **The folder.** `config/prompts/`, beside the charter and the shipped skills. One file per prompt, named
  for its job: `plan.txt`, `size-issue.txt`, `review.txt`.
- **One loader.** `src/meta_harness/prompts.py` gives `prompts.render(name, **values)`. It fills a file with
  `string.Template`, as the run service does now. It refuses a value the text needs and did not get, and a
  value the text never uses, so the text and its code cannot drift apart.
- **Text in files, data and choices in code.** Code still decides which blocks a prompt has and builds lists
  from data. A block that is there only sometimes is a file of its own, which the code adds. The files stay
  plain text, with no template language.
- **Names the code reads come from the code.** A decision's name (`keep`, `split`, `leave_out`), a tool's
  name and a fixed string such as `plans.GUARD_GAP` are passed in as values. The text never types them, so a prompt
  cannot ask for an answer its parser no longer reads.
- **The call records its prompt.** `ai.ask` takes what `prompts.render` returns: the text, the prompt's name
  and a hash of its file and of every smaller prompt given to it. The cost record holds the name and the
  hash. A run's `run_prompt` event already holds its prompt's name and the whole text the run read.
- **Startup.** `prompts.check_settings` renders every prompt once with sample values, as `charter.py` checks
  the charter. A missing or broken file stops the service with its name.
- **Versions.** Git holds a prompt's history, and the hash says which text a call used. The 15 unread
  versions are deleted. A template name that a recorded workflow history carries keeps its file name.

It is a class of the service-classes refactor (`service-classes.md`). `tests/test_prompts.py` fails a
module in `src` that passes `ai.ask` text `prompts.render` did not return. It lists the modules still to
move, and the list only shrinks.

## Out of scope

- Editing a prompt in the console. A prompt decides what Muxxy does, so it changes with a pull request's
  checks and review, as the charter does.
- The text of any prompt. This moves each one as it is.
- Skills (`config/skills/`) and the charter, which stay where they are.

## Checks

- A prompts test: `render` refuses a missing value and an unused one, and every file in the folder renders.
- An `ai` test: a call's cost record carries its prompt's name and hash.
- `tests/test_prompts.py`, the rule test above.
- For each moved prompt, a test that the rendered text equals the text the code built before the move.

## Build order

1. The loader, the startup check, the rule test with all 20 modules listed, and the run service's templates
   moved to the folder.
2. The planning prompt, as one file with its blocks, and `ai.ask` taking a rendered prompt and recording it.
   `no-plan-no-start.md` changes this prompt, so it moves first.
3. The other planner prompts, then System health's, the writing pass and the supervisor's.
