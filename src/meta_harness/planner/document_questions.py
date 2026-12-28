"""What a goal's document asks its author: each open question of its review, with the buttons that answer it.

A review ends a finding with a question when only the author can choose, and may offer the answers with what each
changes, which is best and why (document_review.py). A question whose reviewer offered none gets answers Muxxy writes
from its evidence, none of them the best (outbound/findings.py worded). `question` gives it the shape a plan's question
has (plan_questions.py), so one component draws both, and the goal's needs carry the first that waits on its owner
(stages.Review.asks, actions.ANSWER_DOCUMENT).

An answer is kept on its finding (review_run.answer): which option or the words typed, who gave it, and after which
review. The document's next fix writes it into the document (document_improve.applies). A person's comes from
POST /v1/goals/{id}/document-review/answers (`answer`). On a YOLO goal Muxxy answers by itself, as the fix is filed,
each question whose best answer keeps everything the document promises (`itself`, `answer_itself`), and never one whose
answers it wrote. Either is recorded the same way and told with the same event.
"""

from datetime import UTC, datetime
from typing import Any

from meta_harness import errors, outbound, said
from meta_harness.outbound import findings as plain_lines
from meta_harness.planner import document_fix, document_review, plan_questions, review_run
from meta_harness.planner.yolo import YOLO

# The kind of question this is, and what a button that answers it with one of its options does (the console's
# features/goals/QuestionButtons.tsx). The one that opens the field is a plan question's (plan_questions.WRITE).
KIND, CHOOSE = "document", "choose_answer"


def best(finding: dict[str, Any]) -> dict[str, Any] | None:
    """The answer the review recommends, or None when it recommends none."""
    offered, place = finding.get("options") or [], finding.get("recommended")
    return offered[place - 1] if place and place <= len(offered) else None


def itself(goal: dict[str, Any], findings: list[dict[str, Any]], tried: set[str]) -> list[dict[str, Any]]:
    """Of these findings, the open questions Muxxy answers itself: on a YOLO goal, each whose best answer keeps
    everything the document promises. Any other cuts scope or offers no such answer, so it waits on the goal's owner,
    and so does one a fix was given before (tried: document_fix.tried), since that answer did not settle it."""
    if goal.get("autonomy") != YOLO:
        return []
    return [
        f
        for f in review_run.asked(findings)
        if f.get("change") and (one := best(f)) and one["keeps"] and not review_run.ids_of(f) & tried
    ]


def waiting(goal: dict[str, Any], findings: list[dict[str, Any]], tried: set[str]) -> list[dict[str, Any]]:
    """Of these findings, the open questions that wait on the goal's owner: those Muxxy does not answer itself."""
    own = [f["id"] for f in itself(goal, findings, tried)]
    return [f for f in review_run.asked(findings) if f["id"] not in own]


def question(finding: dict[str, Any], autonomy: str) -> dict[str, Any]:
    """An open question as the goal's page and its needs draw it: the problem and the choice in plain words, else what
    the reviewer wrote, a button for each answer with what it changes, and one that opens a field. The answer the review
    recommends comes first, marked, with why. autonomy: the goal's, for what happens next (said.answer_note)."""
    lines = plain_lines.of(finding, review_run.evidence(finding))
    says = [lines.problem, lines.fix] if lines.problem and lines.fix else [finding["says"], finding.get("change")]
    why = finding.get("recommended_why")
    mark = {"recommended": True, **({"why": why} if why else {})}
    offered = list(enumerate(finding.get("options") or [], start=1))
    offered.sort(key=lambda each: each[0] != finding.get("recommended"))
    buttons = [
        {"action": CHOOSE, "label": one["answer"], "option": n, "changes": one["changes"]}
        | (mark if n == finding.get("recommended") else {})
        for n, one in offered
    ]
    buttons.append({"action": plan_questions.WRITE, "label": plan_questions.ELSE if offered else said.ANSWER_IT})
    return {
        "key": f"{KIND}:{finding['id']}",
        "kind": KIND,
        "says": outbound.as_written(" ".join(str(part).strip() for part in says if part)),
        "finding": finding["id"],
        "links": [],
        "buttons": outbound.as_written(buttons),
        "send": said.SEND_ANSWER,
        "note": said.answer_note(autonomy),
    }


def answerer(goal_id: str) -> str:
    """The person who answered a question of the goal's document that no fix has written into it yet, or ""."""
    for finding in review_run.answered(review_run.findings_of(document_review.rows(goal_id))):
        if finding["answer"]["by"] == document_review.PERSON:
            return str(finding["answer"]["who"])
    return ""


def answer(goal_id: str, finding_id: str, option: int | None, words: str, who: str, events: Any) -> None:
    """Records the answer a person gave an open question of the goal's document: one of its options, by its number, or
    their own words.

    Raises:
        errors.NotThere: The document's review has no such finding.
        errors.YoursToFix: They gave both, or neither, or an option the question does not have.
        errors.NotNow: The finding is no open question, or it has an answer.
    """
    words = words.strip()
    if (option is None) == (not words):
        raise errors.YoursToFix(said.ANSWER_ONE)
    rows = document_review.rows(goal_id)
    named = [f for f in review_run.findings_of(rows) if finding_id in review_run.ids_of(f)]
    if not named:
        raise errors.NotThere(said.NO_SUCH_QUESTION)
    finding = named[-1]
    if not review_run.asked([finding]):
        raise errors.NotNow(said.QUESTION_SETTLED)
    offered = len(finding.get("options") or [])
    if option is not None and not 1 <= option <= offered:
        raise errors.YoursToFix(said.no_such_option(option, offered))
    if not _record(goal_id, rows, finding, option, words, document_review.PERSON, who, events):
        raise errors.NotNow(said.QUESTION_SETTLED)


def answer_itself(goal: dict[str, Any], events: Any) -> None:
    """Records Muxxy's own answer to each question it answers itself (`itself`): the best one."""
    rows = document_review.rows(goal["id"])
    findings = document_review.open_findings(rows)
    for finding in itself(goal, findings, document_fix.tried(goal["id"])):
        option = int(finding["recommended"])
        _record(goal["id"], rows, finding, option, "", document_review.MUXXY, review_run.PLANNER, events)


def _record(
    goal_id: str,
    rows: list[dict],
    finding: dict[str, Any],
    option: int | None,
    words: str,
    by: str,
    who: str,
    events: Any,
) -> bool:
    """Keeps the answer on its finding, with the round of the newest review, and tells it. Returns whether it was
    kept."""
    at = datetime.now(UTC).isoformat()
    given = {"option": option, "words": words, "by": by, "who": who, "round": int(rows[-1]["round"]), "at": at}
    if not review_run.answer(document_review.DOCUMENT, goal_id, finding["id"], given):
        return False
    events.emit(
        "document_question_answered",
        {"goal_id": goal_id, "finding_id": finding["id"], "option": option, "answered_by": by},
        actor=who,
        tags={"goal_id": goal_id},
    )
    return True
