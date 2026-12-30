"""The outbound pipeline: every text the control plane writes for people passes through here on its way out.

A tracker issue or comment, a pull request's description, a review, a comment on it: each goes through
`prepare`, which runs the stages in a fixed order and returns the text as `Checked`. The adapters that write
to the outside (the trackers, the code host) take nothing else: `require` refuses a plain string, with how to
fix it. So a new feature that writes somewhere gets every stage with nothing to remember, and one that skips
the pipeline fails the first time it runs.

    redact   credentials (tokens, keys, passwords) a run or a log may carry become [redacted]; first, so no
             later stage or model sees one. Off unless the task policy turns it on (credentials.py), or the
             text's Context does (`redact`)
    deslop   model-written text goes through the writing pass (run_service/writing.py); a person's own words,
             the fixed strings in this code and a finding's evidence (AS_WRITTEN) do not. The Context's
             `audience` decides how: an operator's text loses each sentence that names internals, and an
             engineer's keeps every sentence
    inert    on its way to GitHub, an @mention and an issue a model's text says it closes are put in code
             spans, so the text notifies no one and closes nothing; a person's own words are left alone
    fit      the text is cut to what its destination takes, with a line saying so; the lines Muxxy reads
             back from what was cut are kept after it
    stamp    the provenance line goes last, where nothing rewrites it

A stage is a small class (stages.py): `applies(context)` says whether it runs for this text, and `run` returns
the text as it leaves the stage, what it did, and, for a stage that must stop a post, why it is blocked. A
stage that fails passes its text on unchanged, unless it is a blocker, whose failure blocks. `prepare` raises
`Blocked` for a blocked text, naming the stage and what to do. What each stage did rides on the result
(`Checked.report`), for the caller to record.

Adding a stage: write it in stages.py and place it in `STAGES`, where its order is its meaning.

Before any of this, the prompt that asks a model for such a text carries the writing rules (rules.py), so the
deslop stage's rewrite rarely has to run.
"""

import asyncio
import logging
from dataclasses import dataclass, field
from typing import Any, TypeVar

from meta_harness import errors

# Where a text is going, which decides its limits.
GITHUB, JIRA, OWN = "github", "jira", "own"
DESTINATIONS = (GITHUB, JIRA, OWN)
# Who wrote it. generated: a model did, so the writing pass looks at it. fixed: a string in this code, or one
# composed of parts already prepared. person: an operator's own words, which are never rewritten. as_written: a model
# did, and it goes out as it wrote it, with no writing pass: a finding's evidence, whose names, lines and quotes are
# its proof. Every other stage treats it as a model's text.
GENERATED, FIXED, PERSON, AS_WRITTEN = "generated", "fixed", "person", "as_written"
SOURCES = (GENERATED, FIXED, PERSON, AS_WRITTEN)
# What it is, for its limit and its record: a body (an issue's, a pull request's, a review's), a comment, or a
# title, which carries no provenance line.
BODY, COMMENT, TITLE = "body", "comment", "title"
KINDS = (BODY, COMMENT, TITLE)
# Who reads it, which decides the one skill the writing pass cleans it with (run_service/writing.py): an
# engineer reads an issue, a pull request or a review, with its technical terms; an operator reads Muxxy's own
# pages, in plain words and their own tone of voice.
ENGINEER, OPERATOR = "engineer", "operator"
READERS = (ENGINEER, OPERATOR)

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Context:
    """What the stages need to know of one text."""

    destination: str
    kind: str = BODY
    source: str = GENERATED
    # The provenance to end the text with (run_service/provenance.Provenance), or None for none.
    provenance: Any = None
    # Redact credentials whatever the task policy says: for a text made from what the services logged, which can
    # hold a token (System health's issues, health/filing.py).
    redact: bool = False
    # Who reads the text. A tracker's and a code host's readers are engineers.
    reader: str = ENGINEER
    # For private text: no writing pass, which sends the text to a job of its own, and no text in an error.
    private: bool = False

    def __post_init__(self) -> None:
        for value, known, what in (
            (self.destination, DESTINATIONS, "destination"),
            (self.kind, KINDS, "kind"),
            (self.source, SOURCES, "source"),
            (self.reader, READERS, "reader"),
        ):
            if value not in known:
                raise ValueError(f"an outbound text's {what} must be one of {', '.join(known)}, not {value!r}")

    @property
    def audience(self) -> str:
        """Who the writing pass writes the text for, which decides its skill and its last step
        (run_service/writing.py). OPERATOR only for Muxxy's own pages that name an operator as the reader: their
        text leaves out a sentence that names internals. A tracker's and a code host's text is an ENGINEER's
        whatever `reader` says, and so is an issue in Muxxy's own tracker: engineers and agents work from it,
        and Muxxy reads its Paths:, Depends on: and Repo: lines back, so it keeps every sentence."""
        return OPERATOR if self.destination == OWN and self.reader == OPERATOR else ENGINEER


