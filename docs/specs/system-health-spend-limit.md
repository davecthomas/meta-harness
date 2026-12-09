# System health's monthly cap as a spend limit

## Where things are

Every direct model call passes `spend.allow` before it is sent and `spend.record` after (`src/meta_harness/spend.py`).
A limit is a `spend.Limit` registered once with `spend.limit`, and `allow` refuses a call any covering limit has
reached. Narratives' daily cap is one (`planner/narratives.py`). AGENTS.md says no feature holds a limit of its own.

System health does. `health/starting.over_monthly_budget` holds `monthly_budget` against the month's spend: its
calls' costs from its own table, `planner.health_spend` (`health/spend.py`), plus what its open goals spent and may
still spend. An automatic start and a summary both call it.

## Change

- System health's cap is a `spend.Limit` registered in `health/`, over the month, for System health's purposes. Its
  `before` adds what System health's goals spent and may still spend, which the run service holds and `spend` does
  not. An automatic start and a summary ask `spend.over`, and `over_monthly_budget` goes.
- System health's calls are recorded by `spend.record` under its purposes, with the problem's signature, so the
  counts and averages `health/spend.py` reads come from the one ledger. Its own table is still read for the month
  it was last written in. A later pull request drops it, as migrations only add.
- Narratives' `before`, which reads `planner.narrative_spend` for days before the one ledger, goes: those days have
  passed. A later pull request drops that table.
- A test fails a module other than `spend.py` that reads a spend table or sums spending to hold it against a cap.

Paths: src/meta_harness/spend.py, src/meta_harness/health, src/meta_harness/planner/narratives.py, tests/health,
tests/test_spend.py

## Tests

- System health's start and summary are refused once the month's calls and its goals' spend reach `monthly_budget`,
  with the refusal `spend` gives, naming `monthly_budget` and where to raise it.
- A month with spend in the old table and in the ledger counts both.
- The new test fails a module that sums `planner.health_spend` or `planner.narrative_spend`.
