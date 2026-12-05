"""A task's own failure that many tasks shared is a pattern to read: Muxxy files and fixes no pattern."""

from meta_harness.health import rules, store


def _row(**more) -> dict:
    return {
        "signature": "sig-a", "state": rules.SUGGESTED, "kind": rules.DEFECT, "priority": rules.HIGH,
        "mark": rules.WORK, "kind_chosen": None, "summary": "Reviews ended unresolved.", **more,
    }  # fmt: skip


def test_a_work_line_many_tasks_shared_offers_no_filing_and_no_fix():
    shared = _row()
    assert store.pattern(shared)
    assert store.buttons(shared) == ["dismiss", "open_logs"]
    filed = _row(state=rules.FILED, issue_ref="o/r#1")
    assert "fix_it" not in store.buttons(filed)
    assert store.auto_start(filed) == {"state": "none", "why": ""}
    said = store.next_step({**shared, "buttons": store.buttons(shared)})
    assert said == "Many tasks ended this way. Muxxy starts no fix from it: a sysadmin reads it and decides."


def test_a_defect_by_its_own_mark_or_a_sysadmins_choice_is_filed_and_fixed_as_before():
    for row in (_row(mark=rules.DEFECT), _row(mark=None), _row(kind_chosen=rules.DEFECT)):
        assert not store.pattern(row)
        assert store.buttons(row) == ["file_issue", "dismiss", "open_logs"]
    # A work line that stayed its task's own is no defect, so no pattern.
    assert not store.pattern(_row(kind=rules.WORK))
