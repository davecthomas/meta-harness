"""The privacy policy and the terms of service are the sysadmin's to write in the console
(planner/public_pages.py), and anyone may read them."""

import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from meta_harness import db
from meta_harness.planner import public_pages
from meta_harness.planner.service import create_app

from .test_planner import OPERATOR, Events, FakeTasks, FakeTracker, _no_title, migrated, registry  # noqa: F401


def test_the_text_is_drawn_as_headings_lists_bold_and_links_and_nothing_typed_into_it_runs():
    drawn = public_pages.render(
        "# Privacy\n\nOne **bold** line\nthat goes on.\n\n- a\n- b\n\n1. first\n\n"
        "[site](https://example.com) [mail](mailto:a@example.com) [here](/terms) [bad](javascript:alert(1))\n\n"
        "<script>alert(1)</script>"
    )

    assert "<h1>Privacy</h1>" in drawn and "<p>One <b>bold</b> line that goes on.</p>" in drawn
    assert "<ul>\n<li>a</li>\n<li>b</li>\n</ul>" in drawn and "<ol>\n<li>first</li>\n</ol>" in drawn
    assert '<a href="https://example.com">site</a>' in drawn and '<a href="mailto:a@example.com">mail</a>' in drawn
    assert '<a href="/terms">here</a>' in drawn
    # A link that would run something stays as typed, and a tag is shown, not obeyed.
    assert "javascript" in drawn and 'href="javascript' not in drawn
    assert "<script>" not in drawn and "&lt;script&gt;" in drawn


def test_a_page_names_muxxy_shows_its_text_and_links_to_the_other_page_and_to_sign_in():
    page = public_pages.document("privacy", public_pages.PRIVACY, "2026-11-29T10:00:00+00:00")

    assert "<title>Muxxy: Privacy policy</title>" in page and "<h1>Privacy policy</h1>" in page
    assert '<a href="/terms">Terms of service</a>' in page and '<a href="/">Sign in to Muxxy</a>' in page
    assert "Last updated 2026-11-29" in page
    # The tagline sits straight under the name, before the page's own text.
    said = '<p class="tagline">The Open Meta-Harness for Converting Ideas to Deployed Code, at Scale</p>'
    assert page.index("<b>Muxxy</b></header>" + said) < page.index("<h1>Privacy policy</h1>")
    assert "Last updated" not in public_pages.document("terms", public_pages.TERMS)


def test_the_pages_mark_and_tab_icon_are_files_the_console_ships():
    """The pages draw their images from the console's public files, so a renamed or missing one is a broken image.
    The mark is the one built for 44 pixels, so its cyan rim shows on the dark theme."""
    page = public_pages.document("terms", public_pages.TERMS)
    shipped = Path(__file__).resolve().parents[2] / "console" / "public"

    named = re.findall(r'(?:src|href)="/([\w.-]+\.(?:png|svg))"', page)
    assert "logo-44.png" in named and "favicon.svg" in named
    for name in named:
        assert (shipped / name).is_file(), f"{name} is not in console/public"


@pytest.fixture
def world():
    with db.connect(autocommit=True) as conn:
        conn.execute("DELETE FROM planner.public_page")
    events = Events()
    app = create_app(
        events, FakeTracker(), FakeTasks(), operator_keys={"op-key": "dave@example.com"}, service_keys={"svc": "edge"},
        sweep_seconds=0, titler=_no_title,
    )  # fmt: skip
    with TestClient(app) as client:
        yield client, events
    with db.connect(autocommit=True) as conn:
        conn.execute("DELETE FROM planner.public_page")


@pytest.mark.db
def test_the_sysadmin_saves_a_page_visitors_see_it_and_can_go_back_to_muxxys_own(world):
    client, events = world
    shipped = {p["name"]: p for p in client.get("/v1/admin/pages", headers=OPERATOR).json()["pages"]}
    assert list(shipped) == ["privacy", "terms"]
    assert shipped["privacy"]["shipped"] is True and shipped["privacy"]["body"] == public_pages.PRIVACY
    assert shipped["terms"]["path"] == "/terms"

    saved = client.put("/v1/admin/pages/privacy", json={"body": "# Ours\n\nWe keep your email. "}, headers=OPERATOR)

    assert saved.status_code == 200, saved.text
    assert saved.json()["shipped"] is False and saved.json()["saved_by"] == "dave@example.com"
    assert saved.json()["body"] == "# Ours\n\nWe keep your email.\n"
    assert ("public_page_changed", {"name": "privacy", "shipped": False}) in events.events
    # The edge reads the page for anyone, with its service key.
    seen = client.get("/v1/pages/privacy", headers={"Authorization": "Bearer svc"}).json()["html"]
    assert "<h1>Ours</h1>" in seen and "We keep your email." in seen and "Last updated" in seen
    # The other page is still Muxxy's own.
    assert (
        "<h1>Terms of service</h1>"
        in client.get("/v1/pages/terms", headers={"Authorization": "Bearer svc"}).json()["html"]
    )

    back = client.delete("/v1/admin/pages/privacy", headers=OPERATOR).json()
    assert back["shipped"] is True and back["body"] == public_pages.PRIVACY
    assert ("public_page_changed", {"name": "privacy", "shipped": True}) in events.events
    before = len(events.events)
    client.delete("/v1/admin/pages/privacy", headers=OPERATOR)
    assert len(events.events) == before


@pytest.mark.db
def test_a_preview_draws_unsaved_text_and_saves_nothing_and_a_bad_save_says_what_to_do(world):
    client, _ = world

    drawn = client.post("/v1/admin/pages/terms/preview", json={"body": "# Draft"}, headers=OPERATOR)

    assert drawn.status_code == 200 and "<h1>Draft</h1>" in drawn.json()["html"]
    assert client.get("/v1/admin/pages", headers=OPERATOR).json()["pages"][1]["shipped"] is True
    empty = client.put("/v1/admin/pages/terms", json={"body": "   "}, headers=OPERATOR)
    assert empty.status_code == 422 and "go back to the text Muxxy ships with" in empty.json()["detail"]
    missing = client.put("/v1/admin/pages/cookies", json={"body": "x"}, headers=OPERATOR)
    assert missing.status_code == 404 and "the pages are privacy, terms" in missing.json()["detail"]
    # Only an admin writes a page.
    refused = client.put("/v1/admin/pages/terms", json={"body": "x"}, headers={**OPERATOR, "X-MH-Role": "user"})
    assert refused.status_code == 403
