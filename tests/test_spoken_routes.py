# Created by Muxxy in run t-dfd6e82693cf:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""Every route a person can call has words or a reason, and the words follow the rules in `spoken.py`.

The lists in `tests/spoken_waiting/` name the routes that have no words yet. A list only shrinks: a route on it
that now has words fails, so its line comes off in the same change.

A closed GET of the planner or the task service also says what answers in its place, or why nothing can
(`spoken.Unspoken`). `NOT_MOVED` names the ones that do not yet, and it only shrinks too.
"""

from __future__ import annotations

import functools
import re
from collections import defaultdict
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import get_args

import pytest
from fastapi import Depends, FastAPI
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from pydantic import BaseModel

from meta_harness import spoken
from meta_harness.edge.app import create_app as edge_app
from meta_harness.events.service import create_app as events_app
from meta_harness.planner import things
from meta_harness.planner.service import create_app as planner_app
from meta_harness.scheduler.service import create_app as scheduler_app
from meta_harness.tasks.service import create_app as tasks_app

WAITING = Path(__file__).parent / "spoken_waiting"
PLANNER_SERVICE, PLANNER_PARTS = "planner_service", "planner_parts"
OTHERS = "tasks_and_others"
# The planner's own routes have no list: the route test checks them directly.
LISTS = (PLANNER_PARTS,)

# The modules `docs/specs/voice-routes-planner-parts.md` and `voice-routes-planner-admin.md` name. Every other
# planner module, and `costs/by_hand.py`, is in the planner's own list.
PARTS_MODULES = frozenset(
    f"meta_harness.planner.{name}"
    for name in (
        "acts_as_api aside_api base_fix budget_api cancel_issues close_removed enrich fix_issue goal_changes "
        "goal_cleanup issue_finder narratives needs next_steps overview plan_api ready_api restart_checks_api "
        "sizing_api spec_draft spec_files specs undo_split unstick_api watch"
    ).split()
)
ADMIN_MODULES = frozenset(
    [
        *(
            f"meta_harness.planner.{name}"
            for name in (
                "conditions github_api health_api invite_email lessons_api outside_api public_pages reach repo_health "
                "speech_api sysadmin user_keys_api users"
            ).split()
        ),
        *(f"meta_harness.costs.{name}" for name in ("api", "compare", "restart", "scale")),
        # Added with `include_router`, which `spoken.api_routes` reads.
        "meta_harness.config.api",
        "meta_harness.planner.pickup_api",
    ]
)

# The services whose closed GETs say what answers in their place.
ANSWERED_IN_PLACE = ("planner", "tasks")
# The closed GETs that do not say it yet, each after its service's name. This list only shrinks: a GET closed from
# now on gives `answered_by` or `never`, and one that gains either, or is closed no more, comes off.
NOT_MOVED = {
    "planner GET /health",
    "planner GET /v1/admin/pages",
    "planner GET /v1/admin/users/{email}/trust",
    "planner GET /v1/conditions",
    "planner GET /v1/conditions/everywhere",
    "planner GET /v1/config/catalog",
    "planner GET /v1/config/{kind}",
    "planner GET /v1/config/{kind}/versions",
    "planner GET /v1/goals/types",
    "planner GET /v1/goals/{goal_id}/change",
    "planner GET /v1/goals/{goal_id}/plan/versions/{version}",
    "planner GET /v1/goals/{goal_id}/spec",
    "planner GET /v1/labels",
    "planner GET /v1/me/connections",
    "planner GET /v1/me/defaults",
    "planner GET /v1/me/notices",
    "planner GET /v1/me/talk",
    "planner GET /v1/me/talk/log",
    "planner GET /v1/pages/{name}",
    "planner GET /v1/payer",
    "planner GET /v1/pulls/{task_id}/attempts",
    "planner GET /v1/pulls/{task_id}/checks",
    "planner GET /v1/pulls/{task_id}/diff",
    "planner GET /v1/repos/{owner}/{name}/checks",
    "planner GET /v1/repos/{owner}/{name}/issues",
    "planner GET /v1/repos/{owner}/{name}/spec-files/text",
    "planner GET /v1/spoken",
    "planner GET /v1/sysadmin/health-switch",
    "planner GET /v1/sysadmin/self-healing",
    "planner GET /v1/trackers/{scheme}/choices/{setting}",
    "planner GET /v1/trust/changes/{task_id}",
    "tasks GET /health",
    "tasks GET /v1/performance/series",
    "tasks GET /v1/spoken",
    "tasks GET /v1/tasks",
    "tasks GET /v1/tasks/{task_id}/seed",
    "tasks GET /v1/tasks/{task_id}/workflow-change",
}

Route = tuple[str, APIRoute]  # the service's name and the route


class _NoEvents:
    def emit(self, event_type: str, payload: dict | None = None, **fields: object) -> str:
        return "e"


class _NoTasks:
    """A task client that is never called: the planner adds the routes that need one only when it has one."""


@functools.cache
def apps() -> dict[str, FastAPI]:
    """Each service's app, built as its own tests build it."""
    return {
        "planner": planner_app(
            _NoEvents(), None, _NoTasks(), operator_keys={"op-key": "dave"}, service_keys={}, sweep_seconds=0
        ),  # type: ignore[arg-type]
        "tasks": tasks_app(_NoEvents(), caller_keys={"key": "ops"}, service_keys={}),  # type: ignore[arg-type]
        "scheduler": scheduler_app(None, interval=0, operator_keys={"op-key": "op@example.com"}, service_keys={}),  # type: ignore[arg-type]
        "events": events_app(service_keys={"tasks": "key"}),
        "edge": edge_app(),
    }


