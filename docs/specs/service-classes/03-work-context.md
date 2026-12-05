# 3. Work context

## Problem
Who a piece of work is for, who pays for it and who it acts as on the code host are five hidden values
(`user_keys._payer`, `owners._asking`, `_admin`, `_named`, `acting._acting`) with three startup hooks. A caller that
forgets to set one gets a default. Two defaults fail open: "nobody asking" reads every user's rows, and an empty
identity writes as the GitHub App. A third refused every Muxxy Health summary for a day.

## Scope
Every place those values are set or read: 11 that set a payer, 14 that read who is asking, 11 that set an identity.
Out of scope: how sign-in works and how keys are stored.

## Pattern
A required value object with named constructors. The fact must travel with the work, and an argument cannot be
forgotten.

## Interface
- `Work`, frozen, holding `for_user`, `is_admin`, `payer` and `acts_as`.
- Made only by `Work.from_request(request)`, `Work.for_goal(goal)` and `Work.for_deployment(reason)`.
- Every interface in specs 4 to 11 that touches users' data, money or the code host takes a `Work`.

## Depends on
Errors.

## Done when
The five hidden values and the three hooks are deleted, and a check fails a `ContextVar` that carries identity.
The two fail-open defaults are closed first, before the rest moves.
