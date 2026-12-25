"""The outbound pipeline's stages, in the order they run (outbound/__init__.py)."""

import asyncio
import hashlib
import logging
import re

from meta_harness.outbound import (
    BODY,
    COMMENT,
    GENERATED,
    GITHUB,
    JIRA,
    OWN,
    PERSON,
    TITLE,
    Context,
    Result,
    credentials,
    names,
)
from meta_harness import console_links
from meta_harness.run_service import events, provenance, writing

log = logging.getLogger(__name__)

# The most characters each destination takes, by kind, with room left for a provenance line.
LIMITS = {
    (GITHUB, BODY): 64000,
    (GITHUB, COMMENT): 64000,
    (GITHUB, TITLE): 250,
    (JIRA, BODY): 31000,
    (JIRA, COMMENT): 31000,
    (JIRA, TITLE): 250,
    (OWN, BODY): 200000,
    (OWN, COMMENT): 200000,
    (OWN, TITLE): 300,
}


class Stage:
    name = ""
    # A blocker's failure stops the post; any other stage's failure passes the text on.
    blocks = False

    def applies(self, context: Context) -> bool:
        return True

    async def run(self, text: str, context: Context) -> Result:
        raise NotImplementedError


class Redact(Stage):
    """Credentials become [redacted], whoever wrote the text and wherever it goes: tokens, keys and passwords,
    never personal data (credentials.py). Off unless the task policy's `credential_redaction` is true, or the
    text's Context turns it on for itself (`redact`)."""

    name = "redact"
    # A deployment that turned redaction on is promised no credential leaves: a redaction that fails stops the
    # post, as the other stage that guards what leaves does.
    blocks = True

    def applies(self, context: Context) -> bool:
        return context.redact or credentials.enabled()

    async def run(self, text: str, context: Context) -> Result:
        cleaned, found = credentials.redact(text)
        count = sum(found.values())
        if not count:
            return Result(text)
        # The kinds, never the values: whoever reads the log replaces the credential.
        kinds = ", ".join(f"{n} {kind}" for kind, n in found.items())
        log.warning(
            "redacted %d credential(s) from a %s %s for %s: %s. Replace each one: it reached text that was "
            "about to be posted",
            count,
            context.source,
            context.kind,
            context.destination,
            kinds,
            extra={"problem": "defect"},
        )
        return Result(cleaned, note=f"{count} credential{'' if count == 1 else 's'} redacted", extra=dict(found))


class Deslop(Stage):
    """The writing pass, for text a model wrote, its titles included: a title becomes an issue's name, a pull
    request's and its commit's subject, and people read it first. The text's audience (`Context.audience`)
    decides the one skill that cleans it and the pass's last step: an operator's text loses each sentence that
    names internals, and an engineer's keeps every sentence. A title's rewrite keeps its numbers, code spans
    and names like any text's, and stays one line."""

    name = "deslop"

    def applies(self, context: Context) -> bool:
        return context.source == GENERATED

    async def run(self, text: str, context: Context) -> Result:
        if context.scan_only:
            # A private post never goes to the rewrite job, even when the usual writing pass is off.
            report = await asyncio.to_thread(writing.scan, text)
            if not isinstance(report.get("hits"), list) or writing.decided(report):
                return Result(text, blocked="The text did not pass the writing check.")
            return Result(text, detail=writing.Outcome(text))
        # check_all keeps the pass's time limit: a text it does not finish in time goes on as it was.
        [outcome] = await writing.check_all([text], reader=context.audience, short=context.kind == TITLE)
        if outcome is None:
            return Result(text)
        if context.kind == TITLE:
            return _titled(text, outcome)
        if outcome.emptied:
            # Only an operator's text can be left with no sentence, and it is not sent. Admins see it as written.
            as_written = outcome.before or text
            events.emit(
                "post_withheld",
                {
                    "destination": context.destination,
                    "kind": context.kind,
                    "text": as_written,
                    "reason": "every sentence broke the writing rule",
                },
                actor="outbound",
                event_id=events.stable_id("post_withheld", hashlib.sha256(as_written.encode()).hexdigest()[:16]),
            )
            return Result(
                text,
                detail=outcome,
                blocked="every sentence of it broke the writing rule, so it was withheld. Rewrite the text in plain, "
                "short sentences that state facts",
            )
        return Result(outcome.text, note=_note(outcome), detail=outcome)