def api_routes(app: FastAPI) -> list[APIRoute]:
    return spoken.api_routes(app)


def methods(route: APIRoute) -> list[str]:
    return sorted((route.methods or set()) - {"HEAD", "OPTIONS"})


def lines(route: APIRoute) -> list[str]:
    """The `METHOD path` line of each method of a route."""
    return [f"{method} {route.path}" for method in methods(route)]


def entry_of(route: APIRoute) -> spoken.Spoken | spoken.Unspoken | None:
    found = (route.openapi_extra or {}).get(spoken.KEY)
    return found if isinstance(found, spoken.Spoken | spoken.Unspoken) else None


def group_of(service: str, route: APIRoute) -> str:
    """The waiting list a route belongs to, by the module that defines it."""
    if service != "planner":
        return OTHERS
    module = route.endpoint.__module__
    if module in PARTS_MODULES:
        return PLANNER_PARTS
    return PLANNER_SERVICE


def waiting(name: str) -> set[str]:
    """One list's lines. A missing list is empty."""
    path = WAITING / f"{name}.txt"
    if not path.exists():
        return set()
    return {line.strip() for line in path.read_text().splitlines() if line.strip()}


def every_route() -> list[Route]:
    return [(service, one) for service, app in apps().items() for one in api_routes(app)]


def unwritten(found: Iterable[Route], lists: Callable[[str], set[str]] = waiting) -> list[str]:
    """Routes a person can call with no entry that are on no waiting list."""
    out = []
    for service, route in found:
        if not spoken.callable(route) or entry_of(route) is not None:
            continue
        out += [one for one in lines(route) if one not in lists(group_of(service, route))]
    return sorted(out)


def stale(found: Iterable[Route], lists: Callable[[str], set[str]] = waiting) -> list[str]:
    """Routes on a waiting list that now have words or a reason."""
    out = []
    for service, route in found:
        if entry_of(route) is not None:
            out += [one for one in lines(route) if one in lists(group_of(service, route))]
    return sorted(out)


def spoken_routes(found: Iterable[Route]) -> list[tuple[str, APIRoute, spoken.Spoken]]:
    return [(service, one, entry) for service, one in found if isinstance(entry := entry_of(one), spoken.Spoken)]


