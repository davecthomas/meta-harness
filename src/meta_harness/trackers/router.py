"""The trackers the meta-harness is connected to, as one tracker: each call goes to the adapter of the tracker
the repo's issues live in, or the one the ref names."""

from collections.abc import Callable, Sequence
from typing import cast

from meta_harness.trackers import registry
from meta_harness.trackers.base import (
    DONE,
    Account,
    Issue,
    Login,
    MakesEpics,
    Pickup,
    Ready,
    Source,
    Tracker,
    TrackerSettingError,
    scheme_of,
)
from meta_harness.trackers.own import SCHEME as OWN


def _under(parent: str | None) -> dict[str, str]:
    """The parent to pass on to an adapter's create_issue: none at all when there is none, so an adapter that
    takes no parent is called as before."""
    return {"parent": parent} if parent else {}


class WithOwn:
    """A goal's tracker together with the meta-harness's own (trackers/own.py), as one tracker.

    A goal's issues are its tracker's, and may also include tasks its plan added that are kept in the
    meta-harness. Every call that names an issue goes to the tracker its ref names, so the planner reads,
    closes and tells either kind the same way. A call that names no issue goes to the goal's tracker, and
    listing by label adds the own issues carrying it.
    """

    # The own tracker's issues are told how their tasks go, whatever the goal's tracker asks for itself.
    writes_progress = True

    def __init__(self, primary: Tracker, own: Tracker, whose: Callable[[str], Tracker] | None = None) -> None:
        """whose: the tracker of any issue by its ref, for one in neither tracker, which a task may still wait on."""
        self.primary, self.own, self.whose = primary, own, whose
        self.scheme = primary.scheme

    def _of(self, ref: str) -> Tracker:
        return self.own if scheme_of(ref) == self.own.scheme else self.primary

    def bound(self, source: Source) -> "WithOwn":
        return WithOwn(self.primary.bound(source), self.own.bound(source), self.whose)

    async def list_open(self, repo: str, label: str | None) -> list[Issue]:
        found = await self.primary.list_open(repo, label)
        # Only by label: with none, the question is what the goal's tracker has to pick from.
        return found if label is None else found + await self.own.list_open(repo, label)

    async def list_labeled(self, label: str, repos: Sequence[str]) -> list[Issue]:
        return [*await self.primary.list_labeled(label, repos), *await self.own.list_labeled(label, repos)]

    async def list_assigned(self, repo: str) -> list[Issue]:
        return await self.primary.list_assigned(repo)

    async def read(self, ref: str) -> Issue:
        # Reading alone reaches a third tracker: a task waits for an issue there until it is closed (sweep._is_open).
        elsewhere = self.whose is not None and scheme_of(ref) not in (self.scheme, self.own.scheme)
        return await (self.whose(ref) if self.whose and elsewhere else self._of(ref)).read(ref)

    async def ensure_label(self, repo: str, label: str) -> None:
        await self.primary.ensure_label(repo, label)

    async def label_ready(self, repo: str, label: str) -> bool:
        return await self.primary.label_ready(repo, label)

    async def has_comment(self, ref: str, marker: str) -> bool:
        return await self._of(ref).has_comment(ref, marker)

    async def create_issue(
        self, repo: str, title: str, body: str, labels: list[str], parent: str | None = None
    ) -> Issue:
        return await self.primary.create_issue(repo, title, body, labels, **_under(parent))

    async def create_epic(self, repo: str, title: str, body: str, labels: list[str]) -> Issue:
        return await cast(MakesEpics, self.primary).create_epic(repo, title, body, labels)

    def _told(self, ref: str) -> Tracker | None:
        """The tracker to tell of the issue's progress; None for one that shows it by itself."""
        tracker = self._of(ref)
        return tracker if getattr(tracker, "writes_progress", False) else None

    def tells_progress(self, ref: str) -> bool:
        """Whether a progress comment or status on the issue reaches its tracker, or is skipped."""
        return self._told(ref) is not None

    def tells_status(self, ref: str, status: str) -> bool:
        """Whether a status change on the issue reaches its tracker, or is skipped. Closing an issue (done) is a\n        decision on the issue, not its progress: it goes to the issue's tracker, GitHub included."""
        return status == DONE or self.tells_progress(ref)

    async def comment(self, ref: str, body: str, progress: bool = True) -> str:
        """Comments on the issue. A progress comment (the default) is skipped, and returns "", for a tracker
        that shows progress by itself; with progress=False the comment is posted whatever the tracker."""
        tracker = self._of(ref) if not progress else self._told(ref)
        return await tracker.comment(ref, body) if tracker else ""

    async def post(self, ref: str, body: str, progress: bool = True) -> bool:
        """Like comment, but returns whether the comment was sent: False for a skipped one. A return value of
        comment cannot say, as the own tracker has no link to give."""
        if progress and not self.tells_progress(ref):
            return False
        await self.comment(ref, body, progress)
        return True

    async def mark(self, ref: str) -> None:
        await self._of(ref).mark(ref)

    async def add_label(self, ref: str, label: str) -> None:
        # The issue's own labels, not its progress: changed whatever the tracker shows by itself.
        await self._of(ref).add_label(ref, label)

    async def remove_label(self, ref: str, label: str) -> None:
        await self._of(ref).remove_label(ref, label)

    async def rewrite(self, ref: str, title: str, body: str) -> None:
        # The issue's own content, not its progress: written whatever the tracker shows by itself.
        await self._of(ref).rewrite(ref, title, body)

    async def set_status(self, ref: str, status: str) -> str:
        tracker = self._of(ref) if self.tells_status(ref, status) else None
        return await tracker.set_status(ref, status) if tracker else ""

    async def ready_status(self) -> Pickup:
        return await self.primary.ready_status()

    async def make_ready(self, ref: str) -> Ready:
        # What lets a goal take the issue in, not its progress: made whatever the tracker shows by itself.
        return await self._of(ref).make_ready(ref)

    async def close_unplanned(self, ref: str) -> bool:
        # The operator's own decision on the issue, not its progress: made whatever the tracker shows by itself.
        return await self._of(ref).close_unplanned(ref)

    async def link_pull_request(self, ref: str, pr_url: str, title: str) -> None:
        tracker = self._told(ref)
        if tracker:
            await tracker.link_pull_request(ref, pr_url, title)

    async def link_branch(self, ref: str, url: str, branch: str) -> None:
        tracker = self._told(ref)
        if tracker:
            await tracker.link_branch(ref, url, branch)

    async def add_section(self, ref: str, heading: str, text: str) -> None:
        # The issue's own content, not its progress: written whatever the tracker shows by itself.
        await self._of(ref).add_section(ref, heading, text)

    async def assignee(self, ref: str) -> str:
        return await self._of(ref).assignee(ref)

    async def assign(self, ref: str, person: str) -> bool:
        # Who the issue is assigned to, not its progress: set whatever the tracker shows by itself.
        return await self._of(ref).assign(ref, person)

    def repo_of(self, ref: str) -> str:
        return self._of(ref).repo_of(ref)

    def url(self, ref: str) -> str | None:
        return self._of(ref).url(ref)

    async def account(self) -> Account | None:
        # The goal's tracker's: the own tracker has no sign-in.
        return await self.primary.account()

    async def login(self) -> Login:
        return await self.primary.login()

    def __getattr__(self, name: str):
        # What only the goal's tracker has, such as an adapter's `choices`.
        return getattr(self.primary, name)


