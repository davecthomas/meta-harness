"""The outbound pipeline: every text written for people goes through its stages, in order, or is refused."""

import asyncio
import re
from pathlib import Path

import pytest

from meta_harness import fallback, outbound
from meta_harness.outbound import credentials, stages
from meta_harness.run_service import provenance, writing
from meta_harness import code_hosts
from meta_harness.trackers import GitHubTracker, OwnTracker
from meta_harness.planner import left_out
from meta_harness.trackers.jira import JiraTracker, wiki

SRC = Path(__file__).resolve().parents[2] / "src" / "meta_harness"
GH_TOKEN = "ghp_" + "a1B2" * 9


def _prepare(text: str, **context) -> outbound.Checked:
    fields = {"destination": outbound.GITHUB, "kind": outbound.COMMENT, "source": outbound.FIXED, **context}
    return asyncio.run(outbound.prepare(text, outbound.Context(**fields)))


@pytest.fixture(autouse=True)
def redaction_on(monkeypatch):
    """Credential redaction turned on, as a deployment's task policy turns it on (test_credentials.py has
    the switch itself)."""
    monkeypatch.setattr(credentials, "enabled", lambda: True)


@pytest.fixture
def no_pass(monkeypatch):
    """The writing pass, recorded and not run: each text it is given, returned as it was."""
    seen: list[str] = []

    async def check_all(texts, transport=None, **how):
        seen.extend(texts)
        return [writing.Outcome(text=t) for t in texts]

    monkeypatch.setattr(writing, "check_all", check_all)
    return seen


def test_a_secret_is_redacted_whoever_wrote_the_text_and_before_any_model_sees_it(no_pass):
    key = "-----BEGIN RSA PRIVATE KEY-----\nMIIabc\n-----END RSA PRIVATE KEY-----"
    text = f"The log shows {GH_TOKEN}, Authorization: Bearer {'x' * 30} and\n{key}\nthen it passed."

    for source in outbound.SOURCES:
        made = _prepare(text, source=source)
        assert GH_TOKEN not in made and "MIIabc" not in made and "x" * 30 not in made
        assert made.count("[redacted]") == 3 and made.endswith("then it passed.")
    assert all(GH_TOKEN not in seen for seen in no_pass), "the writing pass's model never sees the secret"
    assert outbound.redactions([_prepare(text)]) == 3
    assert _prepare("ghp_short and sk-1 are not secrets") == "ghp_short and sk-1 are not secrets"


def test_only_model_written_text_goes_through_the_writing_pass_its_titles_included(no_pass):
    _prepare("A model wrote this.", source=outbound.GENERATED)
    _prepare("We wrote this.", source=outbound.FIXED)
    _prepare("An operator wrote this.", source=outbound.PERSON)
    _prepare("A finding's evidence.", source=outbound.AS_WRITTEN)
    _prepare("A model's title", source=outbound.GENERATED, kind=outbound.TITLE)
    _prepare("An operator's title", source=outbound.PERSON, kind=outbound.TITLE)
    assert no_pass == ["A model wrote this.", "A model's title"]


def test_private_text_is_redacted_and_never_sent_to_the_writing_pass(no_pass: list[str]) -> None:
    text = f"Moreover, the log shows {GH_TOKEN}."
    made = _prepare(text, source=outbound.GENERATED, private=True)
    assert made == "Moreover, the log shows [redacted]." and no_pass == []


@pytest.mark.parametrize("blocked", [False, True])
def test_a_stage_that_stops_private_text_keeps_its_words_out_of_the_error_and_the_log(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, blocked: bool
) -> None:
    class Stops(stages.Stage):
        name = "review"

        async def run(self, text: str, context: outbound.Context) -> outbound.Result:
            if blocked:
                return outbound.Result(text, blocked="it names a host. Take the host out, then post again")
            raise RuntimeError(text)

    monkeypatch.setattr(stages, "STAGES", (Stops(),))
    with pytest.raises(outbound.Blocked) as stopped:
        _prepare("private words", private=True)
    assert stopped.value.stage == "review" and not stopped.value.text
    assert "private words" not in str(stopped.value) + caplog.text