def bad_entries(found: Iterable[Route]) -> list[str]:
    """Each break of the phrase rules, with the route it is on."""
    out = []
    for _, route, entry in spoken_routes(found):
        data = {"says": entry.says, "phrases": list(entry.phrases)}
        out += [f"{one} {problem}" for one in lines(route) for problem in spoken.problems(data)]
    return out


def shared_phrases(found: Iterable[Route]) -> list[str]:
    """Each phrase that more than one entry holds, across services."""
    holders: dict[str, set[str]] = defaultdict(set)
    for service, route, entry in spoken_routes(found):
        for phrase in entry.phrases:
            holders[" ".join(phrase.casefold().split())].update(f"{service} {one}" for one in lines(route))
    return sorted(f"{phrase!r}: {', '.join(sorted(who))}" for phrase, who in holders.items() if len(who) > 1)


def unanswered(found: Iterable[Route]) -> set[str]:
    """The closed GETs of the planner and the task service, among those a person can call, that say neither what
    answers in their place nor why nothing can. Each is its service's name and its line."""
    return {
        f"{service} {line}"
        for service, route in found
        if service in ANSWERED_IN_PLACE and spoken.callable(route)
        if isinstance(entry := entry_of(route), spoken.Unspoken) and not entry.answered_by and entry.never is None
        for line in lines(route)
        if line.startswith("GET ")
    }


def unknown_answers(found: Iterable[Route]) -> list[str]:
    """Each closed route whose `answered_by` names no kind in `things.ROWS` and no route open to voice."""
    found = list(found)
    known = {*things.ROWS, *(line for _, route, _ in spoken_routes(found) for line in lines(route))}
    return sorted(
        f"{service} {line}: {entry.answered_by}"
        for service, route in found
        if isinstance(entry := entry_of(route), spoken.Unspoken) and entry.answered_by
        if entry.answered_by not in known
        for line in lines(route)
    )


def path_names(route: APIRoute) -> list[str]:
    return re.findall(r"\{(\w+)(?::\w+)?\}", route.path)


def known_names(route: APIRoute) -> set[str]:
    """What a route reads by name: its path and query parameters, body parameters and body fields."""
    names = {one.name for one in route.dependant.path_params + route.dependant.query_params}
    for one in route.dependant.body_params:
        names.add(one.name)
        model = getattr(one, "type_", None) or one.field_info.annotation
        for each in get_args(model) or (model,):
            if isinstance(each, type) and issubclass(each, BaseModel):
                names.update(each.model_fields)
    return names


# The input kind that fills each path parameter, by the parameter's name. `owner` and `name` come together from one
# `repo` input.
FILLERS = {
    "goal_id": "goal",
    "task_id": "task",
    "signature": "words",
    "round_no": "number",
    "finding": "number",
    "email": "words",
    "scheme": "choice",
}


def input_mismatches(found: Iterable[Route]) -> list[str]:
    """Inputs that name nothing the route reads, and path parameters no input of the right kind fills."""
    out = []
    for _, route, entry in spoken_routes(found):
        where = ", ".join(lines(route))
        known = known_names(route) | set(path_names(route))
        if {"owner", "name"} <= set(path_names(route)):
            known.add("repo")
        for name in entry.takes:
            if name.split(".")[0] not in known:
                out.append(f"{where}: the input {name!r} is not something the route reads")
        for param in path_names(route):
            if param in ("owner", "name"):
                filled = "repo" in entry.takes and entry.takes["repo"].kind == "repo"
            else:
                filled = param in FILLERS and param in entry.takes and entry.takes[param].kind == FILLERS[param]
            if not filled:
                out.append(f"{where}: the path parameter {param!r} has no input")
    return out


def test_every_callable_route_has_words_or_waits() -> None:
    assert unwritten(every_route()) == [], "Give each route Spoken or Unspoken, or add it to its waiting list."


