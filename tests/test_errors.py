"""The one error family (meta_harness.errors): each kind's answer at the API edge, its failure at the activity
edge and its mark for Muxxy Health, and the ratchet that keeps every error class in the family."""

import ast
import logging
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from meta_harness import errors, problems, said
from meta_harness.run_service import errors_interceptor

SRC = Path(__file__).resolve().parents[1] / "src" / "meta_harness"
BUILTIN = {"Exception", "RuntimeError", "ValueError", "LookupError", "KeyError", "PermissionError", "OSError"}
# Error classes outside the family. The list only shrinks: a new error class derives from a kind.
NOT_MOVED: set[str] = set()


class Full(errors.NotNow):
    """A feature's own error, as a feature writes one."""


def _client() -> TestClient:
    app = FastAPI()
    said.install_scrubber(app)

    @app.get("/{which}")
    def raises(which: str) -> None:
        raise {
            "yours": errors.YoursToFix("The name is taken.", "Choose another name."),
            "gone": errors.NotThere("No goal has that id. Open Goals to find it."),
            "full": Full("The queue is full. Try again when a task ends."),
            "setting": errors.SettingError("No model key is saved.", "Add one in Settings, Model keys."),
            "outside": errors.OutsideError("GitHub did not answer. Try again in a minute."),
            "fault": errors.Fault("A task has two owners. Tell a sysadmin."),
        }[which]

    return TestClient(app, raise_server_exceptions=False)


@pytest.mark.parametrize(
    ("which", "status", "kind"),
    [
        ("yours", 422, "yours"),
        ("gone", 404, "yours"),
        ("full", 409, "yours"),
        ("setting", 409, "setting"),
        ("outside", 502, "outside"),
        ("fault", 500, "fault"),
    ],
)
def test_an_error_answers_with_its_kinds_status_and_keeps_detail(which, status, kind):
    answer = _client().get(f"/{which}")
    assert answer.status_code == status
    body = answer.json()
    assert body["kind"] == kind
    assert isinstance(body["detail"], str) and body["detail"]


def test_what_and_do_make_one_text_with_the_remedy_last():
    err = errors.SettingError("No model key is saved.", "Add one in Settings, Model keys.")
    assert str(err) == "No model key is saved. Add one in Settings, Model keys."
    assert _client().get("/setting").json()["detail"].endswith("Add one in Settings, Model keys.")
    assert _client().get("/full").json()["error"] == "Full"


def test_an_activity_fails_with_the_class_name_and_retries_only_what_a_retry_can_help():
    setting = errors_interceptor.as_activity(errors.SettingError("No key."))
    outside = errors_interceptor.as_activity(errors.OutsideError("No answer."))
    assert (setting.type, setting.non_retryable) == ("SettingError", True)
    assert (outside.type, outside.non_retryable) == ("OutsideError", False)

    class Known(errors.OutsideError):
        activity_type = "GatewayUnavailable"

    assert errors_interceptor.as_activity(Known("x")).type == "GatewayUnavailable"


def _record(*args: object, extra: dict | None = None) -> logging.LogRecord:
    record = logging.LogRecord("meta_harness.x", logging.ERROR, "x.py", 1, "failed: %s", args, None)
    for key, value in (extra or {}).items():
        setattr(record, key, value)
    return record


def test_a_log_line_takes_its_mark_from_the_error_it_carries():
    assert problems.mark(_record(errors.SettingError("No key."))) == "setup"
    assert problems.mark(_record(errors.Fault("Two owners."))) == "defect"
    assert problems.mark(_record(errors.OutsideError("No answer."))) == "outside"
    assert problems.mark(_record(errors.YoursToFix("No such goal."))) == "person"
    # A background pass that met a refusal asked no person: its call says what it means.
    assert problems.mark(_record(errors.NotNow("No reviewer."), extra={"problem": "setup"})) == "setup"
    # The error's class knows its cause better than a call that catches several kinds: its mark wins.
    assert problems.mark(_record(errors.SettingError("No key."), extra={"problem": "outside"})) == "setup"
    # The call's mark covers an error outside the family, and a line with neither says nothing.
    assert problems.mark(_record(TimeoutError("slow"), extra={"problem": "outside"})) == "outside"
    assert problems.mark(_record("plain text")) is None