def _rewrites_to(monkeypatch, written: str) -> None:
    async def check_all(texts, transport=None, **how):
        return [writing.Outcome(text=written, before=t, findings=1, rewritten=True, kept=True) for t in texts]

    monkeypatch.setattr(writing, "check_all", check_all)


def test_a_titles_rewrite_is_one_line_with_no_full_stop(monkeypatch):
    _rewrites_to(monkeypatch, "Export  one file\tper day.")
    made = _prepare("Robust exports that weave a tapestry", source=outbound.GENERATED, kind=outbound.TITLE)
    assert made == "Export one file per day"
    [outcome] = outbound.writing_outcomes([made])
    assert outcome.kept and outcome.text == "Export one file per day"


def test_a_title_the_rewrite_breaks_into_lines_or_empties_stays_as_the_model_wrote_it(monkeypatch):
    for written in ("Export files\n\nOne per day", ""):
        _rewrites_to(monkeypatch, written)
        made = _prepare("Robust exports", source=outbound.GENERATED, kind=outbound.TITLE)
        assert made == "Robust exports"
        [outcome] = outbound.writing_outcomes([made])
        assert not outcome.kept and outcome.text == "Robust exports"


def test_plain_gives_texts_for_muxxys_pages_and_a_blocked_one_as_written(monkeypatch):
    async def check_all(texts, transport=None, **how):
        return [
            writing.Outcome(text="", before=t, kept=True, emptied=True)
            if t == "all slop"
            else writing.Outcome(text=t.upper(), before=t, kept=True)
            for t in texts
        ]

    monkeypatch.setattr(writing, "check_all", check_all)
    made = asyncio.run(outbound.plain(["fine", "all slop"]))
    assert [str(m) for m in made] == ["FINE", "all slop"]
    [title] = asyncio.run(outbound.plain(["a name"], outbound.TITLE))
    assert title == "A NAME" and title.context.kind == outbound.TITLE


def test_the_writing_pass_rewrite_is_what_is_posted_and_its_outcome_rides_on_the_text(monkeypatch):
    async def check_all(texts, transport=None, **how):
        return [writing.Outcome(text="Plain words.", before=texts[0], findings=2, rewritten=True, kept=True)]

    monkeypatch.setattr(writing, "check_all", check_all)
    made = _prepare("A rich tapestry of words.", source=outbound.GENERATED)
    assert made == "Plain words."
    [outcome] = outbound.writing_outcomes([made])
    assert outcome.kept and writing.record("comment", [outcome])["kept"] == 1
    assert outbound.writing_outcomes([_prepare("Fixed.")]) == [None]


def test_a_text_is_cut_to_what_its_destination_takes_and_says_so(no_pass):
    long = "word " * 20000
    jira = _prepare(long, destination=outbound.JIRA, kind=outbound.BODY)
    assert len(jira) < 31200 and jira.endswith("characters did not fit here.]")
    assert len(_prepare(long, kind=outbound.BODY)) > len(jira), "GitHub takes more than Jira"
    title = _prepare("A title " * 60, kind=outbound.TITLE)
    assert len(title) <= 250 and title.endswith("…")
    assert _prepare("Short.") == "Short."


def test_the_provenance_line_goes_last_after_the_cut_and_never_on_a_title(no_pass):
    signed = provenance.Provenance(provenance.COMMENT, goal="g-1")
    made = _prepare("word " * 20000, destination=outbound.JIRA, kind=outbound.BODY, provenance=signed)
    assert made.endswith(provenance.line(signed)) and "did not fit here.]\n\nProvenance:" in made
    assert [o.stage for o in made.report] == ["redact", "fit", "stamp"]
    assert "Provenance" not in _prepare("A title", kind=outbound.TITLE, provenance=signed)
    cut = _prepare("word " * 20000, destination=outbound.JIRA, provenance=signed)
    assert len(cut) < 31200 and cut.endswith("did not fit here.]\n\nPosted by Muxxy for goal g-1")


