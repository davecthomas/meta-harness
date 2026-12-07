# 5. Repos that match a rule

Part of [Finding a goal's repos across an account or org](../repos-across-an-account.md). Needs part 4.

## Problem

Some goals are about a set of repos, such as "update this dependency in every repo that uses it". That set should
come from what the repos contain, so the planner misses none and guesses none.

## What we want

- New goal's scope field offers **Repos that match a rule**: repos that contain some text, optionally only in files
  of one name, such as `package.json`.
- The goal stores it as `{"kind": "match", "text": "left-pad", "file": "package.json", "account": "acme"}`. With no
  `file`, any file. With no `account`, each account the operator can reach.
- GitHub's code search lists the matching repos. New goal shows them as they arrive, and the operator can save the
  goal first. Planning waits for the whole list. A code search held by GitHub's rate limit waits, asks nobody and
  spends nothing.
- The plan covers each matched repo. A matched repo it leaves out has a reason.
- When the match holds more repos than the catalog's limit, the planner plans it in pages of that size, one planning
  run each, into the same plan. When the budget stops it, the plan counts the matched repos it has not reached, with
  the budget as the reason, and the list is one click away. The goal's budget need asks for more.
- No one approves a paged plan, and YOLO does not either, until the planner has planned every page or the budget
  stops it. So no task starts while later matches are still unread.
- At YOLO the planner approves its own plan inside a match rule, as it does inside named repos.

## Pull requests

1. **The match rule.** The stored value, code search, and the list in New goal as it arrives.
2. **A plan that covers each match,** in pages when the match is larger than the catalog.

## Checks

- Code search runs against a fake. A test holds it on a rate limit and finds no need and no spend.
- A test plans a match larger than the catalog in pages, and approval waits for the last page.
