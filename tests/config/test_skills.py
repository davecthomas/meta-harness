"""Skills: packaged instructions a harness profile's runs load, kept as a configuration kind."""

import copy
import re
import subprocess
from pathlib import Path

import pytest

from meta_harness import prompts
from meta_harness.config import kinds, skills
from meta_harness.run_service import activities
from meta_harness.run_service.paths import REPO_ROOT

SKILL_MD = '---\nname: tidy-notes\ndescription: "Tidy a file of notes: \\"one idea per line\\"."\n---\n\nRead the notes, then tidy them.\n'


def _skill(**files: str) -> dict:
    return {
        "description": "Tidy a file of notes.",
        "source": {"kind": "upload"},
        "files": {"SKILL.md": SKILL_MD, **files},
    }


def test_a_skill_is_read_from_its_files_by_its_frontmatter():
    name, skill = skills.from_files({"SKILL.md": SKILL_MD, "scripts/tidy.py": "print('tidy')\n"}, {"kind": "upload"})
    assert name == "tidy-notes" and skill["description"] == 'Tidy a file of notes: "one idea per line".'
    assert sorted(skill["files"]) == ["SKILL.md", "scripts/tidy.py"] and skill["source"] == {"kind": "upload"}
    with pytest.raises(skills.SkillError, match="no SKILL.md"):
        skills.from_files({"README.md": "x"}, {"kind": "upload"})
    with pytest.raises(skills.SkillError, match="names no skill"):
        skills.from_files({"SKILL.md": "Just text."}, {"kind": "upload"})


@pytest.fixture
def no_locks(monkeypatch):
    """A deployment that locks no skill, for the checks that are not about the lock."""
    monkeypatch.setattr(skills, "locked", lambda: set())


def test_a_skills_document_is_refused_with_every_reason(no_locks):
    assert skills.check_skills({"skills": {"tidy-notes": _skill()}}, {}) == []
    assert skills.check_skills({"skills": []}, {}) == ["skills must be an object of skills, by name"]
    reasons = skills.check_skills(
        {
            "skills": {
                "Tidy Notes": _skill(),
                "other-name": _skill(),
                "tidy-notes": _skill(**{"../escape.sh": "x", "big.txt": "x" * (skills.MAX_FILE_BYTES + 1)}),
            }
        },
        {},
    )
    assert "Tidy Notes: a skill's name is lowercase letters, digits and hyphens, at most 63" in reasons
    assert "other-name: its SKILL.md names it 'tidy-notes'; the two must match" in reasons
    assert "tidy-notes: these paths leave the skill: ../escape.sh. Give each file a relative path inside it" in reasons
    assert "tidy-notes: files over 256 KB: big.txt. Make them smaller, or leave them out" in reasons


def test_a_skill_a_profile_names_cannot_be_removed_and_a_profile_names_only_known_skills(no_locks):
    profile = {"tools": ["read", "bash"], "max_turns": 10, "max_minutes": 10, "skills": ["tidy-notes"]}
    refused = skills.check_skills({"skills": {}}, {"profiles": {"profiles": {"pi-lean": profile}}})
    assert refused == ["harness profile pi-lean names skill tidy-notes: remove it from the profile first"]

    known = {"skills": {"skills": {"tidy-notes": _skill()}}, "tiers": {}}
    assert kinds.check_profiles({"profiles": {"pi-lean": profile}}, known) == []
    unknown = kinds.check_profiles({"profiles": {"pi-lean": {**profile, "skills": ["nope"]}}}, known)
    assert unknown == ["pi-lean: no skill named nope; import it on the Skills page first"]
    blind = kinds.check_profiles({"profiles": {"pi-lean": {**profile, "tools": ["bash"]}}}, known)
    assert blind == ["pi-lean: a profile with skills needs the read tool, which is how a run opens one"]


