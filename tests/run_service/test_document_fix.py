"""The fix of a goal's document as the run service meets it (run_service/document_fix.py): the control plane's first
commit of a document Muxxy read elsewhere, and the merge Muxxy holds for a fix that changes another file. The task is
a fix by its kind, with its one path on the request; a request from a run workflow that started before every task
stored its kind names none, and is known by its fix's row (`fix`). No test
reaches GitHub: the clone's origin is a local bare repo, and the code host's calls are methods replaced on
code_hosts.GitHub."""

import dataclasses
import subprocess
import uuid
from pathlib import Path

import pytest
from temporalio.exceptions import ApplicationError
from temporalio.testing import ActivityEnvironment

from meta_harness import code_hosts, db
from meta_harness.code_hosts import CodeHostError
from meta_harness.run_service import activities, document_fix, security_review
from meta_harness.run_service.shared import Candidate, HarnessRequest, MergeRequest, RunTaskInput
from meta_harness.supervisor import failures
from meta_harness.tasks import kinds
from meta_harness.tasks.client import TaskApiError

import goal_rows

DOC = "docs/exports.md"
SEED = "# Exports\n\nUsers export their data as CSV.\n"


def _git(*args: str, cwd: Path) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def origin(tmp_path: Path) -> Path:
    """A bare repo with one commit on main, standing in for the code host."""
    seed = tmp_path / "seed"
    seed.mkdir()
    _git("init", "--quiet", "--initial-branch=main", cwd=seed)
    (seed / "hello.txt").write_text("hello\n")
    _git("add", "hello.txt", cwd=seed)
    _git("-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "--quiet", "-m", "seed", cwd=seed)
    bare = tmp_path / "origin.git"
    _git("clone", "--quiet", "--bare", str(seed), str(bare), cwd=tmp_path)
    _git("symbolic-ref", "HEAD", "refs/heads/main", cwd=bare)
    return bare


@pytest.fixture
def fix(conn):
    """A goal's fix row whose task adds the document as a new file: its id, and the task's."""
    from meta_harness import migrations

    migrations.apply(conn)
    task_id = f"t-{uuid.uuid4().hex[:8]}"
    goal = goal_rows.insert(conn, "operator@example.com", status="reviewing", repos=["o/r"])
    conn.execute(
        "INSERT INTO planner.document_fix (goal_id, round, version, ref, task_id, repo, path, seed, state) "
        "VALUES (%s, 1, 'v1', 'github:o/r#1', %s, 'o/r', %s, %s, 'running')",
        (goal, task_id, DOC, SEED.rstrip("\n")),
    )
    yield task_id
    with db.connect(autocommit=True) as clean:
        clean.execute("DELETE FROM planner.document_fix WHERE goal_id = %s", (goal,))
        clean.execute("DELETE FROM planner.goal WHERE id = %s", (goal,))


@pytest.fixture
def seeded(monkeypatch) -> str:
    """A fix task by its kind that adds the document as a new file, its seed kept by the Task API: its id."""
    task_id = f"t-{uuid.uuid4().hex[:8]}"

    class Tasks:
        def seed(self, asked: str) -> str:
            return SEED.rstrip("\n")

    monkeypatch.setattr(document_fix, "_tasks", lambda: Tasks())
    return task_id


async def _clone(origin: Path, tmp_path: Path) -> tuple[Path, Path]:
    workspace, git_dir = tmp_path / "run" / "workspace", tmp_path / "run" / "git"
    await code_hosts.of().clone(str(origin), workspace, git_dir)
    return workspace, git_dir


async def test_the_pull_request_holds_the_document_as_read_then_the_fixes(origin: Path, tmp_path: Path):
    workspace, git_dir = await _clone(origin, tmp_path)

    await code_hosts.of().add_first(workspace, git_dir, DOC, SEED, "Add docs/exports.md as Muxxy read it")
    # The run edits only its workspace; the control plane commits and pushes.
    (workspace / DOC).write_text(SEED + "\nOnly the data's owner may export it.\n")
    published = await code_hosts.of().publish(
        repo=str(origin),
        workspace=workspace,
        git_dir=git_dir,
        branch="mh/fix",
        title="Improve docs/exports.md",
        body="b",
        commit_message="Fix the document as its review asks",
        pr_record=tmp_path / "run" / "pull-request.md",
    )

    assert published is not None and published.files == [DOC]
    subjects = _git("log", "--format=%s", "main..mh/fix", cwd=origin).splitlines()
    assert subjects == ["Fix the document as its review asks", "Add docs/exports.md as Muxxy read it"]
    assert _git("show", f"mh/fix~1:{DOC}", cwd=origin) == SEED.rstrip("\n"), "the first commit: as Muxxy read it"
    assert _git("show", f"mh/fix:{DOC}", cwd=origin).endswith("Only the data's owner may export it.")


async def test_a_retried_first_commit_is_made_once_and_never_rewrites_a_file(origin: Path, tmp_path: Path):
    workspace, git_dir = await _clone(origin, tmp_path)
    host = code_hosts.of()
    await host.add_first(workspace, git_dir, DOC, SEED, "Add it")

    await host.add_first(workspace, git_dir, DOC, SEED, "Add it")

    assert _git("--git-dir", str(git_dir), "rev-list", "--count", "HEAD", cwd=workspace) == "2", "made once"
    with pytest.raises(CodeHostError, match="hello.txt is in the repo already") as refused:
        await host.add_first(workspace, git_dir, "hello.txt", SEED, "Add it")
    assert not refused.value.retryable and (workspace / "hello.txt").read_text() == "hello\n"
    with pytest.raises(CodeHostError, match="is not a file in the repo"):
        await host.add_first(workspace, git_dir, "../outside.md", SEED, "Add it")
    assert not (workspace.parent / "outside.md").exists()


async def test_an_attempt_after_the_run_edited_the_document_keeps_its_edits(origin: Path, tmp_path: Path):
    # The harness activity is retried, and a deploy restarts it, on the clone an earlier attempt made: the agent's
    # edits are in its work tree, and the first commit is in its history.
    workspace, git_dir = await _clone(origin, tmp_path)
    host = code_hosts.of()
    await host.add_first(workspace, git_dir, DOC, SEED, "Add it")
    edited = SEED + "\nOnly the data's owner may export it.\n"
    (workspace / DOC).write_text(edited)

    await code_hosts.of().clone(str(origin), workspace, git_dir)
    await host.add_first(workspace, git_dir, DOC, SEED, "Add it")

    assert _git("--git-dir", str(git_dir), "rev-list", "--count", "HEAD", cwd=workspace) == "2", "made once"
    assert (workspace / DOC).read_text() == edited, "the run's edits stay"


async def test_only_a_fix_tasks_first_run_gets_the_first_commit_with_its_seed(
    seeded: str, origin: Path, tmp_path: Path
):
    workspace, git_dir = await _clone(origin, tmp_path)

    assert not await document_fix.add_first(seeded, "run-1", workspace, git_dir, "", "", "docs")
    assert not await document_fix.add_first(seeded, "run-1", workspace, git_dir, kinds.DOCUMENT_REVIEW, "", "plan")
    assert not (workspace / DOC).exists()
    assert await document_fix.add_first(seeded, "run-1", workspace, git_dir, kinds.DOCUMENT_FIX, DOC, "docs")

    assert (workspace / DOC).read_text() == SEED, "kept as read, with the line end a file has"
    message = _git("--git-dir", str(git_dir), "log", "-1", "--format=%B", cwd=workspace)
    assert message.startswith(f"Add {DOC} as Muxxy read it") and seeded in message, "signed with its task"


@pytest.mark.db
async def test_only_a_fix_task_made_before_kinds_gets_the_first_commit_from_its_row(
    fix: str, origin: Path, tmp_path: Path
):
    workspace, git_dir = await _clone(origin, tmp_path)

    assert not await document_fix.add_first("t-other", "run-1", workspace, git_dir, None, "", "docs")
    assert not await document_fix.add_first(fix, "run-1", workspace, git_dir, None, "", "code")
    assert not (workspace / DOC).exists()
    assert await document_fix.add_first(fix, "run-1", workspace, git_dir, None, "", "docs")

    assert (workspace / DOC).read_text() == SEED, "kept as read, with the line end a file has"
    message = _git("--git-dir", str(git_dir), "log", "-1", "--format=%B", cwd=workspace)
    assert message.startswith(f"Add {DOC} as Muxxy read it") and fix in message, "signed with its task"


@pytest.mark.db
@pytest.mark.parametrize(
    ("task_type", "kind", "made"),
    [
        # A request with no kind comes from a workflow from before kinds, and with no type from one from before the
        # type was passed: the fix's row says.
        ("", None, True),
        ("docs", None, True),
        ("code", None, False),
        # A request with a kind is a fix by its kind alone.
        ("docs", kinds.DOCUMENT_FIX, True),
        ("docs", "", False),
    ],
)
async def test_the_harness_activity_makes_the_first_commit_only_for_a_fix(
    fix: str, origin: Path, tmp_path: Path, monkeypatch, task_type: str, kind: str | None, made: bool
):
    class Tasks:
        def seed(self, asked: str) -> str:
            return SEED.rstrip("\n")

    monkeypatch.setattr(document_fix, "_tasks", lambda: Tasks())

    async def stop(*args, **kwargs):
        raise ApplicationError("cloned", non_retryable=True)

    monkeypatch.setattr(activities.run_grants, "gateway_key", lambda: "k")
    monkeypatch.setattr(activities.sandbox, "RUNS_DIR", tmp_path / "runs")
    monkeypatch.setattr(activities, "_lease", stop)
    candidate = Candidate(label="x", profile_name="pi-lean", engine="claude", model="m", profile={"image": "img"})
    request = HarnessRequest(
        run_id=f"{fix}:run-1",
        prompt="p",
        candidate=candidate,
        repo=str(origin),
        task_id=fix,
        task_type=task_type,
        task_kind=kind,
        only_path=DOC if kind == kinds.DOCUMENT_FIX else "",
    )

    env = ActivityEnvironment()
    with pytest.raises(ApplicationError, match="cloned"):
        await env.run(activities.run_harness, request)

    ref = activities.ref_for(env.info.workflow_id)
    workspace, git_dir = (
        activities.sandbox.workspace_for(ref, request.run_id),
        activities.sandbox.git_dir_for(ref, request.run_id),
    )
    subjects = _git("--git-dir", str(git_dir), "log", "--format=%s", cwd=workspace).splitlines()
    assert (subjects[0] == f"Add {DOC} as Muxxy read it") is made and (workspace / DOC).exists() is made
    assert subjects[-1] == "seed"


@pytest.mark.parametrize("status", [404, 502])
async def test_a_seed_the_task_api_would_not_give_is_read_again_at_the_next_try(
    origin: Path, tmp_path: Path, monkeypatch, status: int
):
    """A 404 too: a tasks service from before the seed's own read answers one while a rollback runs it beside this
    worker, and a later try reaches the one the rollback puts back."""

    class Tasks:
        def seed(self, asked: str) -> str:
            raise TaskApiError(status, "no such route")

    monkeypatch.setattr(document_fix, "_tasks", lambda: Tasks())
    monkeypatch.setattr(activities.run_grants, "gateway_key", lambda: "k")
    monkeypatch.setattr(activities.sandbox, "RUNS_DIR", tmp_path / "runs")
    candidate = Candidate(label="x", profile_name="pi-lean", engine="claude", model="m", profile={"image": "img"})
    request = HarnessRequest(
        run_id="t-seed:run-1",
        prompt="p",
        candidate=candidate,
        repo=str(origin),
        task_id="t-seed",
        task_type="docs",
        task_kind=kinds.DOCUMENT_FIX,
        only_path=DOC,
    )

    with pytest.raises(ApplicationError, match="could not read task t-seed") as raised:
        await ActivityEnvironment().run(activities.run_harness, request)

    assert raised.value.type == "TaskApiError" and not raised.value.non_retryable


def _merging(monkeypatch, files: list[dict]) -> list[int]:
    merges: list[int] = []

    async def merge_pull_request(repo, number, head_sha, base, kind="", provenance=None):
        merges.append(number)
        return "merged", "m1", head_sha, ""

    async def pull_request_files(repo, number):
        return files

    monkeypatch.setattr(code_hosts.GitHub, "merge_pull_request", staticmethod(merge_pull_request))
    monkeypatch.setattr(code_hosts.GitHub, "pull_request_files", staticmethod(pull_request_files))
    monkeypatch.setattr(activities.events, "emit", lambda *a, **k: None)
    return merges


def _merge(task_id: str, **fields) -> MergeRequest:
    return MergeRequest(
        task_id=task_id,
        repo="o/r",
        pr_url="https://github.com/o/r/pull/7",
        branch="mh/t",
        base="main",
        head_sha="abc",
        kind="none",
        task_type="docs",
        **fields,
    )


# A fix by its kind, with the one file it edits on the request.
FIXES = {"task_kind": kinds.DOCUMENT_FIX, "only_path": DOC}


async def test_muxxy_merges_a_fix_that_changes_the_document_alone(monkeypatch):
    merges = _merging(monkeypatch, [{"path": DOC, "previous_path": None}])

    merged = await ActivityEnvironment().run(activities.merge_pr, _merge("t-fix", **FIXES))

    assert merged.state == "merged" and merges == [7]


async def test_a_fix_that_changes_another_file_waits_on_its_owner_at_every_level(monkeypatch):
    merges = _merging(
        monkeypatch, [{"path": DOC, "previous_path": None}, {"path": "src/app.py", "previous_path": None}]
    )

    held = await ActivityEnvironment().run(activities.merge_pr, _merge("t-fix", asked_for=True, **FIXES))

    assert held.state == "blocked" and merges == [] and held.held == failures.HELD_IMPROVE
    assert held.detail.startswith(f"{document_fix.HELD_WORDS}: it fixes the document {DOC} and changes src/app.py")
    assert "use Merge on the task's page" in held.detail
    # The owner's own Merge goes through.
    by_owner = _merge("t-fix", by_operator=True, **FIXES)
    assert (await ActivityEnvironment().run(activities.merge_pr, by_owner)).state == "merged"


async def test_a_fix_that_names_no_one_file_is_held_for_its_owner_whatever_it_changes(monkeypatch):
    merges = _merging(monkeypatch, [{"path": DOC, "previous_path": None}])

    held = await ActivityEnvironment().run(
        activities.merge_pr, _merge("t-fix", task_kind=kinds.DOCUMENT_FIX, only_path="")
    )

    assert held.state == "blocked" and merges == [] and held.held == failures.HELD_IMPROVE
    assert held.detail.startswith(f"{document_fix.HELD_WORDS}: it fixes the goal's document but does not name")
    assert document_fix.path_of("t-fix", kinds.DOCUMENT_FIX, "", "docs") == ""
    assert document_fix.path_of("t-fix", "", "", "docs") is None, "any other task is no fix"
    by_owner = _merge("t-fix", by_operator=True, task_kind=kinds.DOCUMENT_FIX, only_path="")
    assert (await ActivityEnvironment().run(activities.merge_pr, by_owner)).state == "merged"


@pytest.mark.db
async def test_a_fix_made_before_kinds_is_read_by_its_fix_row_and_a_kind_says_without_it(fix: str, monkeypatch):
    # During a deploy the run workflow of a worker from before kinds sends none, and one from before the type was
    # passed sends no type either.
    merges = _merging(
        monkeypatch, [{"path": DOC, "previous_path": None}, {"path": "src/app.py", "previous_path": None}]
    )

    for task_type in ("docs", ""):
        held = await ActivityEnvironment().run(
            activities.merge_pr, dataclasses.replace(_merge(fix), task_type=task_type)
        )
        assert held.state == "blocked" and held.held == failures.HELD_IMPROVE and merges == [], "its row says"
    other = await ActivityEnvironment().run(activities.merge_pr, dataclasses.replace(_merge(fix), task_type="code"))
    assert other.state == "merged", "a type that is no fix's spares the read"
    ordinary = await ActivityEnvironment().run(activities.merge_pr, _merge(fix, task_kind=""))
    assert ordinary.state == "merged", "a task's kind says what it is, whatever a row says"


async def test_a_fix_with_more_files_than_github_lists_is_held():
    many = [{"path": DOC}] + [{"path": f"f{i}.md"} for i in range(security_review.MAX_FILES)]

    async def pull_request_files(repo, number):
        return many

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(code_hosts.GitHub, "pull_request_files", staticmethod(pull_request_files))
        assert "changes more files than GitHub lists" in await document_fix.held(DOC, "o/r", 7)


@pytest.mark.db
async def test_another_docs_task_merges_as_any_task_does(fix: str, monkeypatch):
    merges = _merging(monkeypatch, [{"path": "README.md", "previous_path": None}])

    merged = await ActivityEnvironment().run(activities.merge_pr, _merge("t-not-a-fix"))

    assert merged.state == "merged" and merges == [7]
    assert document_fix.path_of("t-not-a-fix", None, "", "docs") is None, "no fix's row names it"


def _branch(origin: Path, tmp_path: Path, files: dict[str, str], name: str = "mh/fix") -> str:
    """A branch of the local origin with one commit on main that writes these files. Returns its commit."""
    work = tmp_path / name.replace("/", "-")
    _git("clone", "--quiet", str(origin), str(work), cwd=tmp_path)
    for path, text in files.items():
        (work / path).parent.mkdir(parents=True, exist_ok=True)
        (work / path).write_text(text)
    _git("add", "-A", cwd=work)
    _git("-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "--quiet", "-m", "fix", cwd=work)
    _git("push", "--quiet", "origin", f"HEAD:refs/heads/{name}", cwd=work)
    return _git("rev-parse", "HEAD", cwd=work)


@pytest.mark.db
async def test_a_local_repos_fix_that_changes_another_file_waits_on_its_owner_too(
    fix: str, origin: Path, tmp_path: Path, monkeypatch
):
    monkeypatch.setattr(activities.events, "emit", lambda *a, **k: None)
    head = _branch(origin, tmp_path, {DOC: SEED, "src/app.py": "print()\n"})
    request = MergeRequest(
        task_id=fix, repo=str(origin), pr_url="", branch="mh/fix", base="main", head_sha=head, task_type="docs"
    )

    held = await ActivityEnvironment().run(activities.merge_pr, request)

    assert held.state == "blocked" and held.detail.startswith(f"{document_fix.HELD_WORDS}: it fixes the document")
    assert "changes src/app.py too" in held.detail
    assert _git("rev-parse", "main", cwd=origin) != head, "main did not move"
    alone = _branch(origin, tmp_path, {DOC: SEED}, "mh/alone")
    request = MergeRequest(
        task_id=fix, repo=str(origin), pr_url="", branch="mh/alone", base="main", head_sha=alone, task_type="docs"
    )
    assert (await ActivityEnvironment().run(activities.merge_pr, request)).state == "merged"


@pytest.mark.db
@pytest.mark.parametrize(
    ("kind", "task_type", "row", "template"),
    [
        # By its kind: a fix, whatever its type, and a task of another kind is none, whatever a row says.
        (kinds.DOCUMENT_FIX, "docs", False, activities.DOCUMENT_IMPROVE_TEMPLATE),
        ("", "docs", True, activities.REPO_TEMPLATE),
        # From a run workflow that started before every task stored its kind: a docs task whose fix's row names it,
        # and no task of another type.
        (None, "docs", True, activities.DOCUMENT_IMPROVE_TEMPLATE),
        (None, "docs", False, activities.REPO_TEMPLATE),
        (None, "code", True, activities.REPO_TEMPLATE),
    ],
)
async def test_a_fix_runs_with_the_document_fix_prompt_by_its_kind_or_before_kinds_by_its_row(
    fix: str, monkeypatch, kind: str | None, task_type: str, row: bool, template: str
):
    monkeypatch.setattr(code_hosts.GitHub, "check_repo", staticmethod(lambda repo: None))
    monkeypatch.setattr(activities.earlier_rounds, "read_last_try", lambda *args: "")
    monkeypatch.setattr(activities.own_checks, "names", _no_checks)
    request = RunTaskInput(
        task="Fix the document as its review asks.",
        title="Improve docs/exports.md",
        repo="o/r",
        task_id=fix if row else "t-not-a-fix",
        task_type=task_type,
        task_kind=kind,
        only_path=DOC if kind == kinds.DOCUMENT_FIX else "",
        checks=["make test"],
    )

    prepared = await ActivityEnvironment().run(activities.prepare, request)

    assert prepared.template == template


async def _no_checks(repo: str) -> list[str]:
    return []
