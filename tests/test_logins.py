"""Everything Muxxy writes to its own repo names a person by their GitHub login, never their email
(meta_harness/logins.py): each issue, comment, review, pull request and commit message. No test calls GitHub."""

import json
import subprocess
from pathlib import Path

import pytest

from meta_harness import code_hosts, db, logins, migrations, outbound
from meta_harness.planner import copies, filings, issue_builder, muxxy_devs
from meta_harness.run_service import provenance
from meta_harness.trackers import github as github_tracker

pytestmark = pytest.mark.db

OWN, OTHER = "acme/muxxy", "acme/api"
PAT, SAM, STRANGER = "pat.lee@example.com", "sam@example.com", "someone@elsewhere.org"
SAID = f"{PAT} asked for it, {SAM.upper()} did not, and {STRANGER} wrote the report. See /users/pat.lee%40example.com."
NAMED = "pat-gh asked for it, a Muxxy user did not, and someone@elsewhere.org wrote the report. See /users/pat-gh."


@pytest.fixture
def people(monkeypatch):
    """A person who has connected GitHub, one who has not, and a stranger, on a deployment whose repo is acme/muxxy."""
    monkeypatch.setattr(muxxy_devs, "own_repo", lambda: OWN)
    with db.connect(autocommit=True) as conn:
        migrations.apply(conn)
        for email in (PAT, SAM):
            conn.execute("DELETE FROM planner.github_connection WHERE identity = %s", (email,))
            conn.execute("DELETE FROM planner.console_user WHERE email = %s", (email,))
            conn.execute(
                "INSERT INTO planner.console_user (email, role, status, invited_by) VALUES (%s, 'user', 'active', 'x')",
                (email,),
            )
        conn.execute(
            "INSERT INTO planner.github_connection (identity, login, state) VALUES (%s, 'pat-gh', 'connected')", (PAT,)
        )


@pytest.fixture
def sent(people, monkeypatch):
    """What reaches GitHub, from the code host's adapter and from the tracker alike."""
    made: list[tuple[str, str, str]] = []

    class Apps:
        async def call(self, repo, permissions, method, path, **kwargs):  # noqa: ANN001, ANN202
            made.append((method, path, json.dumps(kwargs.get("json") or {})))
            return {
                "number": 7, "html_url": f"https://github.com/{repo}/pull/7", "sha": "m1", "id": 1, "state": "open",
                "title": "Fix it", "body": "", "labels": [],
            }  # fmt: skip

        async def token(self, repo: str, permissions: dict) -> str:
            return "t"

    apps = Apps()
    monkeypatch.setattr(code_hosts.github, "apps", lambda: apps)
    return made, github_tracker.GitHubTracker(apps)


async def test_each_console_users_email_becomes_their_login_on_muxxys_own_repo_alone(people):
    assert await logins.on_repo("Acme/Muxxy", SAID) == NAMED
    assert await logins.on_repo(OTHER, SAID) == SAID
    body = {"title": SAID, "labels": [PAT], "draft": True, "parts": [{"body": SAID}], "at": 3}
    assert await logins.on_repo(OWN, body) == {
        "title": NAMED, "labels": ["pat-gh"], "draft": True, "parts": [{"body": NAMED}], "at": 3,
    }  # fmt: skip
    assert await logins.on_repo(OWN, STRANGER) == STRANGER and await logins.on_repo(OWN, None) is None