@pytest.fixture
def console(monkeypatch):
    """The console's addresses, as the deploy sets them on every service, and the names its pages show."""
    monkeypatch.setenv("MH_CONSOLE_ORIGIN", "https://muxxy.example.app/, https://old.example.app")
    shown = {("task", "t-2"): "Fix the login page", ("goal", "g-1"): "Sign-in works"}

    async def of(what, ident):
        return shown.get((what, ident), "")

    monkeypatch.setattr(stages.names, "of", of)
    return shown


def test_a_plan_s_left_out_comment_on_jira_ends_with_one_line(no_pass, console):
    """The comment that tells an issue a plan left it out is made of a part prepared on its own and this code's
    words: it ends with one line that says Muxxy posted it."""
    posted: list[tuple[str, str]] = []

    class Tracker:
        async def comment(self, ref, body):
            posted.append((ref, str(body)))

    left = left_out.LeftOut(ref="jira:VL-9", title="An issue", kind="issue", reason="It is a duplicate.", waits_on=[])
    asyncio.run(left_out.announce(Tracker(), left, {"id": "g-1", "statement": "Sign-in works"}, "dave@example.com"))
    [(ref, body)] = posted
    assert ref == "jira:VL-9" and body.count(provenance.POSTED_BY) == 1
    assert body.startswith('The goal "Sign-in works" (g-1) left this issue out of its plan. Why:\n\nIt is a duplicate.')
    assert body.endswith(
        'Posted by Muxxy for goal "Sign-in works" ([https://muxxy.example.app/goals/g-1](https://muxxy.example.app/goals/g-1))'
    )


def test_a_jira_comment_ends_with_one_line_naming_who_posted_it_and_for_what(no_pass, console):
    """Muxxy signs in to Jira with a person's account, so a comment there ends with one readable line that says
    Muxxy posted it, and for which task or goal, by the name its page shows and a link to that page, in place of
    the provenance line."""
    jira = {"destination": outbound.JIRA}
    task = provenance.Provenance(provenance.COMMENT, goal="g-1", task="t-2", model="harness:pi/claude:opus")
    made = _prepare("The task started.", provenance=task, **jira)
    assert (
        made
        == 'The task started.\n\nPosted by Muxxy for task "Fix the login page" ([https://muxxy.example.app/tasks/t-2](https://muxxy.example.app/tasks/t-2))'
    )
    goal = provenance.Provenance(provenance.COMMENT, goal="g-1")
    assert _prepare("Planning.", provenance=goal, **jira).endswith(
        '\n\nPosted by Muxxy for goal "Sign-in works" ([https://muxxy.example.app/goals/g-1](https://muxxy.example.app/goals/g-1))'
    )
    assert _prepare("Left out.", **jira) == "Left out.\n\nPosted by Muxxy"
    assert _prepare("", **jira) == "Posted by Muxxy"
    # Prepared again, as a text made of prepared parts is, or one that ends with an older version's line: one line.
    assert _prepare(str(made), provenance=task, **jira) == made
    assert _prepare(f"The task started.\n\n{provenance.line(task)}", provenance=task, **jira) == made
    # A text made of parts prepared on their own, each signed, carries one line, at its end.
    parts = [_prepare("The goal left this issue out.", **jira), _prepare("It is a duplicate.", **jira)]
    joined = _prepare("\n\n".join(parts), provenance=goal, **jira)
    assert joined == (
        "The goal left this issue out.\n\nIt is a duplicate.\n\n"
        'Posted by Muxxy for goal "Sign-in works" ([https://muxxy.example.app/goals/g-1](https://muxxy.example.app/goals/g-1))'
    )
    # A comment elsewhere, and a Jira issue's own text, keep the provenance line, which reads back.
    assert _prepare("The task started.", provenance=task) == f"The task started.\n\n{provenance.line(task)}"
    assert _prepare("Left out.") == "Left out."
    body = _prepare("An issue.", destination=outbound.JIRA, kind=outbound.BODY, provenance=task)
    assert body == f"An issue.\n\n{provenance.line(task)}" and provenance.parse(body)[0]["task"] == "t-2"