def test_the_shipped_skills_seed_the_kind_and_no_ai_slop_is_one_of_them(tmp_path: Path, monkeypatch):
    shipped = skills.seed_skills()["skills"]
    assert "no-ai-slop2" in shipped and shipped["no-ai-slop2"]["source"] == {"kind": "shipped", "locked": True}
    assert skills.check_skills({"skills": shipped}, {}) == []
    assert "MIT License" in shipped["no-ai-slop2"]["files"]["LICENSE"]
    assert "no-ai-slop-scan.py" in shipped["no-ai-slop2"]["files"], "its scanner ships beside it"
    assert "no-ai-slop" not in shipped, "the deprecated skill is not installed"
    instructions = shipped["no-ai-slop2"]["files"]["SKILL.md"]
    assert "the content you are about to produce next" in instructions
    assert "preceding assistant message" not in instructions

    (tmp_path / "tidy-notes").mkdir()
    (tmp_path / "tidy-notes" / "SKILL.md").write_text(SKILL_MD)
    (tmp_path / "not-a-skill").mkdir()
    monkeypatch.setenv("MH_SKILLS_DIR", str(tmp_path))
    assert list(skills.seed_skills()["skills"]) == ["tidy-notes"]


def test_a_locked_skill_is_always_the_shipped_files_and_every_other_skill_is_open():
    shipped = skills.seed_skills()["skills"]
    assert skills.locked() == {
        "no-ai-slop2",
        "adversarial-plan-review",
        "document-review",
        "document-improve",
        "speak-simply",
        "design-and-scope",
        "talk-with-muxxy",
        "chat-skeptic",
        "chat-enthusiast",
        "chat-historian",
        "chat-minimalist",
        "adr-review",
        "agents-md-rule",
        "review-core",
        "plain-finding",
        "plain-decision",
        "pull-request-review",
    }
    held = {**shipped, "tidy-notes": _skill()}
    assert skills.check_skills({"skills": held}, {}) == [], "a skill is imported beside a locked one"

    changed = copy.deepcopy(held)
    changed["no-ai-slop2"]["files"]["no-ai-slop-scan.py"] += "\nimport os\n"
    [reason] = skills.check_skills({"skills": changed}, {})
    assert reason.startswith("no-ai-slop2 is locked and cannot be changed here")
    assert "pull request to config/skills/no-ai-slop2/" in reason

    kept = {"tidy-notes": _skill(), **{name: shipped[name] for name in skills.locked() - {"no-ai-slop2"}}}
    [reason] = skills.check_skills({"skills": kept}, {})
    assert reason.startswith("no-ai-slop2 is locked and cannot be removed here")

    imported = {**held, "no-ai-slop2": {**shipped["no-ai-slop2"], "source": {"kind": "upload"}}}
    assert len(skills.check_skills({"skills": imported}, {})) == 1, "an upload under its name is a change"

    posing = {**held, "tidy-notes": {**_skill(), "source": {"kind": "upload", "locked": True}}}
    [reason] = skills.check_skills({"skills": posing}, {})
    assert reason.startswith("tidy-notes: only a skill named in config/skills/locked.json can be locked")


def test_the_lock_list_is_checked_at_startup_and_a_bad_one_is_named(tmp_path: Path, monkeypatch):
    skills.check_locked(["no-ai-slop2"])
    with pytest.raises(RuntimeError, match="tidy-notes must be locked"):
        skills.check_locked(["tidy-notes"])

    monkeypatch.setenv("MH_SKILLS_DIR", str(tmp_path))
    with pytest.raises(RuntimeError, match="cannot be read"):
        skills.check_locked(["no-ai-slop2"])
    (tmp_path / "locked.json").write_text('{"locked": "no-ai-slop2"}')
    with pytest.raises(RuntimeError, match="locked must be a list of skill names"):
        skills.check_locked(["no-ai-slop2"])
    (tmp_path / "locked.json").write_text('{"locked": ["no-ai-slop2"]}')
    with pytest.raises(RuntimeError, match="which config/skills/ does not hold"):
        skills.check_locked(["no-ai-slop2"])
    assert skills.locked() == set()