@dataclass
class StageOutcome:
    """What one stage did with a text."""

    stage: str
    changed: bool = False
    # What it did, in a few words, when it did something.
    note: str = ""
    # For the writing pass: its own outcome (writing.Outcome), which its record is made from.
    detail: Any = None
    error: str = ""


class Checked(str):
    """A text that came through the pipeline. Only `prepare` makes one (and `trusted`, for tests). It
    remembers the context it was prepared for, so `require` refuses one prepared for somewhere else."""

    report: list[StageOutcome]
    context: Context | None

    def __new__(cls, text: str, report: list[StageOutcome] | None = None, context: Context | None = None) -> "Checked":
        made = super().__new__(cls, text)
        made.report = report or []
        made.context = context
        return made


class Blocked(errors.Fault, RuntimeError):
    """A stage stopped the text from being posted. The message names the stage and what to do."""

    # The name of the stage that blocked, for a caller that treats one stage's block apart from another's.
    stage: str = ""
    # The text as it reached that stage, after the stages before it (redaction among them).
    text: str = ""


@dataclass
class Result:
    """A stage's answer: the text as it leaves the stage, and what was done."""

    text: str
    note: str = ""
    detail: Any = None
    # Set by a stage that must stop the post: why, and what to do about it.
    blocked: str = ""
    extra: dict[str, Any] = field(default_factory=dict)


def destination_of(ref_or_scheme: str) -> str:
    """The destination a tracker ref (`jira:VL-1`, `github:o/r#2`, `mh:i-3`) or a tracker's scheme writes to."""
    scheme = ref_or_scheme.partition(":")[0]
    return {"jira": JIRA, "mh": OWN, "own": OWN}.get(scheme, GITHUB)


async def prepare(text: str, context: Context) -> Checked:
    """The text as it may be posted: through every stage that applies, in order.

    Raises:
        Blocked: A stage stopped the post. The message says which, why, and what to do.
    """
    from meta_harness.outbound.stages import STAGES

    report: list[StageOutcome] = []
    for stage in STAGES:
        if not stage.applies(context):
            continue
        outcome = StageOutcome(stage.name)
        try:
            result = await stage.run(str(text), context)
        except Exception as err:  # noqa: BLE001 - a stage that fails passes the text on, unless it must block
            if context.private:
                log.warning("outbound stage %s failed: %s", stage.name, type(err).__name__, extra={"problem": "defect"})
                blocked = Blocked("Muxxy couldn't check the text, so it wasn't posted.", "Try again.")
                blocked.stage = stage.name
                raise blocked from None
            # The writing pass never raises, so a stage that does is Muxxy's own code failing.
            log.warning(
                "outbound stage %s failed: %s: %s", stage.name, type(err).__name__, err, extra={"problem": "defect"}
            )
            outcome.error = str(err)
            report.append(outcome)
            if stage.blocks:
                blocked = Blocked(
                    f"the {stage.name} stage could not check the text, so it was not posted. "
                    "Try again; if it keeps failing, read the service's log for the stage's error"
                )
                blocked.stage, blocked.text = stage.name, str(text)
                raise blocked from err
            continue
        if result.blocked:
            blocked = Blocked(f"the {stage.name} stage stopped the text: {result.blocked}")
            blocked.stage, blocked.text = stage.name, "" if context.private else str(text)
            raise blocked
        outcome.changed, outcome.note, outcome.detail = result.text != text, result.note, result.detail
        report.append(outcome)
        text = result.text
    return Checked(text, report, context)


async def for_tracker(text: str, where: str, kind: str, source: str, provenance: Any = None) -> Checked:
    """`prepare` for a text going to a tracker. where: the issue's ref, or the tracker's scheme. The kind and
    the source are always named: a default would let a model's text skip the writing pass unnoticed."""
    return await prepare(text, Context(destination_of(where), kind, source, provenance))