def _note(outcome: writing.Outcome) -> str:
    """What the writing pass did to a text, in a few words: the rewrite, or why there was none, and the sentences
    the last step left out. A cut is never called a rewrite, and never hides why a rewrite failed."""
    done = "rewritten by the writing pass" if outcome.kept else outcome.reason
    return "; ".join(part for part in (done, writing.left_out_note(outcome.left_out)) if part)


def _titled(text: str, outcome: writing.Outcome) -> Result:
    """A title after the writing pass: the rewrite, or what the last step left of it, on one line, without the
    full stop a sentence ends with. A rewrite that breaks into lines, or a title left with nothing, keeps the
    title as the model wrote it: an issue or a pull request is never held back for its title."""
    title = " ".join(outcome.text.split()).rstrip(".")
    if not (outcome.kept or outcome.left_out) or title == text:
        return Result(text, note=outcome.reason, detail=outcome)
    if not title or "\n" in outcome.text.strip():
        why = "the writing pass left nothing of the title" if not title else "the rewrite of the title was not one line"
        outcome.text, outcome.kept, outcome.emptied, outcome.left_out = text, False, False, 0
        outcome.reason = f"{why}, so the title is as the model wrote it"
        return Result(text, note=outcome.reason, detail=outcome)
    outcome.text = title
    return Result(title, note=_note(outcome), detail=outcome)


# What GitHub acts on in a text. A name after @ notifies its person or team. An issue after one of these words
# is closed when the pull request that says so merges.
MENTION = re.compile(r"(?<![\w/`@])@[A-Za-z0-9](?:[A-Za-z0-9._/-]*[A-Za-z0-9_])?")
# Put after an @ or a #, it stops GitHub from reading a mention or an issue number, and shows nothing.
ZERO_WIDTH = "\u200b"
CLOSING = re.compile(
    r"\b((?:close[sd]?|fix(?:e[sd])?|resolve[sd]?):?\s+)"
    r"((?:[\w.-]+/[\w.-]+)?#\d+|GH-\d+|https?://(?:www\.)?github\.com/[\w.-]+/[\w.-]+/(?:issues|pull)/\d+)",
    re.IGNORECASE,
)
CODE = re.compile(f"{writing.FENCE.pattern}|{writing.CODE_SPAN.pattern}", writing.FENCE.flags)


class Inert(Stage):
    """Nothing in the text acts on GitHub by itself. A model writes from an issue anyone may have written, and
    an error or a log may name a package like @types/node: posted as it is, such a text notifies a stranger,
    or closes an issue its pull request has nothing to do with. So each @mention goes in a code span, where
    it reads the same and notifies no one, and so does each issue a model's text says it closes. The control
    plane's own `Closes` line is fixed text, added after, and stays. A person's own words are left alone."""

    name = "inert"

    def applies(self, context: Context) -> bool:
        return context.destination == GITHUB and context.source != PERSON

    async def run(self, text: str, context: Context) -> Result:
        counts = {"mention": 0, "closing reference": 0}
        # Whether each stretch of prose could take code spans.
        plain: list[bool] = []

        def quiet(prose: str) -> str:
            # A stray backtick in the prose (one with no partner on its line, or a span over several lines) would
            # pair with the backticks a code span adds, and leave the mention outside, live. Such prose gets a
            # zero-width space in each mention and reference instead, which pairs with nothing.
            spans = "`" not in prose
            plain.append(spans)
            mention = (lambda m: f"`{m.group(0)}`") if spans else (lambda m: f"@{ZERO_WIDTH}{m.group(0)[1:]}")
            prose, counts["mention"] = _counted(MENTION.subn(mention, prose), counts["mention"])
            if context.source == GENERATED:
                closing = (lambda m: f"{m.group(1)}`{m.group(2)}`") if spans else _unlinked
                closed = CLOSING.subn(closing, prose)
                prose, counts["closing reference"] = _counted(closed, counts["closing reference"])
            return prose

        # Code is left as it is: nothing in a code span or a code block notifies or closes.
        parts, last = [], 0
        for code in CODE.finditer(text):
            parts += [quiet(text[last : code.start()]), code.group(0)]
            last = code.end()
        made = "".join([*parts, quiet(text[last:])])
        said = [f"{n} {what}{'' if n == 1 else 's'}" for what, n in counts.items() if n]
        how = "put in code spans" if all(plain) else "made inert"
        return Result(made, note=f"{' and '.join(said)} {how}" if said else "", extra=counts)