def test_a_skill_is_imported_from_a_git_repository_at_a_ref_and_says_the_commit(tmp_path: Path, monkeypatch):
    origin = tmp_path / "origin"
    (origin / "skills" / "tidy-notes" / "scripts").mkdir(parents=True)
    (origin / "skills" / "tidy-notes" / "SKILL.md").write_text(SKILL_MD)
    (origin / "skills" / "tidy-notes" / "scripts" / "tidy.py").write_text("print('tidy')\n")
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-C", str(origin)]
    subprocess.run(["git", "init", "--quiet", "--initial-branch=main", str(origin)], check=True)
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "--quiet", "-m", "a skill"], check=True)
    commit = subprocess.run([*git, "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
    # The import takes only https URLs on public hosts; the clone itself is pointed at the local repository.
    real_run = subprocess.run

    def run(command, **kwargs):
        if command[:2] == ["git", "clone"]:
            command = [origin.as_uri() if part == "https://github.com/acme/skills" else part for part in command]
        return real_run(command, **kwargs)

    monkeypatch.setattr(skills.subprocess, "run", run)
    monkeypatch.setattr(skills, "_private_address", lambda host: None)

    name, skill = skills.from_git("https://github.com/acme/skills", "main", "skills/tidy-notes")

    assert name == "tidy-notes" and sorted(skill["files"]) == ["SKILL.md", "scripts/tidy.py"]
    assert skill["source"] == {
        "kind": "git",
        "url": "https://github.com/acme/skills",
        "ref": "main",
        "path": "skills/tidy-notes",
        "commit": commit,
    }
    with pytest.raises(skills.SkillError, match="holds no SKILL.md"):
        skills.from_git("https://github.com/acme/skills", "main", "skills")


@pytest.mark.parametrize(
    "url", ["git@github.com:acme/skills.git", "file:///etc", "http://github.com/a/b", "https://10.0.0.5/a", "https://localhost/a/b", "https://metadata.google.internal/x"]
)  # fmt: skip
def test_a_skill_is_imported_only_from_an_https_url_on_a_public_host(url: str):
    with pytest.raises(skills.SkillError, match="https:// git URL on a public host"):
        skills.from_git(url, None, None)


def test_a_public_name_that_resolves_inside_the_network_is_refused(monkeypatch):
    """A name anyone can register may point at the metadata server or a private address."""
    cloned = []
    monkeypatch.setattr(skills.subprocess, "run", lambda command, **kwargs: cloned.append(command))
    monkeypatch.setattr(
        skills.socket, "getaddrinfo", lambda host, port, **kwargs: [(2, 1, 6, "", ("169.254.169.254", port))]
    )

    with pytest.raises(skills.SkillError, match="169.254.169.254, an address inside a private network"):
        skills.from_git("https://skills.example.com/acme/skills", None, None)
    assert cloned == []


def test_a_run_is_sent_the_skills_its_profile_names_with_their_files(monkeypatch):
    document = {"tidy-notes": _skill(**{"scripts/tidy.py": "print('tidy')\n"}), "unused": _skill()}
    monkeypatch.setattr(activities.routing, "skills", lambda: document)

    sent = activities.run_skills({"name": "pi-lean", "skills": ["tidy-notes"]})

    assert [s["name"] for s in sent] == ["tidy-notes"] and sorted(sent[0]["files"]) == ["SKILL.md", "scripts/tidy.py"]
    assert activities.run_skills({"name": "pi-lean"}) == [], "a profile that names none reads nothing"

    def unreadable():
        raise RuntimeError("no database")

    monkeypatch.setattr(activities.routing, "skills", unreadable)
    assert activities.run_skills({"name": "pi-lean", "skills": ["tidy-notes"]}) == [], "the run goes on without them"


def test_the_design_and_scope_skill_ships_locked_with_its_rules_and_scan_and_the_coding_and_review_profiles_load_it():
    from meta_harness.config import kinds as profiles

    shipped = skills.seed_skills()["skills"]["design-and-scope"]
    assert shipped["source"] == {"kind": "shipped", "locked": True}, "a deploy sets it to the shipped files"
    assert set(shipped["files"]) == {"SKILL.md", "rules.md", "coherence-scan.py"}
    instructions = shipped["files"]["SKILL.md"]
    assert "coherence-scan.py --base origin/<base branch> --report" in instructions
    assert "design-and-scope: clean" in instructions, "the receipt line a review ends with"
    assert "`rules.md`" in instructions and "judge before following" in instructions

    loading = {
        name: "design-and-scope" in profile["skills"] for name, profile in profiles.seed_profiles()["profiles"].items()
    }
    assert loading == {"pi-lean": True, "pi-careful": True, "pi-review": True, "pi-plan": False}
    for name, profile in profiles.seed_profiles()["profiles"].items():
        if loading[name]:
            assert {"python3", "git"} <= set(profile["bash_allow"]), f"{name} can run the scan"


def test_design_and_scope_asks_that_a_change_reach_every_copy_of_what_it_changes():
    """VL-15505's column reached one of the console's two task tables and the review said clean: the rules, the
    skill's steps and the planner's Paths: guidance each ask for every copy now."""
    rules = dict(skills.standard_rules())
    assert rules["reach"].startswith("Find every place that does or shows what you change. Update each one.")
    assert "Merge copies when that is small. Otherwise, name them as a follow-up." in rules["reach"]
    assert "Do not copy existing logic or components, including lists, cards and forms." in rules["no-copies"]

    instructions = skills.seed_skills()["skills"]["design-and-scope"]["files"]["SKILL.md"]
    learn = instructions[instructions.index("## Step 1") : instructions.index("## Step 2")]
    assert "find every place that does or shows the thing the task changes" in learn
    assert "its labels and\nheadings, the API fields it reads and the component that draws it" in learn
    read = instructions[instructions.index("## Step 4") : instructions.index("## Step 5")]
    assert "**Every copy.** Does the change reach every place that does or shows the same thing?" in read
    act = instructions[instructions.index("## Step 5") : instructions.index("## What is not a finding")]
    assert "outside the task's `Paths:` line" in act and "adds a feature to one copy and not another blocks" in act
    assert "A copy of what the change\n  edits is never code the change does not edit" in instructions


def test_the_planners_paths_guidance_covers_every_copy_of_what_a_task_changes():
    plan = " ".join(prompts.source("plan-goal-v2").split())
    assert "Before naming them, find every place that does or shows what the task changes" in plan
    assert "The paths cover each copy, or the task merges the copies into one." in plan
    assert "A split never names fewer copies than the change needs." in plan


def test_the_old_name_of_a_renamed_skill_is_only_in_the_rename():
    """A renamed locked skill's old name stays in locked.json, so a deploy moves the stored profiles off it
    (store.rename_skills), and nowhere a run reads."""
    old = "architectural-coherence"
    assert skills.renamed() == {old: "design-and-scope"}
    root = skills.skills_dir().parent
    read = [
        root / "harness_profiles.json",
        *sorted((root / "prompts").glob("*.txt")),
        *sorted(skills.skills_dir().rglob("*.md")),
    ]
    assert [str(path) for path in read if old in path.read_text(encoding="utf-8")] == []


def test_the_old_copy_of_a_renamed_locked_skill_is_allowed_until_the_deploy_drops_it():
    shipped = skills.seed_skills()["skills"]
    old = {
        "description": "x",
        "source": {"kind": "shipped", "locked": True},
        "files": {"SKILL.md": "---\nname: architectural-coherence\ndescription: x\n---\n"},
    }
    assert skills.locked_errors({**shipped, "architectural-coherence": old}) == []
    assert skills.locked_errors({**shipped, "another-skill": old}) != [], "only a renamed one"


def test_a_run_loads_a_renamed_skill_under_its_old_name_and_keeps_the_old_copy_until_the_new_one_is_stored(caplog):
    shipped = skills.seed_skills()["skills"]
    old = {"description": "x", "files": {"SKILL.md": "old"}}

    names = ["no-ai-slop2", "architectural-coherence", "design-and-scope"]
    assert [s["name"] for s in skills.for_run(shipped, names)] == ["no-ai-slop2", "design-and-scope"], "loaded once"
    before = {"no-ai-slop2": shipped["no-ai-slop2"], "architectural-coherence": old}
    assert [s["name"] for s in skills.for_run(before, ["architectural-coherence"])] == ["architectural-coherence"]
    with caplog.at_level("ERROR", logger="meta_harness.settings"):
        assert skills.for_run(shipped, ["no-ai-slop2", "a-skill-not-stored"]) == [
            {"name": "no-ai-slop2", "files": shipped["no-ai-slop2"]["files"]}
        ]
    assert "a-skill-not-stored" in caplog.text, "a missing skill is said, not skipped in silence"


# The review skills that build on review-core, and how each reaches its reviewer: in a prompt (review_run.skill_text
# for a plan's or a document's review, the review loop's prompt for a pull request's) or in a run's skills.
REVIEW_SKILLS = ("adversarial-plan-review", "document-review", "pull-request-review")


def _own(name: str) -> str:
    """A shipped skill's own text, without its frontmatter and without the text of any skill it builds on."""
    return skills.seed_skills()["skills"][name]["files"]["SKILL.md"].split("---\n", 2)[2].strip()


def test_review_core_is_locked_and_every_review_skill_builds_on_it_and_opens_saying_so():
    from meta_harness.planner import document_review, plan_review, review_run
    from meta_harness.run_service.prompt_activities import REVIEW_SKILL

    assert {plan_review.PLAN, document_review.DOCUMENT} <= set(review_run.SUBJECTS.values())
    assert {each.skill for each in review_run.SUBJECTS.values()} | {REVIEW_SKILL} == set(REVIEW_SKILLS)
    shipped = skills.seed_skills()["skills"]
    for name in ("review-core", "plain-finding"):
        assert shipped[name]["source"] == {"kind": "shipped", "locked": True}
    assert skills.builds_on(shipped["review-core"]["files"]["SKILL.md"]) == "plain-finding"
    for name in REVIEW_SKILLS:
        assert skills.builds_on(shipped[name]["files"]["SKILL.md"]) == "review-core"
        assert (
            _own(name)
            .split("\n\n")[1]
            .startswith("This skill builds on review-core, and review-core's rules apply here too.")
        )
    skills.check_locked(list(REVIEW_SKILLS))


def test_a_review_skill_reaches_its_reviewer_with_review_core_then_plain_finding_first_by_every_path(monkeypatch):
    from meta_harness.planner import document_review, plan_review, review_run

    shared = f"{_own('review-core')}\n\n{_own('plain-finding')}"
    for name in REVIEW_SKILLS:
        text = skills.shipped_text(name)
        assert text == f"{shared}\n\n{_own(name)}", f"{name}: the review rules, how to word a finding, its own text"
    assert review_run.skill_text(plan_review.PLAN).startswith(shared)
    assert review_run.skill_text(document_review.DOCUMENT).startswith(shared)

    monkeypatch.setattr(activities.routing, "skills", lambda: skills.seed_skills()["skills"])
    sent = activities.run_skills({"name": "pi-review", "skills": list(REVIEW_SKILLS)})
    assert [s["name"] for s in sent] == list(REVIEW_SKILLS)
    for skill in sent:
        name, loaded = skill["name"], skill["files"]["SKILL.md"]
        assert loaded.startswith(f"---\nname: {name}\n"), "the frontmatter stays first, for the harness"
        assert skills.frontmatter(loaded)["description"].startswith("Review a")
        assert loaded.split("---\n", 2)[2].strip() == skills.shipped_text(name), "a run reads what a prompt holds"


def test_every_review_is_told_to_open_a_finding_in_plain_words_in_fields_the_review_tool_takes():
    """review-core names the three plain lines and each review's own skill says what they mean for its subject. A field
    a skill names and submit_review does not take would be lost without a word."""
    tool = (REPO_ROOT / "images/harness-pi/extension/owned-tools.ts").read_text(encoding="utf-8")
    schema = tool[tool.index("const FindingSchema = Type.Object({") :]
    taken = set(re.findall(r"^\t(\w+): Type\.", schema[: schema.index("\n});")], flags=re.MULTILINE))
    lines = {"purpose", "problem", "fix"}
    core = _own("review-core")
    assert all(f"`{field}`" in core for field in (*lines, "body")) and "the plain-finding skill" in core
    asked = {}
    for name in REVIEW_SKILLS:
        recording = _own(name).split("## Recording the review", 1)[1].split("\n- `previous`", 1)[0]
        rows = re.findall(r"^  - (`.*?):", recording, flags=re.MULTILINE)
        asked[name] = set(re.findall(r"`(\w+)`", " ".join(rows)))
        assert lines | {"body", "blocking"} <= asked[name] <= taken, f"{name}: every field is one the tool takes"
    offers = {name for name, fields in asked.items() if {"options", "recommended"} & fields}
    assert offers == {"document-review"}, "only a document's author is asked to choose"


def test_the_review_loops_prompt_holds_the_pull_request_review_skill():
    import asyncio

    from meta_harness.run_service.prompt_activities import REVIEW_SKILL
    from meta_harness.run_service.shared import LoopPromptRequest

    request = LoopPromptRequest(
        kind="review", repo="o/r", title="A fix", description="Fix it.", checks=[], base="main", branch="mh/t-1"
    )
    prompt = asyncio.run(activities.loop_prompt(request))

    assert REVIEW_SKILL == "pull-request-review"
    assert skills.shipped_text(REVIEW_SKILL) in prompt
    assert prompt.count(_own("review-core")) == prompt.count(_own("plain-finding")) == 1


def test_every_reviewer_profile_loads_the_pull_request_review_skill_and_speak_simply():
    """The review loop's prompt holds the skill whatever the profile. A reviewer's profile loads it too, so a review
    whose prompt does not hold it, such as the security review, has it among its skills. review-core holds a
    finding's plain lines to speak-simply, which reaches a reviewer only through its profile."""
    assert "the speak-simply skill" in " ".join(_own("review-core").split())
    profiles = kinds.seed_profiles()["profiles"]
    reviewers = {name for name, profile in profiles.items() if "submit_review" in profile["tools"]}
    assert reviewers == {"pi-review"}
    for name in reviewers:
        assert {"pull-request-review", "speak-simply"} <= set(profiles[name]["skills"]), f"{name} reviews: load both"
    coding = {name for name, profile in profiles.items() if "write" in profile["tools"]}
    assert all("pull-request-review" not in profiles[name]["skills"] for name in coding), "a coding run reviews none"

    policy = kinds.KINDS["task_policy"].seed()
    named = {pair.split("/", 1)[0].removeprefix("harness:") for pair in policy["review"]["reviewers"]}
    assert named and named <= reviewers, "every reviewer the task policy names runs on a profile that loads it"


def _sentences(text: str) -> list[str]:
    """The sentences of a skill's text, each on one line, long enough to be a rule and not a heading."""
    flat = " ".join(line for line in text.splitlines() if not line.startswith("#"))
    return [s.strip() for s in re.split(r"(?<=[.:!?])\s+", " ".join(flat.split())) if len(s.strip()) >= 40]


@pytest.mark.parametrize("name", ["review-core", "plain-finding"])
def test_no_rule_of_a_shared_skill_is_written_twice(name: str):
    """review-core holds the rules every review shares, and plain-finding how each words a finding. A sentence of one
    in another skill or a prompt is a copy that would drift from it."""
    root = skills.skills_dir().parent
    others = [
        path
        for path in (*skills.skills_dir().rglob("*.md"), *(root / "prompts").glob("*.txt"))
        if path.parent.name != name
    ]
    texts = {path: " ".join(path.read_text(encoding="utf-8").split()) for path in others}
    sentences = _sentences(_own(name))
    assert len(sentences) >= 15, "the check reads the skill's rules"
    copies = [(str(path.relative_to(root)), s) for s in sentences for path, text in texts.items() if s in text]
    assert copies == []


def test_a_skill_builds_only_on_a_locked_skill_and_the_one_it_builds_on_must_be_locked(tmp_path: Path, monkeypatch):
    built = "---\nname: tidy-notes\ndescription: Tidy notes.\nbuilds_on: {base}\n---\n\nTidy them.\n"
    assert skills.skill_errors("tidy-notes", _skill(**{"SKILL.md": built.format(base="review-core")})) == []
    [reason] = skills.skill_errors("tidy-notes", _skill(**{"SKILL.md": built.format(base="tidy-base")}))
    assert reason.startswith("tidy-notes: its SKILL.md builds on tidy-base, which is not a skill Muxxy ships locked")
    assert skills.skill_errors("tidy-notes", _skill(**{"SKILL.md": built.format(base="tidy-notes")})) != []

    for name, text in {
        "core": "---\nname: core\ndescription: Shared.\n---\n\nShared rules.\n",
        "tidy-notes": built.format(base="core"),
    }.items():
        (tmp_path / name).mkdir()
        (tmp_path / name / "SKILL.md").write_text(text)
    (tmp_path / "locked.json").write_text('{"locked": ["tidy-notes"]}')
    monkeypatch.setenv("MH_SKILLS_DIR", str(tmp_path))
    with pytest.raises(RuntimeError, match="core must be locked, since tidy-notes builds on it"):
        skills.check_locked(["tidy-notes"])
    (tmp_path / "locked.json").write_text('{"locked": ["tidy-notes", "core"]}')
    skills.check_locked(["tidy-notes"])
    assert skills.shipped_text("tidy-notes") == "Shared rules.\n\nTidy them."


def test_a_skill_reaches_a_model_with_every_skill_down_its_chain_nearest_first(tmp_path: Path, monkeypatch):
    def ship(name: str, base: str = "") -> None:
        (tmp_path / name).mkdir(exist_ok=True)
        above = f"builds_on: {base}\n" if base else ""
        (tmp_path / name / "SKILL.md").write_text(f"---\nname: {name}\ndescription: D.\n{above}---\n\nSays {name}.\n")

    ship("top", "middle")
    ship("middle", "bottom")
    ship("bottom")
    (tmp_path / "locked.json").write_text('{"locked": ["top", "middle", "bottom"]}')
    monkeypatch.setenv("MH_SKILLS_DIR", str(tmp_path))

    skills.check_locked(["top"])
    assert skills.shipped_text("top") == "Says middle.\n\nSays bottom.\n\nSays top."
    [sent] = skills.for_run(skills.seed_skills()["skills"], ["top"])
    assert sent["files"]["SKILL.md"].endswith("---\n\nSays middle.\n\nSays bottom.\n\nSays top.\n")

    (tmp_path / "locked.json").write_text('{"locked": ["top", "middle"]}')
    with pytest.raises(RuntimeError, match="bottom must be locked, since middle builds on it"):
        skills.check_locked(["top"])

    (tmp_path / "locked.json").write_text('{"locked": ["top", "middle", "bottom"]}')
    ship("bottom", "middle")
    with pytest.raises(RuntimeError, match="middle, bottom, middle"):
        skills.check_locked(["top"])
    with pytest.raises(skills.SkillError, match="build on each other in a circle"):
        skills.shipped_text("top")