def test_an_exception_no_code_caught_is_a_defect_and_a_refused_request_is_never_sent():
    import sys

    try:
        raise KeyError("owner")
    except KeyError:
        caught = logging.LogRecord(
            "uvicorn.error", logging.ERROR, "x.py", 1, "Exception in ASGI application", (), sys.exc_info()
        )
    assert problems.mark(caught) == "defect"
    assert not problems.reportable(_record(errors.NotThere("No such goal.")))
    assert problems.reportable(_record(errors.OutsideError("No answer.")))


def _outside_the_family() -> set[str]:
    found = set()
    for path in sorted(SRC.rglob("*.py")):
        if path.name == "errors.py" and path.parent == SRC:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            # A private class is a signal inside its module, never an error a person meets.
            if not isinstance(node, ast.ClassDef) or node.name.startswith("_"):
                continue
            names = {getattr(b, "id", getattr(b, "attr", "")) for b in node.bases}
            family = any(isinstance(b, ast.Attribute) and getattr(b.value, "id", "") == "errors" for b in node.bases)
            if names & BUILTIN and not family:
                found.add(f"{path.relative_to(SRC)}: {node.name}")
    return found


def test_every_error_class_derives_from_a_kind():
    found = _outside_the_family()
    added = sorted(found - NOT_MOVED)
    assert not added, (
        f"derive each from a kind in meta_harness.errors (YoursToFix, SettingError, OutsideError, Fault): {added}"
    )
    assert not sorted(NOT_MOVED - found), "take what has moved out of NOT_MOVED"


def test_every_service_installs_both_translators():
    assert errors.MuxxyError in _client().app.exception_handlers
    worker = (SRC / "run_service" / "worker.py").read_text(encoding="utf-8")
    assert "ErrorsInterceptor()" in worker


def test_a_missing_setting_is_setup_with_its_place_and_still_caught_where_its_system_is():
    """A missing GitHub App grant or Jira project is a setting (docs/technical-design.md, "Creating a goal"): System health
    shows it as setup with where it is fixed, and every caller of the code host or the tracker still goes on past
    it, since it is a CodeHostError or a TrackerError too."""
    from meta_harness.code_hosts import CodeHostError, GrantMissing
    from meta_harness.trackers import TrackerError, TrackerSettingError

    grant = GrantMissing("GitHub answered 422", {"security_events": "read"})
    assert isinstance(grant, CodeHostError) and grant.retryable is False
    # The place names the permission, so every line that met it shares one System health card.
    assert (problems.mark(_record(grant)), problems.fix_at(_record(grant))) == (
        "setup",
        "github_app:security_events=read",
    )
    project = TrackerSettingError("no Jira project is named", fix_at="config:trackers")
    assert isinstance(project, TrackerError) and grant.kind == project.kind == errors.SETTING
    assert problems.fix_at(_record(project)) == "config:trackers"
    from meta_harness.costs.cloud_source import CloudCostError, NoExportTable

    export = NoExportTable("no billing export table yet")
    assert isinstance(export, CloudCostError) and problems.mark(_record(export)) == "setup"
    # The error decides, so a catch-all that names setup still shows an outage and a code mistake as they are.
    assert problems.mark(_record(errors.OutsideError("No answer."), extra={"problem": "setup"})) == "outside"
    assert problems.mark(_record(KeyError("plan"), extra={"problem": "setup"})) == "defect"
    assert problems.fix_at(_record(KeyError("plan"), extra={"problem": "setup", "fix_at": "github_app"})) is None


@pytest.mark.parametrize(
    "status, said, missing",
    [
        (
            422,
            'GitHub POST /app/installations/9/access_tokens answered 422: {"message":"The permissions requested '
            'are not granted to this installation."}',
            True,
        ),
        (403, 'GitHub GET answered 403: {"message":"Resource not accessible by integration"}', True),
        (403, 'GitHub GET answered 403: {"message":"API rate limit exceeded; not accessible by integration"}', False),
        (502, "GitHub GET answered 502", False),
    ],
)
def test_the_app_lacking_a_permission_is_a_missing_grant_and_anything_else_a_code_host_failure(status, said, missing):
    from meta_harness.code_hosts import GrantMissing
    from meta_harness.code_hosts.github import app_failed
    from meta_harness.github_app import GitHubAppError

    found = app_failed(GitHubAppError(said, retryable=status == 502, status=status), {"security_events": "read"})
    assert isinstance(found, GrantMissing) is missing
    if missing:
        assert "security_events: read" in str(found) and found.fix_at == "github_app:security_events=read"


