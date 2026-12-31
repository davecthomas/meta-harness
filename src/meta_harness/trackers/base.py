"""What every issue tracker the meta-harness works with can do, whichever system holds the issues.

A tracker is where a goal's issues live: the planner reads issues from it, creates a plan's or a split's issues
in it, and tells it how each issue's task is going. An adapter is one tracker's implementation of `Tracker`.
The code host, where branches and pull requests live, is a separate thing and is not behind this interface.

An issue's ref names its tracker by its first part, the scheme: `github:<owner>/<repo>#<number>`. Everything
outside an adapter treats the rest of a ref as opaque: it is stored, compared and passed back, never parsed.
"""

import asyncio
import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol
from meta_harness import errors

# Where an issue stands, in the words every tracker's adapter maps to its own: an issue no one has started,
# one whose task is running, one whose pull request is open for review, and one that is done.
TODO, IN_PROGRESS, IN_REVIEW, DONE = "todo", "in_progress", "in_review", "done"
STATUSES = (TODO, IN_PROGRESS, IN_REVIEW, DONE)
# How a closed issue was closed, as its tracker says: its work done, or work that will not be done.
CLOSED_DONE, CLOSED_WONT_DO = "done", "wont_do"


# The label every issue the meta-harness creates or changes carries, so a person in the tracker can tell its
# work from anyone else's and list it. A deployment may name another (the trackers configuration's `label`).
MARK_LABEL = "ai:muxxy"


def configured_label() -> str:
    """The deployment's label for issues the meta-harness created or changed."""
    from meta_harness.trackers import registry

    return registry.mark_label()


class Marked:
    """The refs an adapter has labeled since the service started, so each issue is labeled with one call and
    not one for every later write. Shared by an adapter and the copies of it bound to goals."""

    def __init__(self) -> None:
        # Each with the label it was given, so a changed label is added too.
        self.refs: set[tuple[str, str]] = set()


class TrackerError(errors.OutsideError, RuntimeError):
    """A tracker call failed. `retryable` is False when repeating it would fail the same way; `status` is the
    tracker's HTTP status when it answered with one."""

    def __init__(self, message: str, retryable: bool = True, status: int | None = None) -> None:
        super().__init__(message)
        self.retryable = retryable
        self.status = status

    def answers(self) -> int:
        """422 for a call the tracker refused and would refuse again, which the person changes; 502 when the
        tracker failed."""
        return 502 if self.retryable else 422


class TrackerSettingError(errors.SettingError, TrackerError):
    """The tracker refused a setting the call used, or the setting is missing: a project, a status, an assignee. A
    setting error, so Muxxy Health shows it as setup; still a TrackerError, so every caller that goes on past a
    failed tracker call goes on past this one (docs/technical-design.md, "Creating a goal")."""

    def __init__(self, message: str, fix_at: str | None = None, status: int | None = None) -> None:
        super().__init__(message, retryable=False, status=status)
        if fix_at:
            self.fix_at = fix_at


# What `make_ready` did with an issue: moved it to the status its project asks for, or found it there already.
# NO_STATUS: the tracker has no status to wait for (GitHub, the own tracker), so an open issue is ready. UNSET:
# the issue's project names no pick-up status though its tracker has statuses, so nothing in it is ready and the
# issue stays in the status the tracker first gave it.
MOVED, THERE, NO_STATUS, UNSET = "moved", "there", "no_status", "unset"
# A project's pick-up state (`ready_status`) is one of three: NO_STATUS, UNSET, or CHOSEN, with the status by name.
CHOSEN = "chosen"
# What an issue's `awaits_status` holds while its project's pick-up status is not chosen (UNSET): a value of its own,
# never a status's name, so the issue waits like any other that is not ready.
NOT_CHOSEN = "(no pick-up status)"