def test_a_waiting_route_has_no_words() -> None:
    assert stale(every_route()) == [], "Take each route with words off its waiting list."


def test_the_waiting_lists_name_real_routes() -> None:
    real = {
        name: {one for service, r in every_route() if group_of(service, r) == name for one in lines(r)}
        for name in LISTS
    }
    assert {name: sorted(waiting(name) - real[name]) for name in LISTS} == {name: [] for name in LISTS}


@pytest.mark.parametrize(
    "line", ["POST /v1/goals/similar", "POST /v1/goals/similar/answer", "GET /v1/goals/similar/shown"]
)
def test_the_similar_goals_routes_are_gone_and_no_one_can_ask_for_one(line: str) -> None:
    client = TestClient(apps()["planner"])
    method, path = line.split()
    assert client.request(method, path, headers={"Authorization": "Bearer op-key"}).status_code in (404, 405)
    assert line not in {each for _, route in every_route() for each in lines(route)}
    assert line not in {entry["id"] for entry in client.get("/v1/spoken").json()["entries"]}


def test_every_entry_follows_the_phrase_rules() -> None:
    assert bad_entries(every_route()) == []


def test_no_two_entries_share_a_phrase() -> None:
    assert shared_phrases(every_route()) == []


def test_every_input_names_what_the_route_reads() -> None:
    assert input_mismatches(every_route()) == []


def test_a_closed_get_says_what_answers_in_its_place_or_is_still_to_move() -> None:
    found = unanswered(every_route())
    added = sorted(found - NOT_MOVED)
    assert not added, f"Give each `answered_by` or `never` (spoken.Unspoken): {added}"
    assert not sorted(NOT_MOVED - found), "Take what has moved, or is closed no more, out of NOT_MOVED."


def test_what_answers_in_a_closed_routes_place_is_real() -> None:
    assert unknown_answers(every_route()) == [], "Name a kind in things.ROWS, or a Spoken route as `GET /v1/goals`."


# The rules, proved both ways on small apps.


class _Body(BaseModel):
    note: str


def _service(*entries: tuple[str, str, spoken.Spoken | spoken.Unspoken | None], only: bool = False) -> list[Route]:
    """One app with a route per `(method, path, entry)`, as `(service, route)` pairs."""
    app = FastAPI()

    def service_only() -> None:
        return None

    for index, (method, path, entry) in enumerate(entries):

        def endpoint(body: _Body, goal_id: str = "", task_id: str = "") -> dict:
            return {}

        endpoint.__name__ = f"route_{index}"
        extra = spoken.route(entry) if entry is not None else None
        deps = [Depends(service_only)] if only else []
        app.add_api_route(path, endpoint, methods=[method], openapi_extra=extra, dependencies=deps)
    return [("planner", one) for one in api_routes(app)]


def _words(*phrases: str, says: str = "Does it.", **more: object) -> spoken.Spoken:
    return spoken.Spoken(says, phrases or ("one a", "two b", "three c"), **more)  # type: ignore[arg-type]


NO_LIST: Callable[[str], set[str]] = lambda name: set()  # noqa: E731
ALL_WAIT: Callable[[str], set[str]] = lambda name: {"GET /v1/a"}  # noqa: E731


def test_a_route_with_no_words_fails() -> None:
    assert unwritten(_service(("GET", "/v1/a", None)), NO_LIST) == ["GET /v1/a"]


def test_a_route_with_no_words_on_its_list_passes() -> None:
    assert unwritten(_service(("GET", "/v1/a", None)), ALL_WAIT) == []


def test_a_route_with_words_or_a_reason_needs_no_list() -> None:
    found = _service(("GET", "/v1/a", _words()), ("GET", "/v1/b", spoken.Unspoken("Nobody says it.")))
    assert unwritten(found, NO_LIST) == []


