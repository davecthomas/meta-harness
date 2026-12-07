# 4. Account and org scopes

Part of [Finding a goal's repos across an account or org](../repos-across-an-account.md). Needs part 2.

## Problem

An org can hold thousands of repos. Most have nothing to do with a given goal, and the whole list is too large for
one prompt. All my repos is wider than the operator means, and naming repos one at a time is the chore part 2 removed.

## What we want

### The account scope

- New goal's scope field offers **An account or org**, picked from the accounts the operator can reach. Archived
  repos and forks stay out unless the operator asks for them.
- The goal stores it as `{"kind": "account", "account": "acme", "archived": false, "forks": false}`, with `added` as
  in part 2.
- The field shows how many repos the scope holds as the operator changes it.
- At YOLO the planner approves its own plan inside an account scope, as it does inside named repos.

### Searching a large scope

When the scope holds more repos than the catalog's limit, the planner's search (part 2) also reads READMEs. It uses
GitHub's repository search, limited to the scope's account. A search held by GitHub's rate limit waits. It asks
nobody and spends nothing.

### What the plan left out

- The plan lists the repos it read, or found near the top of a search, and left out. Each has a one-line reason, so
  the operator can catch a repo the planner missed.
- The rest of the scope shows as a count, with why: not in the catalog, or not found by a search. The list is one
  click away.
- When the operator asks for a left-out repo, the planner plans again with it.
- A replan that adds a repo marks the repo as new.

## Pull requests

1. **The account scope.** The stored value, the choice in New goal and the count.
2. **Search over a large scope,** with GitHub's repository search and the wait for its rate limit.
3. **What the plan left out,** with the count of the rest and asking for a left-out repo.

## Checks

- The search runs against a fake. A test holds it on a rate limit and finds no need and no spend.
- Console tests cover the account picker, including when the list cannot be read, and the count.