@dataclass(frozen=True)
class Ready:
    """What `make_ready` did with an issue, told apart so a caller that files an issue on its own can say when
    the issue's project names no status to move it to."""

    # MOVED, THERE, NO_STATUS or UNSET.
    outcome: str
    # The setting that names the project's pick-up status, by a name that stays the same
    # (`trackers.jira.projects.VL.pickup_status`): what needs the operator lists it under while it is empty. ""
    # for a tracker with no statuses.
    setting: str = ""
    # With UNSET: what the empty setting leaves undone and where to set it, in the tracker's words.
    said: str = ""


@dataclass(frozen=True)
class Pickup:
    """A project's pick-up state, as `ready_status` reads it: one of three answers, never an empty string for two."""

    # NO_STATUS: the tracker has no statuses, so an open issue is ready. UNSET: the project has statuses and nobody
    # chose its pick-up status, so nothing in it is ready. CHOSEN: `status` names the status an issue needs.
    state: str
    status: str = ""
    # The setting that names it, as `Ready.setting` does; "" for a tracker with no statuses.
    setting: str = ""
    # With UNSET: what the empty setting leaves undone and where a sysadmin sets it, as `Ready.said` says it.
    said: str = ""


class NoPickupStatus(TrackerSettingError):
    """A project with statuses whose pick-up status nobody chose: Muxxy files nothing there and starts no goal on it,
    since nothing in it would be ready. The text is the tracker's `Pickup.said`, which names the setting."""

    fix_at = "config:trackers"


@dataclass
class Issue:
    ref: str
    # The code repo the issue's work is done in, as owner/name.
    repo: str
    number: int
    title: str
    body: str
    labels: list[str]
    state: str
    depends_on: list[str] = field(default_factory=list)
    checks: list[str] = field(default_factory=list)
    updated_at: str = ""
    # The body's `Paths:` lines: the areas the task locks, so issues naming one area run in turn.
    paths: list[str] = field(default_factory=list)
    # Who opened the issue and what they are to the repo, as the tracker says (GitHub: OWNER, MEMBER,
    # COLLABORATOR, CONTRIBUTOR, NONE and so on). Empty when the tracker does not say.
    author: str = ""
    author_association: str = ""
    # The ref of the issue this one sits under in the tracker (Jira: its parent, such as an epic). None when it
    # has none or the tracker has no such thing.
    parent: str | None = None
    # The issue's status by the tracker's own name for it (Jira: Draft, Ready for Development). Empty where the
    # tracker has none but open and closed.
    status: str = ""
    # The status the issue needs before a goal takes it in, when it is in another; NOT_CHOSEN while its project's
    # pick-up status is not chosen. Empty when it is in that status, or its tracker has no statuses.
    awaits_status: str = ""
    # Whether the tracker counts the status as work under way, whatever its name. False where it has no statuses.
    in_progress: bool = False
    # How a closed issue was closed (CLOSED_DONE or CLOSED_WONT_DO). Empty while it is open, and where the tracker
    # does not say.
    closed_as: str = ""
    # When it closed, in ISO 8601. Empty while it is open.
    closed_at: str = ""
    # For a pull request, which GitHub numbers and reads as an issue: the issues its text closes. None for an issue.
    closes: list[str] | None = None
    # The email of who opened the issue, where the tracker gives it (Jira: its reporter's, unless their profile hides
    # it). Empty when the tracker does not say. Who may steer Muxxy's own code is decided by it (planner/muxxy_devs.py).
    author_email: str = ""
    # The number of the account that opened the issue, where the tracker gives it (GitHub). It stays the account's when
    # its login changes, and logins.people finds the person by it. None when the tracker does not say.
    author_number: int | None = None


@dataclass(frozen=True)
class Listed:
    """An open issue as a list to pick from shows it. It has no description: reading one for every issue of a
    large project takes many seconds."""

    ref: str
    number: int
    title: str
    labels: tuple[str, ...] = ()
    status: str = ""
    updated_at: str = ""


@dataclass(frozen=True)
class Listing:
    """A tracker's open issues to pick from. age: how many seconds ago they were read. error: why the newest
    read failed, when these are from an older one."""

    issues: tuple[Listed, ...]
    age: float = 0.0
    error: str = ""


