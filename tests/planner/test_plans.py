"""A plan's drafts: which hold together, in what order their issues are created, and how a body names them."""

from meta_harness.planner import planning, plans

REPOS = ["o/a", "o/b"]


def draft(draft_id: str, depends_on: tuple = (), repo: str = "o/a", **fields) -> dict:
    body = f"Build {draft_id}.\n\n## Acceptance checks\n\n- make test"
    return {
        "draft_id": draft_id,
        "repo": repo,
        "title": f"Build {draft_id}",
        "body": body,
        "labels": [],
        "depends_on": list(depends_on),
        **fields,
    }


def test_a_plan_whose_drafts_hold_together_is_valid():
    drafts = [draft("store"), draft("api", ("store", "o/b#12")), draft("ui", ("api",), repo="o/b")]
    assert plans.validate(drafts, REPOS) == []


def test_each_reason_a_plan_is_invalid_names_its_draft():
    assert plans.validate([], REPOS) == ["the plan has no drafts"]
    reasons = plans.validate(
        [
            draft("store", ("nothing-here",)),
            draft("store"),
            draft("api", repo="o/elsewhere"),
            draft("ui", body="No checks named."),
            draft("Bad Id"),
            draft("blank", title=""),
        ],
        REPOS,
    )
    assert "draft id 'store' is used by 2 drafts" in reasons
    assert "store: depends on nothing-here, which is no draft and no issue (owner/repo#number)" in reasons
    assert "api: repo o/elsewhere is not one of the goal's (o/a, o/b)" in reasons
    assert "ui: its body needs a '## Acceptance checks' section" in reasons
    assert "Bad Id: a draft id is lowercase letters, digits and hyphens, at most 40" in reasons
    assert "blank: needs a title" in reasons


def test_a_tasks_checks_count_under_any_heading_an_issues_checks_are_read_under():
    # The headings an issue's checks are read under (issue_text.CHECK_HEADINGS), as the builder and the sizer read
    # them, not only the one the planning prompt asks for.
    named = [
        draft("criteria", body="Build it.\n\n## Acceptance criteria\n\n- `make test`"),
        draft("done", body="Build it.\n\n### Done when:\n\n- make test"),
    ]
    assert plans.validate(named, REPOS) == []
    # A heading with nothing under it names no check.
    empty = plans.validate([draft("empty", body="Build it.\n\n## Acceptance checks\n\nNone yet.")], REPOS)
    assert empty == ["empty: its body needs a '## Acceptance checks' section"]


def test_drafts_that_depend_on_each_other_in_a_cycle_are_refused_with_the_cycle():
    reasons = plans.validate([draft("a", ("b",)), draft("b", ("c",)), draft("c", ("a",)), draft("d")], REPOS)
    assert reasons == ["the plan's tasks depend on each other in a cycle: a -> b -> c -> a"]


def test_issues_are_created_with_each_draft_after_what_it_depends_on():
    drafts = [draft("ui", ("api",)), draft("api", ("store",)), draft("docs"), draft("store")]
    assert [d["draft_id"] for d in plans.ordered(drafts)] == ["store", "api", "ui", "docs"]


def test_the_last_call_for_a_draft_id_is_the_draft_in_first_seen_order():
    events = [
        {"position": 3, "payload": draft("api", title="Second thoughts")},
        {"position": 1, "payload": draft("api")},
        {"position": 2, "payload": {**draft("store"), "labels": ["x", ""], "extra": "dropped"}},
    ]
    drafts = plans.latest_drafts(events)
    assert [(d["draft_id"], d["title"]) for d in drafts] == [("api", "Second thoughts"), ("store", "Build store")]
    assert drafts[1]["labels"] == ["x"] and "extra" not in drafts[1]


def test_an_issues_body_names_the_issues_its_dependencies_became():
    created = {"store": "github:o/a#41", "shared": "github:o/b#7"}
    body = planning.issue_body(draft("api", ("store", "shared", "o/b#12")), created)
    assert body.endswith("- make test\n\nDepends on: #41, o/b#7, o/b#12\n")
    assert planning.issue_body(draft("store"), {}) == draft("store")["body"] + "\n"