def test_a_service_only_route_needs_no_words() -> None:
    assert unwritten(_service(("GET", "/v1/a", None), only=True), NO_LIST) == []


def test_a_waiting_route_with_words_fails() -> None:
    assert stale(_service(("GET", "/v1/a", _words())), ALL_WAIT) == ["GET /v1/a"]
    assert stale(_service(("GET", "/v1/a", spoken.Unspoken("Nobody says it."))), ALL_WAIT) == ["GET /v1/a"]


def test_a_waiting_route_with_no_words_passes() -> None:
    assert stale(_service(("GET", "/v1/a", None)), ALL_WAIT) == []


SHOWN = "A page shows it."


@pytest.mark.parametrize(
    ("method", "entry", "fails"),
    [
        ("GET", spoken.Unspoken(SHOWN), True),
        ("GET", spoken.Unspoken(SHOWN, answered_by="parcel"), False),
        *(("GET", spoken.Unspoken(SHOWN, never=why), False) for why in spoken.Never),
        ("GET", _words(), False),
        ("POST", spoken.Unspoken(SHOWN), False),
    ],
)
def test_a_closed_get_with_neither_field_fails(
    method: str, entry: spoken.Spoken | spoken.Unspoken, fails: bool
) -> None:
    assert unanswered(_service((method, "/v1/a", entry))) == ({"planner GET /v1/a"} if fails else set())


def test_only_a_closed_get_a_person_can_ask_the_planner_or_the_task_service_for_needs_a_field() -> None:
    closed = ("GET", "/v1/a", spoken.Unspoken(SHOWN))
    assert unanswered(_service(closed, only=True)) == set()
    [(_, route)] = _service(closed)
    assert unanswered((service, route) for service in apps()) == {"planner GET /v1/a", "tasks GET /v1/a"}


@pytest.mark.parametrize(
    ("answered_by", "fails"),
    [
        ("parcel", False),
        ("GET /v1/open/{goal_id}", False),
        ("letter", True),
        ("/v1/open/{goal_id}", True),
        ("GET /v1/closed", True),
    ],
)
def test_an_answer_that_is_no_kind_and_no_spoken_route_fails(
    monkeypatch: pytest.MonkeyPatch, answered_by: str, fails: bool
) -> None:
    async def none(source: things.Source, *, goal: str, task: str, which: str, most: int) -> list[things.Thing]:
        return []

    monkeypatch.setitem(things.ROWS, "parcel", things.Row("parcel", ("parcel",), none))
    found = _service(
        ("GET", "/v1/open/{goal_id}", _words()),
        ("GET", "/v1/closed", spoken.Unspoken(SHOWN)),
        ("GET", "/v1/a", spoken.Unspoken(SHOWN, answered_by=answered_by)),
    )
    assert unknown_answers(found) == ([f"planner GET /v1/a: {answered_by}"] if fails else [])


@pytest.mark.parametrize(
    "phrases",
    [
        ("one", "two"),
        ("a", "b", "c", "d", "e", "f", "g"),
        ("one", "two", "x" * 81),
        ("one", "two", "open g-0123456789ab"),
        ("one", "two", "open /v1/goals"),
        ("one", "two", "see http docs"),
        ("one", "two", "fix/thing"),
    ],
)
def test_an_entry_that_breaks_a_phrase_rule_fails(phrases: tuple[str, ...]) -> None:
    assert bad_entries(_service(("GET", "/v1/a", _words(*phrases)))) != []


def test_an_empty_says_fails() -> None:
    assert bad_entries(_service(("GET", "/v1/a", _words(says=" ")))) != []


def test_an_entry_that_follows_the_rules_passes() -> None:
    assert bad_entries(_service(("GET", "/v1/a", _words("pause {goal}", "hold {goal}", "stop {goal}")))) == []


def test_two_entries_sharing_a_phrase_fail() -> None:
    found = _service(("GET", "/v1/a", _words("same", "a1", "a2")), ("GET", "/v1/b", _words("Same ", "b1", "b2")))
    assert len(shared_phrases(found)) == 1