@dataclass(frozen=True)
class Account:
    """The account Muxxy signs in to a tracker with, as the tracker names it. `id` stays the same for as long as
    the account does, such as Jira's account id, and is what code compares: an email may be hidden, and a service
    account's is not a person's. `name` is what people see beside what Muxxy writes there. person: whether it is a
    person's own account, as a deployment's first sign-in often is, so what Muxxy writes there shows under that
    person's name; False for an account made for Muxxy, such as a service account."""

    id: str
    name: str
    person: bool = True


@dataclass(frozen=True)
class FormerAccount:
    """An account Muxxy has signed in to a tracker with, as the planner keeps it (trackers/accounts.py). A change made
    with it is Muxxy's own up to `until`: the last time a check found Muxxy signed in with it, and one check's
    interval more. A person's own account is theirs again after that, as when a deployment moves to a service account
    and the person edits by hand. until is None for an account made for Muxxy, whose every change is Muxxy's."""

    id: str
    until: datetime | None = None

    def made(self, at: datetime | None) -> bool:
        """Whether a change made with this account at that time was Muxxy's. A time that can't be read is a person's."""
        if self.until is None:
            return True
        return at is not None and at <= self.until


# What Muxxy does in a tracker, each in the words for what it could not do (`Login.missing`, `cannot`). An adapter
# maps each to its tracker's own permission.
ABILITIES = {
    "read": "read issues",
    "create": "create issues",
    "edit": "edit an issue's title, description and labels",
    "comment": "comment on issues",
    "move": "change an issue's status",
    "assign": "assign issues",
    "link": "link a pull request to an issue",
}


@dataclass(frozen=True)
class Unchecked:
    """One place Muxxy could not check what its account may do there, such as a project, and the tracker's error
    that says why: no answer, or a sign-in without the scope the question needs. Never something to grant."""

    where: str
    error: TrackerError

    def said(self, title: str) -> str:
        """The place and why, in a sentence, for the tracker named by title."""
        return f"In {self.where}, Muxxy couldn't check what its {title} account may do: {self.error}"


@dataclass(frozen=True)
class Login:
    """What a tracker says of the account Muxxy signs in with (`Tracker.login`): who it is, each place with the
    abilities it lacks there, in plain words (`cannot`), which an admin of the tracker grants, and each place it
    could not be checked, with why. account is None for a tracker Muxxy has no sign-in of its own on: GitHub, where
    Muxxy works with each goal's own access, and Muxxy's own tracker."""

    account: Account | None = None
    missing: tuple[str, ...] = ()
    unchecked: tuple[Unchecked, ...] = ()


def cannot(title: str, where: str, abilities: Sequence[str]) -> str:
    """One line of `Login.missing`: what Muxxy's account in the tracker named by title can't do in one place, such as
    a project, by the names in ABILITIES."""
    said = [ABILITIES[ability] for ability in abilities]
    listed = said[0] if len(said) == 1 else f"{', '.join(said[:-1])} or {said[-1]}"
    return f"In {where}, Muxxy's {title} account can't {listed}."


@dataclass(frozen=True)
class Source:
    """Where a goal's issues come from within its tracker: the goal's repos, which its issues' work is done
    in, and the settings the tracker asks of a goal (for Jira, its project)."""

    repos: tuple[str, ...] = ()
    settings: dict = field(default_factory=dict)


