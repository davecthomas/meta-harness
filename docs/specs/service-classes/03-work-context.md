# 3. Work context

## Problem
Who a piece of work is for, who pays for it and who it acts as on GitHub are five hidden values (`user_keys._payer`,
`owners._asking`, `_admin`, `_named`, `acting._acting`). A caller that forgets one gets a default. Unnamed work
reads every user's rows and writes as the GitHub App, and an unnamed payer refused every Muxxy Health summary for
a day.

## Scope
Every place those values are set: requests, service calls, passes, activities. Out of scope: sign-in, key storage,
and the reads of those values, which each later class removes as it takes `Work`.

## Pattern
A required value object with named constructors. An argument cannot be forgotten.

## Interface
- `Work`, frozen: `for_user`, `is_admin`, `payer`, `acts_as`.
- Made only by `Work.from_request`, `Work.for_goal`, `Work.for_task` (in activities, by the interceptor) and
  `Work.for_deployment(reason)`. A workflow carries ids and never a `Work`.
- `work.run()` is the only code that sets the hidden values, which become private carriers until their last reader
  is gone. Each service keeps one resolver for keys and identities.
- The headers `X-MH-For` and `X-MH-For-Admin` keep their names.

## Depends on
Errors.

## Done when
Nothing sets a hidden value except `work.run()`, and work that named no `Work` is refused, never defaulted. The
five values are deleted when specs 5, 8 and 9 finish.
