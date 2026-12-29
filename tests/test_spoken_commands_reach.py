# Created by Muxxy in run t-2bd57e11ee61:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""Every command Muxxy can run by voice has a spoken route or a page (docs/specs/voice-run-retired.md).

The console's `spoken` (features/speech/spoken.ts) keeps the commands a person can have Muxxy run by saying so. Before
the `run` tool goes, `find` with `ask`, `do` and `open` must reach each of them: the route its send calls has a spoken
entry, or the page it opens is in the pages frame the console sends (features/speech/pages.ts). This test reads the
console's command list from source, applies `spoken`'s filter itself so it still works once the console drops
`spoken`, and checks the planner's talk catalog holds an entry, with phrases, for each route or page.

A command that has neither a route nor a page is on `WAITING` with the reason. That list only shrinks: a command on
it that now reaches a route or a page fails, so its line comes off in the same change.
"""

from __future__ import annotations

import asyncio
import functools
import re
from dataclasses import dataclass
from pathlib import Path

import pytest
from test_spoken_routes import apps

from meta_harness import ai, spoken
from meta_harness.planner import talk_actions, talk_catalog

pytestmark = pytest.mark.console_source

ROOT = Path(__file__).resolve().parents[1]
CONSOLE = ROOT / "console" / "src"
FEATURES = CONSOLE / "features"

# What `spoken` in features/speech/spoken.ts lets a person say: the goal, the task, an amount, words.
SAYABLE = frozenset({"goal", "task", "amount", "words"})

# Commands that have neither a spoken route nor a page in the pages frame today, each with what it runs.
# The goal that wrote this test adds no words and no pages, so the operator decides what each one gets.
WAITING: dict[str, str] = {
    "goals.change_page": "opens /goals/:goal/change, which is in no pages frame entry",
    "goals.issues": "opens /goals/:goal?do=issues, which is in no pages frame entry",
    "goals.plan": "opens /goals/:goal/plan, which is in no pages frame entry",
    "pages.issue-trackers": "opens /config?kind=trackers, which is in no pages frame entry",
    "pages.repositories": "opens /config?kind=repos, which is in no pages frame entry",
    "pages.settings": "opens /settings, which is in no pages frame entry",
    "pages.stuck-follow-ups": "opens /trackers/stuck-follow-ups, which is in no pages frame entry",
    "scale.raise_limit": "sends POST /v1/costs/scale/servers, which has no spoken entry",
    "scale.set_limit": "sends POST /v1/costs/scale/servers, which has no spoken entry",
}

# Commands written as a copy of another with a new id (`{ ...close_removed, id: ... }`): they take what it takes.
COPIES = frozenset({"goals.step_done"})


# A small reader of the console's TypeScript: enough to find calls, objects and literals in the command files.


def _mask(text: str) -> str:
    """One letter for each character: `c` for code, `s` for a string or template text, `m` for a comment."""
    out: list[str] = []
    stack: list[int] = []  # the brace depth inside each open `${`
    in_template = False
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if in_template:
            if ch == "\\":
                out.append("ss")
                i += 2
            elif ch == "`":
                in_template = False
                out.append("s")
                i += 1
            elif text.startswith("${", i):
                in_template = False
                stack.append(0)
                out.append("ss")
                i += 2
            else:
                out.append("s")
                i += 1
            continue
        if text.startswith("//", i):
            end = text.find("\n", i)
            end = n if end < 0 else end
            out.append("m" * (end - i))
            i = end
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            end = n if end < 0 else end + 2
            out.append("m" * (end - i))
            i = end
        elif ch in "\"'":
            j = i + 1
            while j < n and text[j] != ch and text[j] != "\n":
                j += 2 if text[j] == "\\" else 1
            out.append("s" * (min(j, n - 1) + 1 - i))
            i = min(j, n - 1) + 1
        elif ch == "`":
            in_template = True
            out.append("s")
            i += 1
        elif ch == "}" and stack and stack[-1] == 0:
            stack.pop()
            in_template = True
            out.append("s")
            i += 1
        else:
            if stack and ch == "{":
                stack[-1] += 1
            elif stack and ch == "}":
                stack[-1] -= 1
            out.append("c")
            i += 1
    return "".join(out)


@dataclass(frozen=True)
class Source:
    """A TypeScript file's text with its comments blanked, and the mask that tells code from strings."""

    text: str
    mask: str

    @classmethod
    def of(cls, path: Path) -> Source:
        raw = path.read_text()
        mask = _mask(raw)
        blanked = "".join(" " if kind == "m" and ch != "\n" else ch for ch, kind in zip(raw, mask, strict=True))
        return cls(blanked, mask)

    def close(self, opened: int) -> int:
        """The index of the bracket that closes the one at `opened`."""
        depth = 0
        for i in range(opened, len(self.text)):
            if self.mask[i] != "c":
                continue
            if self.text[i] in "([{":
                depth += 1
            elif self.text[i] in ")]}":
                depth -= 1
                if depth == 0:
                    return i
        raise AssertionError(f"No bracket closes the one at {opened}: {self.text[opened : opened + 60]!r}")

    def inside(self, opened: int) -> str:
        return self.text[opened + 1 : self.close(opened)]

    def parts(self, start: int, end: int) -> list[str]:
        """The pieces of `text[start:end]` split at the commas outside any bracket."""
        found, depth, last = [], 0, start
        for i in range(start, end):
            if self.mask[i] != "c":
                continue
            if self.text[i] in "([{":
                depth += 1
            elif self.text[i] in ")]}":
                depth -= 1
            elif self.text[i] == "," and depth == 0:
                found.append(self.text[last:i])
                last = i + 1
        found.append(self.text[last:end])
        return [one.strip() for one in found if one.strip()]

    def args(self, opened: int) -> list[str]:
        """The arguments of the call or the items of the array that opens at `opened`."""
        return self.parts(opened + 1, self.close(opened))

    def enclosing(self, at: int) -> int:
        """The `{` that holds the character at `at`."""
        depth = 0
        for i in range(at, -1, -1):
            if self.mask[i] != "c":
                continue
            if self.text[i] in ")]}":
                depth += 1
            elif self.text[i] in "([{":
                if depth == 0:
                    return i
                depth -= 1
        raise AssertionError("No bracket holds this text.")

    def calls(self, name: str) -> list[int]:
        """Where each call of `name(` opens, leaving out its own declaration."""
        return [
            m.end() - 1
            for m in re.finditer(rf"(?<!\w)(?<![^.]\.){name}\(", self.text)
            if self.mask[m.start()] == "c" and not self.text[: m.start()].rstrip().endswith("function")
        ]

    def after(self, pattern: str) -> int:
        """Where the bracket that opens right after the first match of `pattern` is."""
        found = re.search(pattern, self.text)
        assert found, f"No {pattern!r} in the source."
        return found.end() - 1