class Tracker(Protocol):
    """One issue tracker. `repo` is always the code repo, owner/name. A tracker whose issues live somewhere a
    repo does not name (a project in another system) is told where by the goal: `bound` gives the adapter
    for one goal's Source, and the calls that name a repo are made on that."""

    # The first part of every ref this tracker's issues have.
    scheme: str
    # Whether the planner tells the tracker how an issue's task is going (planner/tracker_progress.py).
    writes_progress: bool

    def bound(self, source: Source) -> "Tracker":
        """This tracker for one goal: its repos and the settings it gave. A tracker that needs neither
        answers itself."""
        ...

    async def list_open(self, repo: str, label: str | None) -> list[Issue]:
        """The repo's open issues carrying the label; every open issue when label is None. An issue whose
        repo the tracker cannot tell, among several the goal has, comes with the first repo's and `repo`
        empty: it is held until it names one."""
        ...

    async def list_labeled(self, label: str, repos: Sequence[str]) -> list[Issue]:
        """The open issues carrying the label, for the label watch (planner/label_watch.py), which is the one
        reader of a watching goal's label. repos limits the read to those code repos; empty means every issue
        the tracker's goal binding covers. An issue whose repo the tracker cannot tell comes with `repo` empty.

        Raises:
            TrackerError: The tracker could not be read.
        """
        ...

    async def list_assigned(self, repo: str) -> list[Issue]:
        """The repo's open issues a person handed to the meta-harness in the tracker itself, by assigning them
        to the account it signs in as, whatever their labels. Empty for a tracker with no such way, and for a
        goal that did not ask to take them."""
        ...

    async def read(self, ref: str) -> Issue:
        """One issue as it is now, open or closed."""
        ...

    async def ensure_label(self, repo: str, label: str) -> None:
        """Makes sure an issue created for the repo can carry the label."""
        ...

    async def label_ready(self, repo: str, label: str) -> bool:
        """Whether the repo can take the label now, without creating it."""
        ...

    async def create_issue(
        self, repo: str, title: str, body: str, labels: list[str], parent: str | None = None
    ) -> Issue:
        """Creates one issue for the repo, carrying the labels. parent is the ref of an issue to create it under,
        for a tracker that has parents (Jira); one that has none ignores it. A parent the tracker refuses is
        left off, and the issue is created without one: the returned Issue's `parent` says what was set."""
        ...

    async def comment(self, ref: str, body: str) -> str:
        """Adds a comment to the issue. Returns the comment's address, or "" when the tracker gives none."""
        ...

    async def has_comment(self, ref: str, marker: str) -> bool:
        """Look for an exact request marker line. A miss never proves that a send failed."""
        ...

    async def add_section(self, ref: str, heading: str, text: str) -> None:
        """Adds a section to the end of the issue's description: the heading on a line of its own, then the
        text. The description it had is kept. Both come from `outbound.prepare`, the heading as a title and
        the text as a body for this tracker, so a plain string is refused (TypeError).

        Raises:
            TrackerError: The tracker refused the change; the message gives its reason. Not retryable, and
                nothing written, when the description already has a section with that heading or the heading
                is not one line.
        """
        ...

    async def rewrite(self, ref: str, title: str, body: str) -> None:
        """Replaces the issue's title and description with these, both from `outbound.prepare` (a plain string is
        refused, TypeError). For an issue Muxxy wrote and writes again, such as one System health drafts anew.

        Raises:
            TrackerError: The tracker refused the change; the message gives its reason.
        """
        ...

    async def mark(self, ref: str) -> None:
        """Makes the issue carry the meta-harness's label (MARK_LABEL, or the deployment's). An adapter calls
        it itself before every write to an issue (a comment, a status, a pull request's link) and creates
        every issue with the label, so no caller can change an issue and leave it unlabeled. Adding a label
        the issue has changes nothing."""
        ...

    async def add_label(self, ref: str, label: str) -> None:
        """Gives the issue the label, as a person would in the tracker, with the meta-harness's own. Adding a
        label the issue has changes nothing."""
        ...

    async def remove_label(self, ref: str, label: str) -> None:
        """Takes the label off the issue. Taking off a label the issue lacks changes nothing."""
        ...

    async def set_status(self, ref: str, status: str) -> str:
        """Moves the issue to one of STATUSES, as far as the tracker has such a state. Returns the status it is in
        now, by the tracker's own name for it, and "" when the issue did not change: it was there already or the
        tracker has no state for it. Code outside the trackers moves one through `own_edits.move`, which keeps that
        name."""
        ...

    async def close_unplanned(self, ref: str) -> bool:
        """Closes the issue as work that will not be done, in the tracker's own way of saying so: not planned on
        GitHub, a "Won't Do" status in Jira. Returns whether the issue changed: False when it was closed
        already. Raises TrackerError when the tracker has no such move for the issue, saying what to do."""
        ...

    async def ready_status(self) -> Pickup:
        """The bound goal's project's pick-up state: NO_STATUS for a tracker with no statuses, UNSET while nobody
        chose the project's pick-up status, else CHOSEN with the status by the tracker's own name for it."""
        ...

    async def make_ready(self, ref: str) -> Ready:
        """Moves the issue to its project's pick-up status. Returns what it did: moved it, found it there
        already, found the tracker has no statuses, or found the project names none. Raises TrackerError when
        the tracker has no such move, saying what to do."""
        ...

    async def link_pull_request(self, ref: str, pr_url: str, title: str) -> None:
        """Records the pull request on the issue, where the tracker does not find it by itself."""
        ...

    async def link_branch(self, ref: str, url: str, branch: str) -> None:
        """Records the task's branch on the issue, where the tracker does not show it by itself."""
        ...

    async def assignee(self, ref: str) -> str:
        """Who the issue is assigned to, as the id `assign` takes and `choices("assignee")` lists (GitHub: a
        login; Jira: an account id; the own tracker: a console user's email). "" when no one is."""
        ...

    async def assign(self, ref: str, person: str) -> bool:
        """Makes the person the issue's assignee. Returns whether the issue changed: False, and nothing written,
        when the issue has an assignee already, the person or anyone else, since the meta-harness never replaces
        or adds to a person's assignment.

        Raises:
            TrackerError: Not retryable, and nothing written, when the tracker does not know the person or
                cannot assign them this issue.
        """
        ...

    def url(self, ref: str) -> str | None:
        """Where a person reads the issue, or None for a ref that is not this tracker's."""
        ...

    async def account(self) -> Account | None:
        """The account Muxxy signs in to this tracker with, as the tracker names it; None for a tracker with no
        sign-in of Muxxy's own. Code that tells Muxxy's own changes from a person's compares this account's `id`.

        Raises:
            TrackerError: The tracker could not say.
        """
        ...

    async def login(self) -> Login:
        """Checks the account Muxxy signs in with: who it is, and what Muxxy needs to do there (ABILITIES) that it
        can't, in each place Muxxy works in this tracker. Writes nothing.

        Raises:
            TrackerError: The tracker could not be asked, or refused the sign-in itself.
        """
        ...

    def repo_of(self, ref: str) -> str:
        """A code repo of the goal's for the issue, owner/name: the one its work is done in when the ref says,
        else one to hold it under until the issue is read.

        Raises:
            ValueError: The ref is not one of this tracker's, or not one this goal's source covers.
        """
        ...