def _unlinked(match: re.Match) -> str:
    """A closing reference GitHub no longer reads as one: a zero-width space before its number."""
    ref = match.group(2)
    cut = max(ref.rfind("#"), ref.rfind("/"), ref.rfind("-")) + 1
    return f"{match.group(1)}{ref[:cut]}{ZERO_WIDTH}{ref[cut:]}"


def _counted(done: tuple[str, int], so_far: int) -> tuple[str, int]:
    return done[0], so_far + done[1]


class Fit(Stage):
    """Cut to what the destination takes. A body or comment says that it was cut, and keeps after that line each
    line Muxxy reads back that was in the part cut (writing.READ_BACK): an issue's Paths: and Depends on: lines
    come last, and a task with none runs beside another on the same files. A title is cut at a word."""

    name = "fit"

    async def run(self, text: str, context: Context) -> Result:
        limit = LIMITS[(context.destination, context.kind)]
        if len(text) <= limit:
            return Result(text)
        if context.kind == TITLE:
            return Result(text[: limit - 1].rsplit(" ", 1)[0].rstrip(" ,;:") + "…", note=f"cut to {limit} characters")
        lines = [line.strip() for line in writing.READ_BACK.findall(writing.FENCE.sub("", text))]
        room = max(limit // 2, limit - sum(len(line) + 1 for line in lines))
        cut = text[:room].rsplit("\n", 1)[0].rstrip()
        over = len(text) - len(cut)
        kept = "\n".join(line for line in lines if line not in cut)
        note = f"[Cut: the last {over} characters did not fit here.]"
        return Result(f"{cut}\n\n{note}" + (f"\n\n{kept}" if kept else ""), note=f"cut by {over} characters")


def says_posted_by(context: Context) -> bool:
    """Whether a text ends with the line that says Muxxy posted it (provenance.sign) instead of the provenance line:
    a comment on a tracker that Muxxy signs in to with a person's account, which the tracker shows as the comment's
    author (trackers/accounts.py posts_as_person). Once that tracker's sign-in is an account made for Muxxy, its
    comments carry the provenance line again. The one place that decides it."""
    from meta_harness.trackers import accounts

    return context.kind == COMMENT and accounts.posts_as_person(context.destination)


class Stamp(Stage):
    """The provenance line, last, so no stage rewrites or cuts it. A text that says Muxxy posted it
    (`says_posted_by`) ends with that line instead, with or without a provenance."""

    name = "stamp"

    def applies(self, context: Context) -> bool:
        return context.kind != TITLE and (context.provenance is not None or says_posted_by(context))

    async def run(self, text: str, context: Context) -> Result:
        if says_posted_by(context):
            return Result(provenance.sign(text, context.provenance, await _posted_name(context)))
        return Result(provenance.stamp(text, context.provenance))


async def _posted_name(context: Context) -> str:
    """The name the posted line gives its task or goal, as it may be posted. A person or a model wrote it, so it goes
    through the same stages as any text for this destination, as a title: its credentials redacted when redaction
    is on, and its length cut. "" when it has none, and the line names the id."""
    from meta_harness.outbound import prepare

    what, ident = provenance.subject(context.provenance)
    # With no console page to link to, the line names the id, so there is no name to read.
    name = await names.of(what, ident) if ident and console_links.address() else ""
    if not name:
        return ""
    written = provenance.as_written(name)
    return str(await prepare(written, Context(context.destination, TITLE, PERSON, redact=context.redact)))


STAGES: tuple[Stage, ...] = (Redact(), Deslop(), Inert(), Fit(), Stamp())