def _literal(text: str) -> str | None:
    found = re.fullmatch(r"\s*(?:\"((?:[^\"\\]|\\.)*)\"|'([^']*)')\s*", text)
    return None if found is None else (found.group(1) if found.group(1) is not None else found.group(2))


def _words(text: str) -> tuple[str, ...]:
    return tuple(re.findall(r"\"([^\"]*)\"", text))


def _field(object_text: str, name: str) -> str | None:
    found = re.search(rf"\b{name}:\s*\"((?:[^\"\\]|\\.)*)\"", object_text)
    return found.group(1) if found else None


def _takes(text: str) -> tuple[str, ...]:
    """What a command takes, from its array or from the `takes` of its `{ takes, may }`."""
    found = re.search(r"\btakes:\s*\[([^\]]*)\]", text) if text.lstrip().startswith("{") else None
    return _words(found.group(1) if found else text.strip().strip("[]"))


# What the console's own commands.ts and the features' files say, read into plain values.


@dataclass(frozen=True)
class Send:
    """The call a command's send makes: an `api` member, and the arguments the command gives it that are literals."""

    name: str
    literals: tuple[tuple[int, str], ...] = ()


@dataclass(frozen=True)
class Command:
    id: str
    takes: tuple[str, ...]
    send: Send | None = None
    page: str | None = None
    does: bool = False