# A heading line of a description as the planner reads it, `#` to `######`, and the words it holds.
HEADING_LINE = re.compile(r"^ {0,3}#{1,6}[ \t]+(.+?)(?:[ \t]+#+)?[ \t]*$", re.MULTILINE)


def has_section(body: str, heading: str) -> bool:
    """Whether a description, as the planner reads it, has a heading of these words, whatever their capitals."""
    wanted = " ".join(heading.split()).casefold()
    return any(" ".join(found.split()).casefold() == wanted for found in HEADING_LINE.findall(body or ""))


def check_section(ref: str, body: str, heading: str) -> None:
    """Refuses a section the description cannot take: a heading that is not one line, or one it has already.

    Raises:
        TrackerError: Not retryable, so a caller does not write the section again and again.
    """
    if not heading.strip() or "\n" in heading.strip():
        raise TrackerError(f"a section's heading is one line of words, not {heading!r}", retryable=False)
    if has_section(body, heading):
        raise TrackerError(
            f"{ref}'s description already has a section {heading.strip()!r}, so it was not added again. Edit "
            "that section in the tracker, or add the text under another heading.",
            retryable=False,
        )


def with_section(description: str, heading: str, text: str, mark: str = "##") -> str:
    """A description with a section added at its end, for `Tracker.add_section`. mark starts the heading's line
    in the tracker's markup: `##` in Markdown, `h2.` in Jira's. The earlier text is kept; only the blank space
    at its end is trimmed, so one blank line comes before the new heading.

    Raises:
        ValueError: The heading is empty.
    """
    line = " ".join(heading.split())
    if not line:
        raise ValueError("a section's heading is empty: name the section")
    section = f"{mark} {line}\n\n{text.strip()}\n"
    earlier = description.rstrip()
    return f"{earlier}\n\n{section}" if earlier else section