def test_entries_with_different_phrases_pass() -> None:
    found = _service(("GET", "/v1/a", _words("a0", "a1", "a2")), ("GET", "/v1/b", _words("b0", "b1", "b2")))
    assert shared_phrases(found) == []


def test_an_input_the_route_does_not_read_fails() -> None:
    found = _service(
        ("POST", "/v1/goals/{goal_id}/x", _words(takes={"goal_id": spoken.Input.goal(), "nope": spoken.Input.words()}))
    )
    assert len(input_mismatches(found)) == 1


def test_a_path_parameter_for_a_goal_or_task_with_no_input_fails() -> None:
    found = _service(("POST", "/v1/goals/{goal_id}/tasks/{task_id}", _words(takes={"goal_id": spoken.Input.goal()})))
    assert input_mismatches(found) == [
        "POST /v1/goals/{goal_id}/tasks/{task_id}: the path parameter 'task_id' has no input"
    ]


def test_inputs_that_name_path_parameters_and_body_fields_pass() -> None:
    takes = {"goal_id": spoken.Input.goal(), "note": spoken.Input.words(), "body.note": spoken.Input.words()}
    assert input_mismatches(_service(("POST", "/v1/goals/{goal_id}/x", _words(takes=takes)))) == []


def test_a_repo_input_covers_owner_and_name_in_the_path() -> None:
    found = _service(("GET", "/v1/repos/{owner}/{name}/x", _words(takes={"repo": spoken.Input.repo()})))
    assert input_mismatches(found) == []


def test_a_repo_input_on_a_route_without_owner_and_name_fails() -> None:
    found = _service(("GET", "/v1/repos/{owner}/x", _words(takes={"repo": spoken.Input.repo()})))
    assert len(input_mismatches(found)) == 1


def test_a_path_parameter_no_input_fills_fails() -> None:
    found = _service(("GET", "/v1/things/{thing_id}", _words(takes={"note": spoken.Input.words()})))
    assert input_mismatches(found) == ["GET /v1/things/{thing_id}: the path parameter 'thing_id' has no input"]


@pytest.mark.parametrize(
    ("path", "takes"),
    [
        ("/v1/health/{signature}/x", {"signature": spoken.Input.words()}),
        (
            "/v1/rounds/{round_no}/findings/{finding}",
            {"round_no": spoken.Input.number(), "finding": spoken.Input.number()},
        ),
        ("/v1/users/{email}/x", {"email": spoken.Input.words()}),
    ],
)
def test_a_parameter_filled_by_an_input_of_its_kind_passes(path: str, takes: dict[str, spoken.Input]) -> None:
    assert input_mismatches(_service(("POST", path, _words(takes=takes)))) == []


@pytest.mark.parametrize(
    ("path", "takes"),
    [
        ("/v1/health/{signature}/x", {"signature": spoken.Input.number()}),
        ("/v1/rounds/{round_no}", {"round_no": spoken.Input.words()}),
        ("/v1/repos/{owner}/{name}/x", {"repo": spoken.Input.words()}),
        ("/v1/goals/{goal_id}/x", {"goal_id": spoken.Input.words()}),
    ],
)
def test_a_parameter_filled_by_an_input_of_another_kind_fails(path: str, takes: dict[str, spoken.Input]) -> None:
    assert len(input_mismatches(_service(("POST", path, _words(takes=takes))))) >= 1


def test_a_route_included_with_words_is_read() -> None:
    from fastapi import APIRouter

    router = APIRouter()
    router.add_api_route("/v1/inc", lambda: {}, methods=["GET"], openapi_extra=spoken.route(_words()))
    app = FastAPI()
    app.include_router(router)
    assert [line for one in api_routes(app) for line in lines(one)] == ["GET /v1/inc"]
    assert len(spoken_routes(("planner", one) for one in api_routes(app))) == 1