def _page_address(template: str) -> str:
    """A page's address as the pages frame writes it: `${goal(given)}` is `:goal`, `${task(given)}` is `:task`."""
    return re.sub(r"\$\{(goal|task)\(given\)\}", r":\1", template)


def _last_literal(text: str) -> str | None:
    found = re.findall(r"`([^`]*)`|\"([^\"]*)\"", text)
    return next((a or b for a, b in reversed(found) if a or b), None)


def _send_of(runs: str, source: Source, at: int) -> Send:
    """The `sends("name", (given) => [...])` a command runs, or `move("x")`, the goal's moves."""
    moved = re.match(r"move\(\"(\w+)\"\)", runs)
    if moved:
        return Send("goalAction", ((1, moved.group(1)),))
    opened = at + runs.index("sends(") + len("sends") if "sends(" in runs else -1
    assert opened >= 0, f"A command runs something this test cannot read: {runs[:80]!r}"
    args = source.args(opened)
    name = _literal(args[0])
    assert name, f"A send with no name: {args[0]!r}"
    body = args[1].split("=>", 1)[1].strip() if len(args) > 1 and "=>" in args[1] else ""
    literals: tuple[tuple[int, str], ...] = ()
    if body.startswith("["):
        items = source.parts(source.text.index(body, at) + 1, source.text.index(body, at) + len(body) - 1)
        literals = tuple((i, text) for i, item in enumerate(items) if (text := _literal(item)) is not None)
    return Send(name, literals)


def _from_sending(source: Source) -> list[Command]:
    """The commands the files build with `sending(id, label, says, takes, runs, asks?)`."""
    found = []
    for opened in source.calls("sending"):
        args = source.args(opened)
        runs_at = source.text.index(args[4], opened)
        found.append(Command(_literal(args[0]) or "?", _takes(args[3]), send=_send_of(args[4], source, runs_at)))
    return found


def _from_objects(source: Source) -> list[Command]:
    """The commands written as objects with an `id`, `takes` and `runs`."""
    found = []
    for m in re.finditer(r"\bid:\s*\"([\w.]+)\"", source.text):
        if source.mask[m.start()] != "c":
            continue
        opened = source.enclosing(m.start())
        body = source.text[opened : source.close(opened) + 1]
        if not re.search(r"^\s+takes:", body, re.M) or not re.search(r"^\s+runs:", body, re.M):
            continue  # a copy of another command with its own id: its takes are the other's
        takes = _takes(re.search(r"\btakes:\s*(\[[^\]]*\])", body).group(1))  # type: ignore[union-attr]
        runs_at = opened + body.index("runs:") + len("runs:")
        if "does(" in body[body.index("runs:") :]:
            found.append(Command(m.group(1), takes, does=True))
            continue
        page_at = body.index("opens(", body.index("runs:"))
        page = _last_literal(
            source.text[runs_at : opened + page_at + len("opens") + len(source.inside(opened + page_at + 5)) + 2]
        )
        found.append(Command(m.group(1), takes, page=_page_address(page or "?")))
    return found