def scheme_of(ref: str) -> str:
    """The tracker a ref names: its part before the first colon. "" for a ref with none."""
    scheme, colon, _ = ref.partition(":")
    return scheme if colon else ""


async def post_decision(tracker: Tracker, ref: str, body: str) -> bool:
    """Posts a comment that gives a decision on the issue and its reason: why it closed, why it is not started,
    where its work went. The one way to post such a comment. It is not progress, so it reaches every tracker:
    a router that leaves progress out for a tracker that shows it by itself (`WithOwn`, for GitHub) sends it.
    A caller that also changes the issue, such as closing it, posts this first and makes the change only once
    it was taken, so no reader sees the change without its reason. Returns whether the comment was sent:
    False only when a router skipped it.

    Raises:
        TrackerError: The tracker refused the comment.
    """
    post = getattr(tracker, "post", None)
    if post is None:
        await tracker.comment(ref, body)
        return True
    return bool(await post(ref, body, progress=False))


# How many issues one caller reads from a tracker at once (read_each).
READS_AT_ONCE = 8


async def read_each(
    read: Callable[[str], Awaitable[Issue]], refs: Sequence[str], at_once: int = READS_AT_ONCE
) -> dict[str, Issue | str]:
    """Reads each issue together, AT_ONCE at a time, with READ: a tracker's read, or one that keeps its answers.
    Returns each ref's issue, or for one the tracker did not answer for, its reason. So a caller that shows many
    issues shows the rest, and one failed read never fails its answer."""
    gate = asyncio.Semaphore(at_once)

    async def one(ref: str) -> Issue | str:
        async with gate:
            try:
                return await read(ref)
            except (TrackerError, ValueError, KeyError) as err:
                return str(err)

    found = await asyncio.gather(*(one(ref) for ref in refs))
    return dict(zip(refs, found))


@dataclass(frozen=True)
class Setting:
    """One setting of a tracker, as the console's form shows it."""

    name: str
    label: str
    # text; statuses: a name for each status; choice: one of what the adapter's `choices` lists for it; switch:
    # on or off, "yes" when on. A setting whose values the tracker can list is a choice, never text: the
    # console offers the list, so a name is picked and not mistyped.
    # entries: a list the operator adds to, each entry chosen from what `choices` lists for the setting and
    # holding the settings in `settings`; `entry` is what one entry is (a project), the name its choices are
    # asked by. entry_of: one of the entries of the setting named in `of`.
    kind: str = "text"
    required: bool = False
    help: str = ""
    settings: list["Setting"] = field(default_factory=list)
    entry: str = ""
    of: str = ""
    # What the form shows for an optional setting left empty: "The default" unless it says otherwise.
    empty: str = ""


# The goal setting that names who the goal's issues are assigned to, one of the people the tracker's
# `choices("assignee")` lists.
ASSIGNEE = "assignee"


class MakesEpics(Protocol):
    """A tracker that can create the issue a goal's whole plan goes under. Not every one can, so a caller looks
    for `create_epic` first."""

    async def create_epic(self, repo: str, title: str, body: str, labels: list[str]) -> Issue:
        """Creates the one issue that stands for a goal's whole plan, which the plan's tasks are created
        under: an epic where the tracker has them (Jira), else a plain issue. It carries the labels, the
        goal's among them. The planner never takes it in as a task (planner/epics.py)."""
        ...