@pytest.mark.parametrize(
    "said, kind",
    [
        ('{"message":"The permissions requested are not granted to this installation."}', "GrantMissing"),
        (
            '{"message":"There is at least one repository that does not exist or is not accessible to the parent '
            'installation."}',
            "RepoNotInstalled",
        ),
        ('{"message":"API rate limit exceeded"}', "CodeHostError"),
    ],
)
async def test_the_code_hosts_app_call_raises_the_setting_it_lacks(monkeypatch, said, kind):
    """The real call path (GitHub._github), with GitHub's status kept: the App lacking a permission and its
    installation lacking the repo are settings; a rate limit is an outage."""
    from meta_harness import code_hosts
    from meta_harness.code_hosts import github as adapter
    from meta_harness.github_app import GitHubAppError

    class Apps:
        async def call(self, repo, permissions, method, path, **kwargs):
            raise GitHubAppError(f"GitHub POST /app/installations/9/access_tokens answered 422: {said}", False, 422)

    monkeypatch.setattr(adapter, "apps", lambda: Apps())
    with pytest.raises(code_hosts.CodeHostError) as raised:
        await code_hosts.of()._github("o/r", {"contents": "read"}, "GET", "/repos/o/r")
    assert type(raised.value).__name__ == kind and raised.value.status == 422
    assert problems.mark(_record(raised.value)) == ("outside" if kind == "CodeHostError" else "setup")


def test_a_setting_error_a_handler_wrapped_still_says_setup_and_answers_as_a_setting():
    """Approving a plan for a Jira goal with no project wraps the tracker's error as a refused plan, an outage.
    The setting under it still decides: System health shows setup, and the API answers with its remedy, never as
    an outage to try again."""
    from meta_harness.planner.planning import PlanError
    from meta_harness.trackers import TrackerSettingError

    try:
        try:
            raise TrackerSettingError("no Jira project is named: choose it when creating the goal")
        except TrackerSettingError as err:
            raise PlanError(f"the plan was refused: {err}. Approve again to carry on") from err
    except PlanError as wrapped:
        assert problems.mark(_record(wrapped)) == "setup"
        under = errors.deciding(wrapped)
        assert under.answers() < 500 and under.kind == errors.SETTING and "Approve again" not in str(under)
    # An outage wrapped stays an outage.
    outage = errors.OutsideError("Jira did not answer")
    assert errors.deciding(outage) is outage


def test_a_fault_a_handler_wrapped_as_an_outage_is_still_muxxys_and_answers_in_the_handlers_words(caplog):
    """A feature wraps whatever its model call failed with. A request no answer satisfied (ai.UnusableAnswer) read as
    an outage of another system, while the fault was in Muxxy's own request."""
    app = FastAPI()
    said.install_scrubber(app)

    @app.post("/draft")
    def draft():
        try:
            raise errors.Fault("No answer could be used.", "Try again.")
        except errors.Fault as err:
            raise errors.OutsideError("The goal could not be drafted. Write it yourself.") from err

    with caplog.at_level(logging.WARNING):
        answered = TestClient(app, raise_server_exceptions=False).post("/draft")

    assert (answered.status_code, answered.json()["kind"]) == (500, errors.FAULT)
    assert answered.json()["detail"] == "The goal could not be drafted. Write it yourself."
    [line] = [r for r in caplog.records if r.name == "meta_harness.errors"]
    assert (line.levelno, problems.mark(line)) == (logging.ERROR, "defect")
    wrapped = line.exc_info[1]
    assert errors.deciding(wrapped) is wrapped, "its words, and the type an activity's history knows, stay its own"
    # A setting under the fault still decides, and a person's own request is theirs whatever is under it.
    wrapped.__cause__.__cause__ = errors.SettingError("No key.", "Add one.")
    assert errors.meaning(wrapped).kind == errors.SETTING
    refused = errors.NotNow("This goal has no plan.")
    refused.__cause__ = errors.Fault("No answer could be used.")
    assert errors.meaning(refused) is refused


def test_a_person_the_tracker_cannot_assign_is_a_setting():
    from meta_harness.trackers.base import unknown_person

    assert isinstance(unknown_person("jira:VL-1", "ana", "the project's people"), errors.SettingError)