def _slug(label: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", label.lower())


def _from_page_commands(source: Source) -> list[Command]:
    """`pageCommand({ label, to })` in a feature's commands: its id is `pages.` and the label's slug (commands.ts)."""
    found = []
    for opened in source.calls("pageCommand"):
        entry = source.text[opened : source.close(opened) + 1]
        found.append(Command(f"pages.{_slug(_field(entry, 'label') or '?')}", (), page=_field(entry, "to")))
    return found


def _array_entries(source: Source, opened: int) -> list[str]:
    return [one for one in source.args(opened) if one.startswith("{")]


def _phrases(entry: str) -> list[str]:
    found = re.search(r"\bphrases:\s*\[([^\]]*)\]", entry)
    return list(_words(found.group(1))) if found else []


@dataclass(frozen=True)
class Page:
    id: str
    says: str
    phrases: list[str]
    address: str
    label: str = ""


def _nav_and_pages() -> tuple[list[Page], list[Command]]:
    """Each feature's navigation entries and pages: the pages frame holds them, and a navigation entry has a command."""
    pages, commands = [], []
    for path in sorted(FEATURES.glob("*/index.ts*")) + sorted(FEATURES.glob("*/*/index.tsx")):
        if ".test." in path.name:
            continue
        source = Source.of(path)
        for key in ("nav", "pages"):
            match = re.search(rf"^\s*{key}:\s*\[", source.text, re.M)
            if not match:
                continue
            for entry in _array_entries(source, match.end() - 1):
                address = _field(entry, "to" if key == "nav" else "address") or "?"
                label = _field(entry, "label") or "?"
                pages.append(Page(f"page:{address}", _field(entry, "says") or "?", _phrases(entry), address, label))
                if key == "nav":
                    commands.append(Command(f"pages.{_slug(label)}", (), page=address))
    return pages, commands


def _tabs() -> list[Page]:
    """The tabs the pages frame adds (features/speech/pages.ts), each at its page's address with `?tab=`."""
    wanted = [
        ("goals/tabs/index.ts", "GOAL_TABS", "id", lambda t: f"/goals/:goal?tab={t}"),
        ("repos/tabs.ts", "TABS", "value", lambda t: "/repos" if t == "health" else f"/repos?tab={t}"),
        ("tasks/tabs.ts", "TASK_TABS", "id", lambda t: f"/tasks/:task?tab={t}"),
        ("admin/usersTabs.ts", "USERS_TABS", "value", lambda t: f"/sysadmin/users?tab={t}"),
    ]
    found = []
    for name, constant, key, address in wanted:
        source = Source.of(FEATURES / name)
        for entry in _array_entries(source, source.after(rf"\b{constant}\b[^=\n]*=\s*\[")):
            tab = _field(entry, key) or "?"
            found.append(Page(f"tab:{address(tab)}", _field(entry, "says") or "?", _phrases(entry), address(tab)))
    return found


@functools.cache
def console() -> tuple[tuple[Command, ...], tuple[Page, ...]]:
    """Every command the console declares, and every page its pages frame holds."""
    pages, nav_commands = _nav_and_pages()
    commands = list(nav_commands)
    for path in sorted(FEATURES.rglob("*ommands.ts")):
        source = Source.of(path)
        commands += _from_sending(source) + _from_objects(source) + _from_page_commands(source)
    return tuple(commands), tuple([*pages, *_tabs()])


# The routes: each `api` member's path and method, and the spoken entries of the services.


def _template(text: str, params: list[str], literals: dict[int, str]) -> str:
    """A path as a template, with each `${...}` a `{}`, unless it is a parameter the command gave as a literal."""

    def fill(m: re.Match[str]) -> str:
        name = m.group(1).strip()
        return literals[params.index(name)] if name in params and params.index(name) in literals else "{}"

    return re.sub(r"\$\{([^}]*)\}", fill, text)


@functools.cache
def sends() -> dict[str, tuple[str, str, tuple[str, ...]]]:
    """Each described send by its `api` member: its method, its path and the parameters the path reads."""
    found: dict[str, tuple[str, str, tuple[str, ...]]] = {}
    for path in [CONSOLE / "api.ts", *sorted(FEATURES.glob("*/api.ts"))]:
        source = Source.of(path)
        starts = [
            (m.group(1), m.start(), m.end() - 1) for m in re.finditer(r"^  (\w+): (?:async )?\(", source.text, re.M)
        ]
        for index, (name, start, opened) in enumerate(starts):
            end = starts[index + 1][1] if index + 1 < len(starts) else len(source.text)
            call = re.search(r"\bsend(?:<|\()", source.text[start:end])
            if call is None:
                continue
            at = start + call.start() + len("send")
            if source.text[at] == "<":
                depth, at = 0, at
                while True:
                    depth += (source.text[at] == "<") - (source.text[at] == ">" and source.text[at - 1] != "=")
                    at += 1
                    if depth == 0:
                        break
            args = source.args(at)
            text = args[0].strip()
            if not (text.startswith("`") or text.startswith('"')):
                continue  # a path built by a helper: no command that can be said runs it
            method = re.search(r"\bmethod:\s*\"(\w+)\"", args[1]) if len(args) > 1 else None
            if len(args) > 1 and method is None and re.match(r"post\(", args[1]):
                method = re.match(r"(post)", args[1])
            names = tuple(one.split(":")[0].strip().rstrip("?") for one in source.args(opened))
            found[name] = (method.group(1).upper() if method else "GET", text.strip('`"'), names)
    return found


def route_of(send: Send) -> tuple[str, str] | None:
    """The method and path the send calls, with the literals the command gives filled in. None: no such send."""
    if send.name not in sends():
        return None
    method, path, params = sends()[send.name]
    return method, re.sub(r"\?.*", "", _template(path, list(params), dict(send.literals)))


def _plain(path: str) -> str:
    return re.sub(r"\{[^}]*\}", "{}", path)


@functools.cache
def entries() -> dict[tuple[str, str], tuple[str, dict]]:
    """Every spoken entry of the services, by its method and path: the service's name and the entry."""
    found = {}
    for service, app in apps().items():
        for one in spoken.entries(app, service):
            found[(one["method"], _plain(one["path"]))] = (service, one)
    return found


# The rules.


def allowed(command: Command) -> bool:
    """Whether a person's access lets them run the command (commands.ts `allowed`). The widest access, a sysadmin's,
    allows every one, so no command is left out for its area."""
    return True


def spoken_commands(commands: tuple[Command, ...]) -> list[Command]:
    """The commands a person can have Muxxy run by saying so: `spoken` in features/speech/spoken.ts, as it filters."""
    return [c for c in commands if allowed(c) and not c.does and all(argument in SAYABLE for argument in c.takes)]


@dataclass(frozen=True)
class Reach:
    """What a command reaches by voice: a spoken route or a page, or nothing."""

    command: Command
    route: tuple[str, str] | None
    page: Page | None

    @property
    def found(self) -> bool:
        return self.page is not None or (self.route is not None and self.route in entries())

    def says(self) -> str:
        if self.command.send is not None:
            return f"runs {self.command.send.name}: {' '.join(self.route) if self.route else 'no send of that name'}"
        return f"opens {self.command.page}"


def reaches(commands: list[Command], pages: tuple[Page, ...]) -> list[Reach]:
    by_address = {page.address: page for page in pages}
    return [
        Reach(
            command,
            route_of(command.send) if command.send else None,
            by_address.get(command.page) if command.page else None,
        )
        for command in commands
    ]


def lacking(found: list[Reach]) -> list[str]:
    """Each command with neither a spoken route nor a page: its id and what it runs."""
    return sorted(f"{one.command.id} ({one.says()})" for one in found if not one.found)


def _wanting() -> list[str]:
    commands, pages = console()
    return lacking(reaches(spoken_commands(commands), pages))


def test_every_spoken_command_has_a_route_or_a_page() -> None:
    missing = [one for one in _wanting() if one.split(" ")[0] not in WAITING]
    assert missing == [], "Each of these commands has no spoken route and no page. Tell the operator, who decides:"


def test_a_waiting_command_still_has_neither() -> None:
    now = {one.split(" ")[0] for one in _wanting()}
    assert sorted(set(WAITING) - now) == [], "Take each of these off WAITING: it reaches a route or a page now."


def test_the_page_opened_when_a_goal_is_not_created_is_one_the_console_lists() -> None:
    _, pages = console()
    assert talk_actions.NEW_GOAL_PAGE in {page.address for page in pages}


def test_the_reader_finds_the_commands_the_console_declares() -> None:
    commands, pages = console()
    ids = {c.id for c in commands}
    assert {"goals.pause", "tasks.merge", "goals.settings", "pages.goals", "pages.settings", "speech.talk"} <= ids
    assert len(commands) > 100 and len(pages) > 30
    assert len(ids) == len(commands), "An id is declared twice."
    assert [c.id for c in commands if c.send and route_of(c.send) is None] == [], "A send the reader cannot place."
    assert all(c.id != "?" for c in commands)


def test_the_reader_misses_no_command_id_in_the_command_files() -> None:
    """Each id a command file writes is read, except a copy that takes what the command it copies takes."""
    written = set()
    for path in FEATURES.rglob("*ommands.ts"):
        text = Source.of(path).text
        written |= set(re.findall(r"\bsending\(\s*\"([\w.]+)\"", text)) | set(re.findall(r"\bid: \"([\w.]+)\"", text))
    read = {c.id for c in console()[0]}
    assert sorted(written - read - COPIES) == []


def test_the_pause_command_reaches_the_planners_pause_route() -> None:
    commands, _ = console()
    pause = next(c for c in commands if c.id == "goals.pause")
    assert pause.send and route_of(pause.send) == ("POST", "/v1/goals/{}/pause")
    assert ("POST", "/v1/goals/{}/pause") in entries()


# The rule's own cases, on commands made here.


def _command(id: str, *takes: str, send: Send | None = None, page: str | None = None, does: bool = False) -> Command:
    return Command(id, takes, send=send, page=page, does=does)


def test_the_filter_keeps_the_commands_a_person_can_say() -> None:
    kept = spoken_commands(
        (
            _command("a.goal", "goal", page="/x"),
            _command("a.row", "issue", page="/x"),
            _command("a.mixed", "goal", "need", page="/x"),
            _command("a.talk", does=True),
            _command("a.bare", page="/x"),
            _command("a.all", "goal", "task", "amount", "words", page="/x"),
        )
    )
    assert [c.id for c in kept] == ["a.goal", "a.bare", "a.all"]


def test_a_command_with_no_route_and_no_page_is_named_with_what_it_runs() -> None:
    page = Page("page:/there", "It.", ["go there"], "/there")
    found = reaches(
        [
            _command("a.send", "goal", send=Send("goalAction", ((1, "nonesuch"),))),
            _command("a.page", page="/nowhere"),
            _command("a.good", page="/there"),
            _command("a.pause", "goal", send=Send("goalAction", ((1, "pause"),))),
        ],
        (page,),
    )
    assert lacking(found) == [
        "a.page (opens /nowhere)",
        "a.send (runs goalAction: POST /v1/goals/{}/nonesuch)",
    ]


def test_a_send_with_no_member_of_that_name_is_named() -> None:
    assert lacking(reaches([_command("a.send", send=Send("noSuchSend"))], ())) == [
        "a.send (runs noSuchSend: no send of that name)"
    ]


# The talk catalog, with a fake embedding: each route or page a command reaches has an entry `find` can match.


def test_find_reaches_each_route_and_page_a_spoken_command_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    async def embed(work: object, job: str, model: str, texts: list[str], **_: object) -> list[list[float]]:
        return [[float(len(text))] for text in texts]

    monkeypatch.setattr(ai, "embed", embed)
    commands, pages = console()
    found = reaches(spoken_commands(commands), pages)
    reached_pages = [one.page for one in found if one.page is not None]
    sources = {
        service: (lambda service=service, app=app: {"hash": service, "entries": spoken.entries(app, service)})
        for service, app in apps().items()
    }
    catalog = talk_catalog.Catalog(sources)
    catalog.refresh()
    frame = {
        "pages": [
            {"id": p.id, "says": p.says, "phrases": p.phrases, "address": p.address, "may_open": True}
            for p in {p.address: p for p in pages}.values()
        ]
    }
    catalog.set_pages("c", talk_catalog.pages_sent(frame))
    asyncio.run(catalog.embed("fake:m", "c"))
    held = {(one[talk_catalog.SERVICE] == talk_catalog.PAGE, one["id"]): one for one in catalog.entries("c")}

    def unreachable(entry: dict | None) -> bool:
        phrases = talk_catalog.phrases_of(entry) if entry else []
        return not phrases or any(catalog.vector("fake:m", text) is None for text in phrases)

    routes = [(one.command.id, entries()[one.route][1]["id"]) for one in found if one.route in entries()]
    assert [(c, r) for c, r in routes if unreachable(held.get((False, r)))] == []
    assert [p.id for p in reached_pages if unreachable(held.get((True, p.id)))] == []
    assert routes or reached_pages