class ListsPeople(Protocol):
    """A tracker that lists who can be assigned each repo's issues."""

    async def people(self, repo: str) -> list[dict[str, str]]:
        """The people the repo's issues can be assigned to, for the bound goal: each as the id `assign` takes
        (`value`) and a name a person reads (`label`), sorted by name (GitHub: the repo's assignable logins;
        Jira: the bound goal's project's assignable accounts, empty when no project is bound; the own tracker:
        the console's users by email). `choices("assignee")` offers these for the goal setting.

        Raises:
            TrackerError: The tracker could not list them, or repo is not owner/name.
        """
        ...


def assignee_setting(people: str) -> Setting:
    """The `assignee` goal setting every tracker declares. people says whom the tracker lists."""
    return Setting(
        ASSIGNEE,
        "Assignee",
        kind="choice",
        help=f"Who the goal's issues are assigned to: one of {people}. Leave it empty to assign them to the goal's owner.",
    )


def check_assignee(settings: dict[str, Any], fits: Callable[[str], bool], form: str) -> list[str]:
    """Why a goal's `assignee` setting cannot be used, for `Supported.check_goal`; empty when it can. It is
    optional, and else a string in the tracker's own form: fits says whether a value has that form, and form
    describes it. Whether the tracker knows the person is for `assign` to say, since only a call can tell."""
    value = settings.get(ASSIGNEE, "")
    if value == "":
        return []
    if isinstance(value, str) and value == value.strip() and "\n" not in value and len(value) <= 255 and fits(value):
        return []
    return [f"assignee is {form}, not {value!r}: choose one from the list, or leave it empty"]


def unknown_person(ref: str, person: str, where: str) -> TrackerError:
    """The error for a person the tracker cannot assign: a setting, which asking again never changes."""
    return TrackerSettingError(
        f"{ref} was not assigned: {person!r} is not one of {where}. Choose one of those for the goal's assignee, "
        "or add the person to the tracker."
    )


@dataclass(frozen=True)
class Supported:
    """One tracker the meta-harness supports, as its adapter module describes it (the module's SPEC). The
    registry is the list of these: a new tracker is one module and one line there."""

    scheme: str
    title: str
    description: str
    settings: list[Setting] = field(default_factory=list)
    # The environment variables its sign-in comes from, which are secrets and so not in the configuration.
    credentials: list[str] = field(default_factory=list)
    # Why settings cannot be used, given the registered repos' names in lower case (None: not known); empty
    # when they can.
    check: Callable[[dict[str, Any], set[str] | None], list[str]] = lambda settings, repos: []
    # What a goal that uses the tracker says besides its repos, such as the project its issues are in, for the
    # New goal form to draw; and why a goal's answers cannot be used, empty when they can.
    goal_settings: list[Setting] = field(default_factory=list)
    # site: the tracker's own settings to check against; None reads the active configuration's.
    check_goal: Callable[..., list[str]] = lambda settings, site=None: []
    # What a new goal starts with for its goal settings, from the tracker's settings: Jira's default project.
    goal_defaults: Callable[[dict[str, Any] | None], dict[str, str]] = lambda site: {}
    # Whether a goal with these settings takes the issues assigned to the meta-harness's account in the
    # tracker (`Tracker.list_assigned`): such a goal has issues to take in with no label and none picked.
    takes_assigned: Callable[[dict[str, Any]], bool] = lambda settings: False
    # Whether the deployment's sign-in names an account made for Muxxy, from its settings alone, as a service account's
    # email does: what a process that has made no check of the sign-in goes by (trackers/accounts.py posts_as_person).
    made_for_muxxy: Callable[[], bool] = lambda: False
    # Builds the adapter.
    build: Callable[[], "Tracker"] | None = None
    # Whether the planner tells the tracker how an issue's task is going (comments, status, the pull request's
    # link). False for a tracker that shows all that by itself, as GitHub does for an issue its pull request names.
    writes_progress: bool = False
    # Whether an issue's repo comes from its goal and not from the issue: the tracker keeps issues in projects, so
    # the goal's repos, the issue's own text or Muxxy settle where its work is done (planner/issue_repo.py). False
    # for a tracker whose issues are each in a repo, as GitHub's are: such an issue's work is done in that repo,
    # and the label watch takes it in there (planner/label_watch.py).
    repo_from_goal: bool = False