def test_the_posted_name_goes_through_the_rules_and_the_id_stands_in_when_it_cannot(no_pass, console, monkeypatch):
    jira = {"destination": outbound.JIRA}
    task = provenance.Provenance(provenance.COMMENT, task="t-2")
    link = "([https://muxxy.example.app/tasks/t-2](https://muxxy.example.app/tasks/t-2))"
    console[("task", "t-2")] = f'Rotate the "{GH_TOKEN}" key ' + "now " * 100
    made = _prepare("Done.", provenance=task, **jira)
    # Redacted as the rest of the text is, after its own quotes and brackets are read as written, so it reads
    # "[redacted]" as the rest of the comment does.
    assert GH_TOKEN not in made and "'[redacted]'" in made, "a name is redacted as the rest of the text is"
    assert made.startswith("Done.\n\nPosted by Muxxy for task \"Rotate the '[redacted]' key now")
    name = made.split(' for task "', 1)[1].rsplit('" (', 1)[0]
    assert made.endswith(f'…" {link}') and len(name) <= 250, "a name is cut as a title is"
    console[("task", "t-2")] = ""
    assert _prepare("Done.", provenance=task, **jira) == f"Done.\n\nPosted by Muxxy for task t-2 {link}"
    monkeypatch.delenv("MH_CONSOLE_ORIGIN", raising=False)
    assert _prepare("Done.", provenance=task, **jira) == "Done.\n\nPosted by Muxxy for task t-2"
    monkeypatch.setenv("MH_CONSOLE_ORIGIN", "muxxy.example.app")
    assert _prepare("Done.", provenance=task, **jira) == "Done.\n\nPosted by Muxxy for task t-2"
    assert fallback.DEFAULTED.pop("MH_CONSOLE_ORIGIN")["value"] == "muxxy.example.app"


def test_once_jiras_sign_in_is_an_account_made_for_muxxy_its_comments_carry_the_provenance_line(
    no_pass, console, monkeypatch
):
    """The posted line says Muxxy posted a comment only while Jira shows a person as its author. A service account's
    comments are Muxxy's own, in every service: from the sign-in's email where no check was made, and from what the
    planner's check found where one was (trackers/accounts.py)."""
    from meta_harness.trackers import accounts

    task = provenance.Provenance(provenance.COMMENT, task="t-2")
    line = provenance.line(task)
    monkeypatch.setenv("MH_JIRA_EMAIL", "muxxy-abc@serviceaccount.atlassian.com")
    assert _prepare("Done.", destination=outbound.JIRA, provenance=task) == f"Done.\n\n{line}"

    monkeypatch.setenv("MH_JIRA_EMAIL", "dave@example.com")
    assert provenance.POSTED_BY in _prepare("Done.", destination=outbound.JIRA, provenance=task)
    monkeypatch.setitem(accounts._found, "jira", {"account": {"id": "svc-1", "name": "Muxxy", "person": False}})
    assert _prepare("Done.", destination=outbound.JIRA, provenance=task) == f"Done.\n\n{line}"
    # GitHub and Muxxy's own tracker have no sign-in of Muxxy's own: their comments never say it.
    assert _prepare("Done.", destination=outbound.GITHUB, provenance=task) == f"Done.\n\n{line}"


def test_signing_keeps_a_posted_line_inside_code_and_leaves_no_blank_first_line():
    task = provenance.Provenance(provenance.COMMENT, task="t-2")
    code = "Before.\n\n```\nPosted by Muxxy\n```\n\nAfter."
    assert provenance.sign(code, task).startswith(code), "a posted line inside a code block is the block's text"
    assert provenance.sign("Posted by Muxxy\n\nHello.", task).startswith("Hello."), "no blank first line"