def test_a_goal_with_no_label_of_its_own_gets_one_from_its_id():
    assert planning.goal_label({"id": "g-7bd41fcd41c3"}) == "meta-harness:goal-g-7bd41f"


def test_the_planning_settings_name_a_candidate_and_a_spend_limit():
    planning.check_settings()
    config = planning.settings()
    assert config["candidate"].startswith("harness:pi-plan/")


# --- A plan over the issues a goal already has ---------------------------------------------------------

ISSUES = [{"ref": f"jira:VL-{n}", "repo": "o/r", "title": f"Issue {n}"} for n in (1, 2, 3)]


def item(ref: str, decision: str = "keep", **fields) -> dict:
    return plans.clean_item({"ref": ref, "decision": decision, "reason": "because", **fields})


def test_every_issue_gets_one_decision_and_one_the_planner_said_nothing_of_is_kept():
    decided = plans.complete([item("jira:VL-2", "leave_out"), item("jira:VL-9")], ISSUES)

    assert [(i["ref"], i["decision"]) for i in decided] == [
        ("jira:VL-1", "keep"),
        ("jira:VL-2", "leave_out"),
        ("jira:VL-3", "keep"),
        ("jira:VL-9", "keep"),
    ]
    [unknown] = plans.validate([], ["o/r"], decided, ISSUES)
    assert unknown == "jira:VL-9: is not one of the goal's issues, so the plan cannot decide on it"


def test_a_plan_of_kept_issues_needs_no_new_task_but_must_run_something():
    kept = plans.complete([], ISSUES)
    assert plans.validate([], ["o/r"], kept, ISSUES) == []
    none = [item(i["ref"], "leave_out") for i in ISSUES]
    assert plans.validate([], ["o/r"], none, ISSUES) == ["the plan runs nothing: it has no new task and keeps no issue"]


def test_a_split_names_drafts_that_replace_the_issue_and_nothing_waits_on_what_the_plan_takes_out():
    drafts = [draft("store", repo="o/r"), draft("api", ("store", "jira:VL-1"), repo="o/r")]
    good = [
        item("jira:VL-1"),
        item("jira:VL-2", "split", replaced_by=["store", "api"]),
        item("jira:VL-3", depends_on=["api", "jira:VL-1"]),
    ]
    assert plans.validate(drafts, ["o/r"], good, ISSUES) == []

    bad = [
        item("jira:VL-1", "split"),
        item("jira:VL-2", "split", replaced_by=["nope"]),
        item("jira:VL-3", "merge", depends_on=["jira:VL-3"]),
    ]
    reasons = plans.validate([draft("store", ("jira:VL-1",), repo="o/r")], ["o/r"], bad, ISSUES)
    assert "store: waits on jira:VL-1, which the plan splits: wait on the tasks that replace it" in reasons
    assert "jira:VL-1: is split, so name the new tasks that replace it" in reasons
    assert "jira:VL-2: is replaced by nope, which is no draft of the plan" in reasons
    assert "jira:VL-3: its decision is 'merge', not one of keep, split, leave_out" in reasons
    left = [item("jira:VL-1", "leave_out"), item("jira:VL-2", depends_on=["jira:VL-1"]), item("jira:VL-3")]
    assert plans.validate([], ["o/r"], left, ISSUES) == ["jira:VL-2: waits on jira:VL-1, which the plan leaves out"]


def test_a_cycle_through_an_existing_issue_and_a_new_task_is_refused():
    drafts = [draft("store", ("jira:VL-1",), repo="o/r")]
    looped = [item("jira:VL-1", depends_on=["store"]), item("jira:VL-2"), item("jira:VL-3")]

    [reason] = plans.validate(drafts, ["o/r"], looped, ISSUES)

    assert reason.startswith("the plan's tasks depend on each other in a cycle: ") and "jira:VL-1" in reason