def listed(where: str, text: str) -> str:
    """A finding in a post's list, after where it is, if anywhere: one item, whose later lines stay inside it. text:
    a prepared text, or one the post prepares as a whole."""
    first, *rest = f"{where}: {text}".splitlines() if where else text.splitlines() or [""]
    return "\n".join([f"- {first}", *(f"  {line}" if line.strip() else "" for line in rest)])


def for_console(kind: str = COMMENT, redact: bool = False, reader: str = OPERATOR) -> Context:
    """The context of a text a model wrote for Muxxy's own pages, which an operator reads. reader: ENGINEER for a
    text the page shows and an engineer or an agent then works from, such as a goal's description: it keeps every
    sentence, each name of code and the words it was given (`Context.audience`)."""
    return Context(OWN, kind, GENERATED, redact=redact, reader=reader)


_Shown = TypeVar("_Shown")


def as_written(shown: _Shown) -> _Shown:
    """What a model wrote, for one of Muxxy's own pages to show as it was written, such as a finding's evidence: with
    its credentials redacted when the redact stage would (credentials.enabled). shown: a text, or a record or list that
    holds texts, whose every text is looked at with one read of the policy."""
    from meta_harness.outbound import credentials

    if not shown or not credentials.enabled():
        return shown

    def clean(value: Any) -> Any:
        if isinstance(value, str):
            return credentials.redact(value)[0]
        if isinstance(value, dict):
            return {key: clean(each) for key, each in value.items()}
        return [clean(each) for each in value] if isinstance(value, list) else value

    return clean(shown)


# How many texts `plain` sends through the writing pass at once.
PLAIN_AT_ONCE = 6


async def plain(texts: list[str], kind: str = COMMENT, reader: str = OPERATOR) -> list[Checked | str]:
    """Texts a model wrote that Muxxy shows on its own pages before anything posts them, after the writing
    pass, in order. A text the pass leaves nothing of comes back as the model wrote it: what the page shows is
    never lost, though its credentials are redacted (as_written). kind: TITLE for a name or a title, which stays on
    one line. reader: ENGINEER for the words of an issue to be, a goal's description or a review's finding, which an
    engineer or an agent works from, and which keep every sentence."""
    # A plan's tasks come many at once: a few at a time, each scan its own process.
    gate = asyncio.Semaphore(PLAIN_AT_ONCE)
    where = Context(OWN, kind, GENERATED, reader=reader)

    async def one(text: str) -> Checked | str:
        async with gate:
            try:
                return await prepare(text, where)
            except Blocked:
                return as_written(text)

    return list(await asyncio.gather(*(one(text) for text in texts)))


def require(text: str, what: str, destination: str, title: bool = False) -> None:
    """Refuse a text that did not come through the pipeline, or came through it for somewhere else. For the
    adapters that write to the outside. destination: where the adapter writes. title: the text is posted as
    a title, which has its own limit and carries no provenance."""
    if not isinstance(text, Checked):
        raise TypeError(
            f"{what} must come through the outbound pipeline: pass it to "
            "`await outbound.prepare(text, outbound.Context(...))` first, and post what that returns"
        )
    prepared = text.context
    if prepared is None:
        return
    if prepared.destination != destination:
        raise TypeError(
            f"{what} was prepared for {prepared.destination} and is being posted to {destination}, which has "
            f"its own limits. Prepare it with the destination {destination!r}"
        )
    if (prepared.kind == TITLE) != title:
        wanted = "the kind outbound.TITLE" if title else "the kind outbound.BODY or outbound.COMMENT"
        raise TypeError(f"{what} was prepared as a {prepared.kind}. Prepare it with {wanted}")


def trusted(text: str) -> Checked:
    """A text marked as checked without the pipeline, for any destination. For tests of an adapter only: a
    test fails any use of it under src/."""
    return Checked(text)


def writing_outcomes(texts: list[Checked]) -> list[Any]:
    """Each text's writing-pass outcome (writing.Outcome), or None where the pass did not look at it: what
    `writing.record` makes a `writing_checked` event from."""
    found = []
    for text in texts:
        looked = [o.detail for o in getattr(text, "report", []) if o.stage == "deslop" and o.detail is not None]
        found.append(looked[0] if looked else None)
    return found


def redactions(texts: list[Checked]) -> int:
    """How many credentials the redact stage took out of the texts."""
    return sum(
        int(o.note.split()[0]) for t in texts for o in getattr(t, "report", []) if o.stage == "redact" and o.changed
    )
