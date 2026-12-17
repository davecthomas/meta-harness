"""A task's own failure that many tasks shared is a pattern: filed for a person to fix, never sent to the
self-healing goal."""

from meta_harness.health import rules, store


def _row(**more) -> dict:
    return {
        "signature": "sig-a", "state": rules.SUGGESTED, "kind": rules.DEFECT, "priority": rules.HIGH,
        "shared_work": True, "kind_chosen": None, "summary": "Reviews ended unresolved.", **more,
    }  # fmt: skip


def test_a_work_line_many_tasks_shared_offers_filing_and_no_fix():
    shared = _row()
    assert store.pattern(shared)
    assert store.buttons(shared) == ["file_issue", "dismiss", "open_logs"]
    filed = _row(state=rules.FILED, issue_ref="o/r#1")
    assert "send" not in store.buttons(filed) and not store.labeled(filed)
    with_hold = _row(state=rules.FILED, issue_ref="o/r#1", first_dismissed_at="2026-12-01")
    assert "send" not in store.buttons(with_hold)
    said = store.next_step({**shared, "buttons": store.buttons(shared)})
    assert (
        said == "Many tasks ended this way, so it needs a person to fix it. Press File issue to file an issue for them."
    )


def test_a_defect_by_its_own_mark_or_a_sysadmins_choice_is_filed_and_fixed_as_before():
    for row in (_row(shared_work=False), _row(shared_work=None), _row(kind_chosen=rules.DEFECT)):
        assert not store.pattern(row)
        assert store.buttons(row) == ["file_issue", "dismiss", "open_logs"]
    # A work line that stayed its task's own is no defect, so no pattern.
    assert not store.pattern(_row(kind=rules.WORK))


def _seen(level: str, *named: str) -> rules.Sighting:
    from datetime import UTC, datetime

    return rules.Sighting(datetime(2026, 12, 5, tzinfo=UTC), "tasks", level, 1, tuple(named))


def test_a_defect_only_for_how_many_tasks_shared_it_is_told_apart():
    """Production's four, 2026-12-05: unmarked warnings, each naming a task, that named three or more in a week."""
    three = [_seen("WARNING", "t-1"), _seen("WARNING", "t-2"), _seen("WARNING", "t-3")]
    now = three[0].at
    assert rules.kind(None, three, False, now=now) == rules.DEFECT and rules.shared(None, three)
    # Two tasks: still their own work, so nothing is shared.
    assert rules.kind(None, three[:2], False, now=now) == rules.WORK and not rules.shared(None, three[:2])
    # How loud a line is says nothing: an error naming a task is shared like a warning.
    assert rules.shared(None, [*three, _seen("ERROR", "t-4")])
    # A line that names nothing, and a line its call marked a defect, are Muxxy's own faults.
    assert not rules.shared(None, [*three, _seen("WARNING")])
    assert not rules.shared(rules.DEFECT, three)
    # A line marked work is shared from ten names up, as `kind` makes it a defect.
    ten = [_seen("WARNING", f"t-{n}") for n in range(rules.WORK_SPREAD)]
    assert rules.shared(rules.WORK, ten) and not rules.shared(rules.WORK, ten[:9])