def test_a_planning_runs_last_word_on_an_issue_and_its_last_summary_are_the_plans():
    events = [
        {"position": 1, "payload": {"ref": "jira:VL-1", "decision": "split", "reason": "Big", "replaced_by": ["a"]}},
        {
            "position": 2,
            "payload": {"ref": "jira:VL-1", "decision": "keep", "reason": " Fine after all ", "depends_on": ["a", "a"]},
        },
    ]
    assert plans.latest_items(events) == [
        {
            "ref": "jira:VL-1",
            "decision": "keep",
            "kind": "",
            "reason": "Fine after all",
            "depends_on": ["a"],
            "replaced_by": [],
        }
    ]
    summaries = [
        {"position": 4, "payload": {"summary": " Second. ", "gaps": ["None covers export", ""]}},
        {"position": 3, "payload": {"summary": "First."}},
    ]
    assert plans.latest_summary(summaries) == ("Second.", ["None covers export"])
    assert plans.latest_summary([]) == ("", [])


def test_the_shipped_configuration_plans_every_goal_and_its_settings_are_checked():
    from meta_harness.config import kinds

    shipped = planning.settings()
    assert shipped["goals"] == "all", "every goal is planned before its tasks run, as shipped"
    assert planning.tracks_new_tasks() is True
    planning.check_settings()
    assert kinds.check_planning(shipped, None) == []

    def reasons(**changed) -> list[str]:
        return kinds.check_planning({**shipped, **changed}, None)

    assert reasons(goals="some") == [
        "goals must be one of all, from_description: which goals are planned before their tasks run"
    ]
    assert reasons(max_issues=0)[0].startswith("max_issues must be a whole number above 0")
    assert reasons(max_usd="0")[0].startswith("max_usd must be an amount above 0")
    assert reasons(candidate="claude:x")[0].startswith("candidate must be harness:<profile>/<engine>:<model>")
    assert reasons(track_new_tasks="yes")[0].startswith("track_new_tasks must be true or false")
    assert reasons(goals="from_description", track_new_tasks=False) == []


def test_the_planning_candidates_profile_must_exist_and_be_able_to_record_a_plan():
    from meta_harness.config import kinds

    shipped = planning.settings()
    profiles = {
        "profiles": {
            "profiles": {"pi-plan": {"tools": ["read", "create_issue"]}, "pi-lean": {"tools": ["read", "write"]}}
        }
    }

    assert kinds.check_planning(shipped, profiles) == []
    [gone] = kinds.check_planning({**shipped, "candidate": "harness:pi-gone/claude:m"}, profiles)
    assert gone == "candidate names the profile pi-gone, which does not exist: pick one of pi-lean, pi-plan"
    [toolless] = kinds.check_planning({**shipped, "candidate": "harness:pi-lean/claude:m"}, profiles)
    assert "has no create_issue tool" in toolless and "Pick a planning profile" in toolless


def test_a_draft_that_names_a_whole_top_level_directory_gets_a_gap_saying_what_it_costs():
    from meta_harness.planner import plans

    drafts = [
        {
            "draft_id": "a",
            "title": "Capture summaries",
            "body": "Do it.\n\nPaths: src/meta_harness/run_service/review.py, tests",
        },
        {
            "draft_id": "b",
            "title": "Narrow",
            "body": "Do it.\n\nPaths: console/src/features/goals/GoalPage.tsx, Makefile.am",
        },
    ]
    [gap] = plans.broad_path_gaps(drafts)
    assert gap.startswith("Capture summaries names the whole tests directory as its paths")
    assert gap.endswith("Name the files it changes instead")
    assert plans.broad_paths("Paths: tests, src, docs/x.md") == ["tests", "src"]