def test_a_name_cannot_make_a_link_code_or_an_early_end_in_jira(no_pass, console):
    """The name is read as written in Jira's wiki markup: a bracket, a backtick or a double quote in it starts no
    link, no code and no early end, and the line's own link is a wiki link."""
    task = provenance.Provenance(provenance.COMMENT, task="t-2")
    console[("task", "t-2")] = 'Fix [the](https://evil.example) `login` "page"'
    made = _prepare("Done.", destination=outbound.JIRA, provenance=task)
    url = "https://muxxy.example.app/tasks/t-2"
    assert made.endswith(
        f"Posted by Muxxy for task \"Fix (the)(https://evil.example) 'login' 'page'\" ([{url}]({url}))"
    )
    shown = wiki(str(made)).splitlines()[-1]
    assert shown.endswith(f"'login' 'page'\" ([{url}|{url}])"), shown
    assert "|https://evil.example]" not in shown and "{{" not in shown, "the name made no link and no code"


def test_a_task_or_goal_is_named_as_every_page_names_it(monkeypatch):
    rows = {"task": {"id": "t-2", "name": None, "title": "Fix the login page"}, "goal": None}

    class Cursor:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def execute(self, query, params):
            self.row = rows["task" if "tasks.task" in query else "goal"]

        def fetchone(self):
            return self.row

    class Conn(Cursor):
        def cursor(self, row_factory=None):
            return Cursor()

    monkeypatch.setattr(stages.names.db, "session", lambda *a, **k: Conn())
    assert asyncio.run(stages.names.of("task", "t-2")) == "Fix the login page"
    assert asyncio.run(stages.names.of("goal", "g-1")) == ""
    rows["goal"] = {"title": None, "statement": "Make sign-in work\n  for everyone on the team, " * 4}
    named = asyncio.run(stages.names.of("goal", "g-1"))
    assert named.startswith("Make sign-in work for everyone") and named.endswith("…") and len(named) == 80
    assert "\n" not in named and "  " not in named, "named as the console names it"
    rows["task"] = {"id": "t-2", "name": None, "title": None}
    assert asyncio.run(stages.names.of("task", "t-2")) == "", "a task with no name is named by its id in the line"
    monkeypatch.setattr(stages.names.db, "session", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no db")))
    assert asyncio.run(stages.names.of("task", "t-2")) == ""


def test_a_stage_that_fails_passes_the_text_on_and_a_blocker_stops_the_post(monkeypatch):
    class Broken(stages.Stage):
        name = "broken"

        async def run(self, text, context):
            raise RuntimeError("no disk")

    class Stops(stages.Stage):
        name = "review"
        blocks = True

        async def run(self, text, context):
            return outbound.Result(text, blocked="it names a production host. Take the host out, then post again")

    monkeypatch.setattr(stages, "STAGES", (Broken(), stages.Redact()))
    made = _prepare(f"keep going {GH_TOKEN}")
    assert made == "keep going [redacted]" and made.report[0].error == "no disk"

    monkeypatch.setattr(stages, "STAGES", (Stops(),))
    with pytest.raises(outbound.Blocked, match="the review stage stopped the text: it names a production host"):
        _prepare("see db-prod-7")
    monkeypatch.setattr(Stops, "run", Broken.run)
    with pytest.raises(outbound.Blocked, match="could not check the text, so it was not posted. Try again"):
        _prepare("anything")
    with pytest.raises(outbound.Blocked) as blocked:
        _prepare("anything")
    assert "RuntimeError" not in str(blocked.value) and "no disk" not in str(blocked.value)


def test_every_adapter_that_writes_to_the_outside_refuses_text_that_skipped_the_pipeline():
    said = "must come through the outbound pipeline"
    ok = outbound.trusted("fine")
    calls = [
        GitHubTracker().create_issue("o/r", "title", ok, []),
        GitHubTracker().create_issue("o/r", ok, "body", []),
        GitHubTracker().comment("github:o/r#1", "body"),
        JiraTracker().create_issue("o/r", ok, "body", []),
        JiraTracker().comment("jira:VL-1", "body"),
        OwnTracker().create_issue("o/r", ok, "body", []),
        OwnTracker().comment("mh:i-000000000000", "body"),
        code_hosts.of().comment("o/r", 1, "body"),
        code_hosts.of().comment_on_lines("o/r", 1, "sha", "a.py", 1, "body"),
        code_hosts.of().post_review("o/r", 1, "sha", "body", []),
        code_hosts.of().post_review("o/r", 1, "sha", ok, [{"path": "a.py", "line": 1, "body": "inline"}]),
        code_hosts.of().add_to_description("o/r", "https://github.com/o/r/pull/1", "Fix round 1", "text", Path("x")),
    ]
    for call in calls:
        with pytest.raises(TypeError, match=said):
            asyncio.run(call)


def test_nothing_under_src_marks_a_text_checked_except_the_pipeline_itself():
    """`Checked(...)` and `trusted(...)` are the only ways to make a text the adapters take: the first belongs
    to the pipeline, the second to tests. The check of a task's start has a type of the same name, which holds no text
    (stop_steps/checked.py)."""
    made = re.compile(r"\b(?:outbound\.)?(?:Checked|trusted)\(")
    found = [
        f"{path.relative_to(SRC)}:{n}"
        for path in SRC.rglob("*.py")
        if path.parent.name != "outbound" and path != SRC / "stop_steps" / "checked.py"
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if made.search(line)
    ]
    assert not found, f"{found}: send the text through outbound.prepare instead"


def test_a_context_names_a_known_destination_kind_and_source():
    with pytest.raises(ValueError, match="destination must be one of github, jira, own"):
        outbound.Context("slack")
    assert outbound.destination_of("jira:VL-1") == outbound.JIRA
    assert outbound.destination_of("mh:i-1") == outbound.OWN and outbound.destination_of("github") == outbound.GITHUB


def test_a_mention_and_an_issue_a_models_text_closes_go_in_code_spans_on_the_way_to_github(no_pass):
    text = (
        "Thanks @octocat and @acme/platform. This fixes #12 and closes acme/app#7.\n"
        "Resolves: https://github.com/acme/app/issues/9. Mail ada@example.com, run `@types/node`.\n\n"
        "```\n@pytest.fixture\nfixes #3\n```\n"
    )
    made = _prepare(text, source=outbound.GENERATED)
    assert _prepare(text, source=outbound.AS_WRITTEN) == made, "words shown as written may act on nothing either"
    assert "`@octocat`" in made and "`@acme/platform`" in made
    assert "fixes `#12`" in made and "closes `acme/app#7`" in made
    assert "Resolves: `https://github.com/acme/app/issues/9`" in made
    assert "ada@example.com" in made and "run `@types/node`." in made, "an address and code are left alone"
    assert "```\n@pytest.fixture\nfixes #3\n```" in made, "nothing in a code block notifies or closes"
    [did] = [o for o in made.report if o.stage == "inert"]
    assert did.note == "2 mentions and 3 closing references put in code spans"

    title = _prepare("Bump @types/node, fixes #4", kind=outbound.TITLE, source=outbound.GENERATED)
    assert title == "Bump `@types/node`, fixes `#4`"


def test_the_control_planes_own_closes_line_stays_and_a_persons_words_are_never_changed(no_pass):
    composed = "The run's summary.\n\nCloses acme/app#12\n\nThe log named @types/node."
    made = _prepare(composed, source=outbound.FIXED, kind=outbound.BODY)
    assert "Closes acme/app#12\n" in made, "the line this code adds is what closes the issue"
    assert "`@types/node`" in made, "a name from a log or an error notifies no one"

    said = "@octocat please look, this fixes #12"
    assert _prepare(said, source=outbound.PERSON) == said
    jira = _prepare(said, source=outbound.GENERATED, destination=outbound.JIRA)
    assert jira == f"{said}\n\n{provenance.POSTED_BY}", "Jira acts on neither"
    plain = "No one is named and nothing is closed."
    assert _prepare(plain, source=outbound.GENERATED) == plain


def test_a_checked_text_is_refused_where_it_was_not_prepared_for(no_pass):
    body = _prepare("A body.", destination=outbound.OWN, kind=outbound.BODY)
    outbound.require(body, "an issue's body", outbound.OWN)
    with pytest.raises(TypeError, match="was prepared for own and is being posted to github"):
        outbound.require(body, "a pull request's description", outbound.GITHUB)
    with pytest.raises(TypeError, match="was prepared as a body. Prepare it with the kind outbound.TITLE"):
        outbound.require(body, "an issue's title", outbound.OWN, title=True)
    title = _prepare("A title", kind=outbound.TITLE)
    outbound.require(title, "a pull request's title", outbound.GITHUB, title=True)
    with pytest.raises(TypeError, match="was prepared as a title"):
        outbound.require(title, "a comment on a pull request", outbound.GITHUB)
    outbound.require(outbound.trusted("a test's text"), "an issue's body", outbound.JIRA)


def test_a_text_for_a_tracker_always_names_its_kind_and_who_wrote_it():
    with pytest.raises(TypeError):
        asyncio.run(outbound.for_tracker("A comment.", "github:o/r#1"))


@pytest.mark.parametrize(
    "text",
    [
        # A backtick with no partner on its line: a code span added after it would pair with it.
        "see ` the tick @victim",
        # A span that runs over a line break, which the stage does not read as code.
        "run `multi\nline @victim span` now",
        # After a full stop, which GitHub reads as a mention all the same.
        "thanks.@victim",
    ],
)
def test_a_mention_beside_a_stray_backtick_is_still_made_inert(no_pass, text):
    """Wrapping the mention in backticks beside a stray one closed the stray one's span and left the name
    outside it, live: an outsider's issue could steer a model's text into notifying a stranger."""
    made = str(_prepare(text, source=outbound.GENERATED))

    # No "@victim" is left for GitHub to read, outside a code span or in one that a stray backtick could break.
    assert "@victim" not in made.replace("`@victim`", "") or "`" not in text
    if "`" in text:
        assert "@\u200bvictim" in made, "a zero-width space pairs with nothing"
        [did] = [o for o in made.__class__ and _prepare(text, source=outbound.GENERATED).report if o.stage == "inert"]
        assert did.note == "1 mention made inert"
    else:
        assert "`@victim`" in made


def test_the_gh_form_of_a_closing_reference_is_made_inert(no_pass):
    made = _prepare("This fixes GH-12 and resolves http://www.github.com/acme/app/issues/9.", source=outbound.GENERATED)
    assert "fixes `GH-12`" in made and "resolves `http://www.github.com/acme/app/issues/9`" in made

    stray = _prepare("A ` tick. This fixes #12.", source=outbound.GENERATED)
    assert "fixes #\u200b12" in stray, "GitHub reads no issue number after a zero-width space"


def test_an_operators_text_whose_every_sentence_breaks_the_rule_is_withheld_and_its_event_recorded(monkeypatch):
    """Only text for Muxxy's own pages loses a sentence: a tracker's or a code host's text is an engineer's, and
    is posted whole (tests/run_service/test_writing_keeps_meaning.py)."""
    sent: list[tuple] = []
    monkeypatch.setattr(stages.events, "emit", lambda kind, payload, **fields: sent.append((kind, payload, fields)))
    monkeypatch.setattr(writing, "enabled", lambda: True)
    monkeypatch.setattr(writing, "findings", lambda text, source=None: [])
    monkeypatch.setattr(writing, "scanned", lambda text, source=None: ([], []))
    text = "It will be fixed soon. The export lands shortly."

    assert _prepare(text, source=outbound.GENERATED) == text
    assert _prepare(text, source=outbound.GENERATED, destination=outbound.JIRA) == f"{text}\n\n{provenance.POSTED_BY}"
    with pytest.raises(outbound.Blocked, match="withheld"):
        _prepare(text, source=outbound.GENERATED, destination=outbound.OWN, reader=outbound.OPERATOR)

    [(kind, payload, _)] = sent
    assert kind == "post_withheld" and payload["text"] == text and payload["destination"] == outbound.OWN


def test_an_operators_text_with_a_sentence_left_is_shown_without_the_ones_that_break_the_rule(monkeypatch):
    sent: list = []
    monkeypatch.setattr(stages.events, "emit", lambda *args, **fields: sent.append(args))
    monkeypatch.setattr(writing, "enabled", lambda: True)

    made = _prepare(
        "It will be fixed soon. The export saves the file.",
        source=outbound.GENERATED,
        destination=outbound.OWN,
        reader=outbound.OPERATOR,
    )

    assert made == "The export saves the file." and sent == []


def _passed_as(monkeypatch, *outcomes: writing.Outcome) -> None:
    """The writing pass, faked to answer each text with the next outcome."""
    answers = iter(outcomes)

    async def check_all(texts, transport=None, **how):
        return [next(answers)]

    monkeypatch.setattr(writing, "check_all", check_all)


def _deslop_note(made: outbound.Checked) -> str:
    [note] = [o.note for o in made.report if o.stage == "deslop"]
    return note


def test_the_deslop_note_names_the_cut_beside_the_rewrite_or_why_it_failed(monkeypatch):
    failed = "the HTTP Gateway answered 503"
    _passed_as(
        monkeypatch,
        writing.Outcome(text="Kept.", before="x", rewritten=True, kept=True, left_out=1),
        writing.Outcome(text="Kept.", before="x", rewritten=True, reason=failed, left_out=2),
        writing.Outcome(text="Kept.", before="x", left_out=1),
        writing.Outcome(text="Kept.", before="x", rewritten=True, kept=True),
    )
    console = {"source": outbound.GENERATED, "destination": outbound.OWN, "reader": outbound.OPERATOR}

    notes = [_deslop_note(_prepare("x", **console)) for _ in range(4)]

    assert notes == [
        "rewritten by the writing pass; 1 sentence left out",
        f"{failed}; 2 sentences left out",
        "1 sentence left out",
        "rewritten by the writing pass",
    ]


def test_a_title_the_cut_shortens_is_shown_cut_and_one_it_empties_stays_as_the_model_wrote_it(monkeypatch):
    _passed_as(
        monkeypatch,
        writing.Outcome(text="Export the file.", before="x", left_out=1),
        writing.Outcome(text="", before="x", left_out=1, emptied=True),
    )
    title = {"source": outbound.GENERATED, "destination": outbound.OWN, "reader": outbound.OPERATOR}
    title["kind"] = outbound.TITLE

    shortened = _prepare("Export the file. It ships soon.", **title)
    assert shortened == "Export the file" and _deslop_note(shortened) == "1 sentence left out"

    emptied = _prepare("It ships soon.", **title)
    [outcome] = outbound.writing_outcomes([emptied])
    assert emptied == "It ships soon." and outcome.left_out == 0 and not outcome.kept
    assert outcome.reason == "the writing pass left nothing of the title, so the title is as the model wrote it"


def test_a_cut_text_keeps_each_line_muxxy_reads_back_from_the_part_cut(no_pass):
    lines = "Paths: src/meta_harness/planner/store.py\n\nDepends on: PROJ-12\n\nRepo: acme/exports"
    made = _prepare("word " * 7000 + "\n\n" + lines, destination=outbound.JIRA, kind=outbound.BODY)

    assert len(made) < 31200 and made.endswith("characters did not fit here.]\n\n" + lines.replace("\n\n", "\n"))
    assert _prepare("Short.\n\n" + lines, destination=outbound.JIRA, kind=outbound.BODY) == "Short.\n\n" + lines


def test_a_cut_inside_a_folded_section_or_a_code_block_closes_it_before_the_note(no_pass):
    folded = "The problem.\n\n<details><summary>More detail</summary>\n\n```python\n" + "x = 1\n" * 12000
    made = _prepare(f"{folded}```\n\n</details>")

    assert len(made) < 64200 and made.rpartition("[Cut: the last ")[0].endswith("x = 1\n```\n\n</details>\n\n")
    whole = "See:\n\n~~~\n<details>\n~~~\n\n<details><summary>More</summary>\n\n`<details>` opens one.\n\n</details>"
    assert writing.closed(whole) == whole, "a text that closes what it opens is left alone"
