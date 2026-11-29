"""Each change to a user's own settings is on the record, by setting, with its old and new value."""

from meta_harness.planner import service


def test_only_the_settings_that_changed_are_recorded_by_their_path():
    before = {"planner": {"autonomy": "yolo", "repos": ["o/a"]}, "appearance": "dark", "notifications": True}
    after = {"planner": {"autonomy": "standard", "repos": ["o/a"]}, "appearance": "light", "notifications": True}

    assert service._changed_settings(before, after) == {
        "appearance": {"from": "dark", "to": "light"},
        "planner.autonomy": {"from": "yolo", "to": "standard"},
    }
    assert service._changed_settings(before, before) == {}