def test_a_task_a_revision_splits_again_is_renamed_in_the_issue_that_named_it():
    """On 2026-12-04 a YOLO goal's issues kept naming tasks a resize had split again, and every later version
    was invalid. A revision's removed tasks are followed to what replaced them, through any number of rounds."""
    from meta_harness.planner import plans

    def draft(draft_id: str) -> dict:
        return {"draft_id": draft_id, "title": draft_id, "body": "", "depends_on": [], "repo": "o/r"}

    previous = [draft("a"), draft("b")]
    changed = [draft("a1"), draft("a2"), draft("b1")]
    decisions = [
        {"ref": "a", "decision": "split", "replaced_by": ["a1", "a2"]},
        {"ref": "b", "decision": "split", "replaced_by": ["b1"]},
    ]
    removed = plans.replaced(previous, changed, decisions)
    assert removed == {"a": ["a1", "a2"], "b": ["b1"]}
    items = [
        {"ref": "jira:VL-1", "decision": "split", "replaced_by": ["a", "b"]},
        {"ref": "jira:VL-2", "decision": "keep", "replaced_by": []},
    ]
    assert plans.renamed(items, removed) == [
        {"ref": "jira:VL-1", "decision": "split", "replaced_by": ["a1", "a2", "b1"]},
        {"ref": "jira:VL-2", "decision": "keep", "replaced_by": []},
    ]
    # A second round renames through the first, a task left out drops away, and a cycle ends.
    assert plans.renamed(items, {"a": ["a1"], "a1": ["a1x"], "b": []}) == [
        {"ref": "jira:VL-1", "decision": "split", "replaced_by": ["a1x"]},
        items[1],
    ]
    assert plans.renamed(items, {"a": ["b"], "b": ["a"]})[0]["replaced_by"] == []


MANUAL = "Open the page.\n\n## Acceptance checks\n\n- Checked in Chrome before the merge"


def test_the_plan_check_refuses_a_task_whose_acceptance_checks_are_all_manual():
    said = "This task asks for a step only a person can do. Leave it out of the tasks."
    reasons = plans.problems([draft("phone", body=MANUAL), draft("ok")], REPOS)
    assert reasons == [(["phone"], f"phone: {said}", said)]
    mixed = "Build.\n\n## Acceptance checks\n\n- `make test`\n- Checked in Chrome"
    assert plans.validate([draft("mixed", body=mixed)], REPOS) == []


def test_the_plan_check_reads_a_command_check_as_a_command_whatever_words_it_holds():
    commands = (
        "`uv run pytest -q tests/approvals`",
        "`uv run pytest -q tests/planner/test_plan_review.py -k approve`",
        "pnpm test -- run in the browser",
        "uv run pytest -q tests/approvals",
    )
    for check in commands:
        body = f"Build.\n\n## Acceptance checks\n\n- {check}"
        assert plans.validate([draft("cmd", body=body)], REPOS) == [], check
    said = "This task asks for a step only a person can do. Leave it out of the tasks."
    for check in ("Checked in Chrome before the merge", "The owner approves the change"):
        body = f"Build.\n\n## Acceptance checks\n\n- {check}"
        assert plans.problems([draft("person", body=body)], REPOS) == [(["person"], f"person: {said}", said)], check


def test_a_plan_drafted_from_an_issue_asking_for_a_chrome_check_has_no_task_for_it_and_names_it_in_gaps():
    import asyncio

    class FakeEvents:
        """The events a fake model's tool calls leave: one real task, a summary naming the manual step."""

        def read(self, *_args, **_kwargs):
            gap = "Checking the phone layout in Chrome before the merge is a step only a person can do."
            return {
                "events": [
                    {"position": 1, "event_type": "issue_drafted", "payload": draft("layout")},
                    {
                        "position": 2,
                        "event_type": "plan_summarized",
                        "payload": {"summary": "Fix the layout.", "gaps": [gap]},
                    },
                ]
            }

    goal = {"repos": REPOS}
    found = asyncio.run(planning.gather(goal, {"id": "t", "status": "closed"}, FakeEvents(), []))
    assert [d["draft_id"] for d in found["drafts"]] == ["layout"]
    assert not any("Chrome" in d["title"] or "Chrome" in d["body"] for d in found["drafts"])
    assert any("Chrome" in g for g in found["gaps"])
    assert found["invalid"] == []