async def test_a_text_whose_people_cannot_be_looked_up_is_not_written(sent, monkeypatch):
    made, tracker = sent

    def down(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        raise ConnectionError("the database did not answer")

    monkeypatch.setattr(logins.db, "session", down)
    with pytest.raises(ConnectionError):
        await tracker._call(
            OWN, github_tracker.WRITE_ISSUES, "POST", f"/repos/{OWN}/issues/7/comments", json={"body": PAT}
        )
    assert made == []


def _said(kind: str = outbound.COMMENT) -> outbound.Context:
    signed = provenance.Provenance(provenance.COMMENT, goal="g-1", by=PAT)
    return outbound.Context(outbound.GITHUB, kind, outbound.FIXED, signed)


async def test_every_write_to_muxxys_own_repo_names_people_by_login(sent):
    """Through each adapter's own calls: an issue, its comment, a section added to it and its new text, a pull
    request's comment and review, and the merge."""
    made, tracker = sent
    text = await outbound.prepare(SAID, _said())
    body = await outbound.prepare(SAID, _said(outbound.BODY))
    title = await outbound.prepare(
        f"Fix what {PAT} saw", outbound.Context(outbound.GITHUB, outbound.TITLE, outbound.FIXED)
    )
    ref = f"github:{OWN}#7"
    await tracker.create_issue(OWN, title, body, ["x"])
    await tracker.comment(ref, text)
    await tracker.add_section(
        ref, await outbound.prepare("Steps", outbound.Context(outbound.GITHUB, outbound.TITLE, outbound.FIXED)), text
    )
    await tracker.rewrite(ref, title, body)
    host = code_hosts.of()
    by = provenance.Provenance(provenance.COMMENT, by=PAT)
    await host.comment(OWN, 7, text, provenance=by)
    await host.post_review(OWN, 7, "h1", text, [{"path": "a.py", "line": 1, "body": text}], provenance=by)
    await host.merge_pull_request(OWN, 7, "h1", kind="fix", provenance=provenance.Provenance(provenance.COMMIT, by=PAT))

    wrote = [body for method, _, body in made if method != "GET" and body != "{}"]
    assert sum("pat-gh" in one for one in wrote) == 7, "each of the seven writes names the person"
    held = [one for one in wrote if "example.com" in one.lower()]
    assert held == [], "no text holds a console email"


async def test_a_pull_request_and_its_commit_name_people_by_login(sent, tmp_path: Path, monkeypatch):
    made, _ = sent

    def git(*args: str, cwd: Path = tmp_path) -> str:
        return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()

    origin, seed, work, git_dir = (tmp_path / name for name in ("origin.git", "seed", "work", "git"))
    git("init", "--quiet", "--bare", "--initial-branch=main", str(origin))
    git("init", "--quiet", "--initial-branch=main", str(seed))
    (seed / "a.md").write_text("one\n")
    git("add", "--all", cwd=seed)
    git("-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "--quiet", "-m", "one", cwd=seed)
    git("push", "--quiet", str(origin), "main", cwd=seed)
    git("clone", "--quiet", f"--separate-git-dir={git_dir}", str(origin), str(work))
    (work / "a.md").write_text("two\n")
    # GitHub lists no open pull request for the branch, so one is opened.
    apps = code_hosts.github.apps()
    kept = apps.call

    async def call(repo, permissions, method, path, **kwargs):  # noqa: ANN001, ANN202
        answered = await kept(repo, permissions, method, path, **kwargs)
        return [] if method == "GET" and path.endswith("/pulls") else answered

    monkeypatch.setattr(apps, "call", call)
    await code_hosts.of().publish(
        repo=OWN, workspace=work, git_dir=git_dir, branch="mh/t-1",
        title=await outbound.prepare(f"Fix what {PAT} saw", outbound.Context(outbound.GITHUB, outbound.TITLE, outbound.FIXED)),
        body=await outbound.prepare(SAID, _said(outbound.BODY)), commit_message=f"Fix what {PAT} saw",
        pr_record=tmp_path / "pull-request.md",
    )  # fmt: skip
    assert git("log", "-1", "--format=%B", "mh/t-1", cwd=origin) == "Fix what pat-gh saw"
    [opened] = [json.loads(body) for method, path, body in made if method == "POST" and path.endswith("/pulls")]
    assert opened["title"] == "Fix what pat-gh saw" and opened["body"].startswith(NAMED)


async def test_the_words_a_filing_keeps_are_the_words_the_repos_issue_has(sent, monkeypatch):
    """The sweep compares an issue with the words kept as it was filed: a login in place of an email is no change."""
    made, tracker = sent
    kept: dict = {}
    monkeypatch.setattr(filings, "keep", lambda key, **fields: kept.update(fields))

    async def once(key, writer, repo, create, *args, **kwargs):  # noqa: ANN001, ANN002, ANN003, ANN202
        await create()

    async def ready(draft, where, events):  # noqa: ANN001, ANN202
        return issue_builder._Made(draft.body, {"points": 1})

    monkeypatch.setattr(filings, "once", once)
    monkeypatch.setattr(issue_builder, "_ready", ready)
    draft = issue_builder.Draft(
        key="k-1", repo=OWN, title=f"Fix what {PAT} saw", body=SAID, written=outbound.FIXED,
        title_written=outbound.FIXED, by=PAT,
    )  # fmt: skip
    with pytest.raises(IndexError):  # nothing is filed here, and no part was made
        await issue_builder._write(draft, tracker, None, None)
    [filed] = [json.loads(body) for method, path, body in made if method == "POST" and path.endswith("/issues")]
    assert kept["sizing"][filings.WRITTEN_WORDS] == copies.words_hash(filed["title"], filed["body"])