class Trackers:
    """Routes a call by ref (which tracker's issue is this?), by goal (a goal uses one tracker), or, with
    neither, to the default tracker."""

    scheme = ""

    def __init__(self, adapters: list[Tracker], default: Callable[[], str] = registry.default) -> None:
        self.adapters = {adapter.scheme: adapter for adapter in adapters}
        self.default = default

    def adapter(self, scheme: str) -> Tracker | None:
        return self.adapters.get(scheme)

    def named(self, scheme: str, what: str = "") -> Tracker:
        """The adapter of a tracker by name.

        Raises:
            TrackerError: The meta-harness has no such tracker.
        """
        adapter = self.adapters.get(scheme)
        if adapter is None:
            supported = ", ".join(sorted(self.adapters)) or "none"
            raise TrackerSettingError(
                f"{what or 'this'} names the tracker {scheme or '(none)'!r}, which Muxxy does not "
                f"support (supported: {supported}). Choose one of those under Configuration, Issue trackers, "
                "or for the goal.",
                fix_at="config:trackers",
            )
        return adapter

    def for_goal(self, goal: dict) -> Tracker:
        """The goal's tracker: the one it was created with, GitHub for a goal from before goals named one."""
        adapter = self.named(goal.get("tracker") or "github", f"goal {goal.get('id', '')}".strip())
        source = Source(tuple(goal.get("repos") or ()), dict(goal.get("tracker_settings") or {}))
        own = self.adapters.get(OWN)
        if own is None or adapter.scheme == OWN:
            return adapter.bound(source)
        # A tracked goal may still hold tasks its plan kept in the meta-harness.
        return WithOwn(adapter.bound(source), own.bound(source), self.for_ref)

    def for_repo(self, repo: str) -> Tracker:
        """With no goal to say, a repo's issues are read from the default tracker, bound to the repo and to what a
        new goal on that tracker starts with (for Jira, the site's default project), so work filed for no goal,
        such as a security alert, lands where a new goal's would."""
        scheme = self.default()
        adapter = self.named(scheme, "the default")
        if not hasattr(adapter, "bound"):
            return adapter
        spec = registry.spec(scheme)
        settings = spec.goal_defaults(registry.settings(scheme)) if spec else {}
        return adapter.bound(Source((repo,), dict(settings)))

    def for_ref(self, ref: str) -> Tracker:
        return self.named(scheme_of(ref), ref)

    async def list_open(self, repo: str, label: str | None) -> list[Issue]:
        return await self.for_repo(repo).list_open(repo, label)

    async def list_labeled(self, label: str, repos: Sequence[str]) -> list[Issue]:
        return await self.named(self.default(), "the default").list_labeled(label, repos)

    async def list_assigned(self, repo: str) -> list[Issue]:
        return await self.for_repo(repo).list_assigned(repo)

    async def read(self, ref: str) -> Issue:
        return await self.for_ref(ref).read(ref)

    async def ensure_label(self, repo: str, label: str) -> None:
        await self.for_repo(repo).ensure_label(repo, label)

    async def label_ready(self, repo: str, label: str) -> bool:
        return await self.for_repo(repo).label_ready(repo, label)

    async def has_comment(self, ref: str, marker: str) -> bool:
        return await self.for_ref(ref).has_comment(ref, marker)

    async def create_issue(
        self, repo: str, title: str, body: str, labels: list[str], parent: str | None = None
    ) -> Issue:
        return await self.for_repo(repo).create_issue(repo, title, body, labels, **_under(parent))

    async def create_epic(self, repo: str, title: str, body: str, labels: list[str]) -> Issue:
        return await cast(MakesEpics, self.for_repo(repo)).create_epic(repo, title, body, labels)

    async def comment(self, ref: str, body: str) -> str:
        return await self.for_ref(ref).comment(ref, body)

    async def mark(self, ref: str) -> None:
        await self.for_ref(ref).mark(ref)

    async def add_label(self, ref: str, label: str) -> None:
        await self.for_ref(ref).add_label(ref, label)

    async def remove_label(self, ref: str, label: str) -> None:
        await self.for_ref(ref).remove_label(ref, label)

    async def rewrite(self, ref: str, title: str, body: str) -> None:
        await self.for_ref(ref).rewrite(ref, title, body)

    async def set_status(self, ref: str, status: str) -> str:
        return await self.for_ref(ref).set_status(ref, status)

    async def ready_status(self) -> Pickup:
        return await self.named(self.default(), "the default").ready_status()

    async def make_ready(self, ref: str) -> Ready:
        return await self.for_ref(ref).make_ready(ref)

    async def close_unplanned(self, ref: str) -> bool:
        return await self.for_ref(ref).close_unplanned(ref)

    async def link_pull_request(self, ref: str, pr_url: str, title: str) -> None:
        await self.for_ref(ref).link_pull_request(ref, pr_url, title)

    async def link_branch(self, ref: str, url: str, branch: str) -> None:
        await self.for_ref(ref).link_branch(ref, url, branch)

    async def add_section(self, ref: str, heading: str, text: str) -> None:
        await self.for_ref(ref).add_section(ref, heading, text)

    async def assignee(self, ref: str) -> str:
        return await self.for_ref(ref).assignee(ref)

    async def assign(self, ref: str, person: str) -> bool:
        return await self.for_ref(ref).assign(ref, person)

    def repo_of(self, ref: str) -> str:
        return self.for_ref(ref).repo_of(ref)

    def url(self, ref: str) -> str | None:
        adapter = self.adapters.get(scheme_of(ref))
        return adapter.url(ref) if adapter else None
