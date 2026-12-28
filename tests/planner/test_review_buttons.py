# Created by the meta-harness in run t-4b89a274a817:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""The line under each button of a document review that waits on its owner (said.review_buttons), and the passage and
link each finding of a file carries (document_review.passage_of, link_to)."""

import pytest

from meta_harness import said
from meta_harness.planner import document_review, specs


def _buttons(
    autonomy: str = "standard",
    source: str = "file",
    findings: int = 3,
    blocking: int = 3,
    stops: bool = True,
    answers: int = 0,
):
    return said.review_buttons(findings, blocking, autonomy, source, True, stops, answers)


@pytest.mark.parametrize(
    ("autonomy", "answers", "ends"),
    [
        ("ask", 0, "It waits for you to merge the pull request, then reviews the document again."),
        ("standard", 0, "It waits for you to merge the pull request, then reviews the document again."),
        ("full", 0, "It merges the pull request without asking, then reviews the document again."),
        # Muxxy answers a question itself only on a YOLO goal (document_questions.itself), and the line says how many.
        ("yolo", 0, "It merges the pull request without asking, then reviews the document again."),
        (
            "yolo",
            1,
            "It answers 1 open question itself, merges the pull request without asking, then reviews the document "
            "again.",
        ),
        (
            "yolo",
            2,
            "It answers 2 open questions itself, merges the pull request without asking, then reviews the document "
            "again.",
        ),
    ],
)
def test_improve_says_who_merges_and_how_many_questions_muxxy_answers_itself(
    autonomy: str, answers: int, ends: str
) -> None:
    assert _buttons(autonomy, answers=answers)["improve"] == (
        f"Muxxy edits the document in a pull request that applies all 3 findings, suggestions too. {ends}"
    )


@pytest.mark.parametrize("source", ["file", "upload", ""])
def test_improve_for_a_file_or_an_upload_edits_the_document(source: str) -> None:
    assert _buttons(source=source)["improve"].startswith("Muxxy edits the document in a pull request")


def test_improve_for_an_epic_or_an_issue_edits_the_description() -> None:
    assert _buttons(source="issue")["improve"].startswith("Muxxy edits the description, as a new file, in a pull")


def test_improve_with_one_finding_says_the_finding() -> None:
    assert "applies the finding, suggestions too" in _buttons(findings=1)["improve"]


def test_no_improve_line_when_the_button_is_not_offered() -> None:
    assert "improve" not in said.review_buttons(3, 3, "standard", "file", False, True)


def test_review_again_says_it_reviews_the_document_as_it_is_now() -> None:
    assert _buttons()["review"] == "Muxxy reviews the document as it is now. Use it after you change the document."


def test_accept_ends_the_goal_with_the_problems_open_when_it_stops_after_review() -> None:
    assert _buttons()["accept"] == "The goal ends with 3 problems open."
    assert _buttons(blocking=1)["accept"] == "The goal ends with 1 problem open."


def test_accept_moves_on_to_the_plan_when_the_goal_stops_after_a_later_stage() -> None:
    assert _buttons(stops=False)["accept"] == "The goal moves on to its plan with 3 problems open."


def test_the_blocking_sentence_names_what_blocks_and_no_button() -> None:
    said_so = said.review_waits(3, improve=True)
    assert said_so == (
        "The review of this goal's document found 3 problems that block. Change the document where it lives and "
        "press Review again, or accept it as it is."
    )


TEXT = "# Exports\n\nUsers export CSV.\nOne row per record.\n\nSecond paragraph.\n"
FILE = {"source": specs.FILE, "repo": "o/r", "path": "docs/exports.md"}


def test_a_passage_runs_from_the_line_to_the_end_of_its_paragraph() -> None:
    assert document_review.passage_of(TEXT, 3) == "Users export CSV.\nOne row per record."
    assert document_review.passage_of(TEXT, 99) == ""


def test_a_file_finding_links_to_the_reviewed_commit_at_its_passages_lines() -> None:
    read_from, at = (
        "o/r docs/exports.md at commit abc123def456",
        "https://github.com/o/r/blob/abc123def456/docs/exports.md",
    )
    passage = document_review.passage_of(TEXT, 3)
    assert document_review.link_to(FILE, read_from, 3, passage) == f"{at}?plain=1#L3-L4"
    assert document_review.link_to(FILE, read_from, 3) == f"{at}?plain=1#L3", "no passage: the line alone"
    assert document_review.link_to(FILE, read_from, None) == f"{at}?plain=1"


def test_a_document_that_is_not_a_file_has_no_link() -> None:
    assert document_review.link_to({"source": specs.ISSUE, "ref": "github:o/r#1"}, "github:o/r#1", 3) == ""
    assert document_review.link_to(FILE, "o/r docs/exports.md", 3) == ""