def test_a_check_changed_under_any_checks_heading_changes_the_task_and_the_same_checks_change_nothing():
    """A plan's diff read its checks only under `## Acceptance checks`, so a check changed under `## Tests` or
    `## Done when` read as a reworded task. It reads them under every heading the planner does (issue_text)."""
    tests = draft("api", body="Build api.\n\n## Tests\n\n- `uv run pytest -q tests/api`\n\n## Notes\n\nSoon.")
    done = draft("ui", body="Build ui.\n\n### Done when:\n\n- [ ] the page loads\n")
    before = {"drafts": [tests, done]}
    changed_tests = {**tests, "body": tests["body"].replace("tests/api", "tests/api_v2")}
    changed_done = {**done, "body": done["body"].replace("the page loads", "the page loads fast")}

    found = plans.diff(before, {"drafts": [changed_tests, changed_done]})

    assert [e["id"] for e in found["changed"]] == ["api", "ui"] and found["reworded"] == []
    # The same checks, spaced or worded around differently, are no change to them.
    respaced = {**tests, "body": tests["body"].replace("- `uv run", "-   `uv  run").replace("Soon.", "Later.")}
    unchanged = plans.diff(before, {"drafts": [respaced, done]})
    assert unchanged["changed"] == [] and [e["id"] for e in unchanged["reworded"]] == ["api"]
    assert plans.diff_lines(plans.diff(before, before)) == ["No task changes"]


def test_a_wait_on_an_issue_of_any_tracker_outside_the_plan_is_no_problem():
    for ref in ("jira:VL-12", "github:o/r#12", "mh:i-0123456789ab", "o/r#12", "VL-12"):
        assert plans.problems([draft("a", (ref,))], REPOS) == [], ref
    [found] = plans.problems([draft("a", ("nonsense",))], REPOS)
    assert found.names == ["a"]


def test_a_plain_ref_a_plan_waits_on_is_saved_as_its_full_ref():
    drafts, items = plans.with_full_refs(
        [draft("a", ("o/r#12", "VL-12", "b", "jira:VL-13")), draft("b")],
        [item("jira:VL-1", depends_on=["o/r#3"])],
        [{"ref": "jira:VL-1"}],
    )
    assert drafts[0]["depends_on"] == ["github:o/r#12", "jira:VL-12", "b", "jira:VL-13"]
    assert items[0]["depends_on"] == ["github:o/r#3"]


def test_a_problem_names_its_draft_and_one_about_the_whole_plan_names_nothing():
    [found] = plans.problems([draft("a", repo="x/y")], REPOS)
    assert found.names == ["a"]
    [found] = plans.problems([], REPOS)
    assert found.names == []


def test_a_plan_finds_every_part_done_only_when_nothing_else_is_left():
    item = {"ref": "gh:o/r#1", "decision": "leave_out", "kind": "already_done"}
    plan = {"drafts": [], "items": [item, {**item, "kind": "same_work"}], "gaps": ["Already done: it is in main"]}

    assert plans.all_done(plan)
    assert plans.all_done({**plan, "gaps": []})
    assert plans.all_done({**plan, "items": []}), "a goal with no issues whose gaps all say so"
    assert not plans.all_done(None)
    assert not plans.all_done({**plan, "drafts": [{"draft_id": "a"}]})
    assert not plans.all_done({**plan, "gaps": ["Already done: x", "Which format?"]})
    assert not plans.all_done({**plan, "items": [{**item, "kind": "person"}]})
    assert not plans.all_done({**plan, "items": [{**item, "decision": "keep"}]})
    assert not plans.all_done({"drafts": [], "items": [], "gaps": []}), "an empty plan found nothing"


def test_an_already_done_gap_has_no_button_and_is_not_settled_with_the_rest():
    from meta_harness.planner import plan_questions

    plan = {"gaps": ["Already done: it is in main", "Which format?"], "gap_choices": {}}
    done, other = (plan_questions._of_gap(plan, gap, "") for gap in plan["gaps"])

    assert done["buttons"] == []
    assert [b["action"] for b in other["buttons"]] == ["settle_gap", "write_answer"]
    assert plan_questions.settle_all(plan, [done, other]) == ""
