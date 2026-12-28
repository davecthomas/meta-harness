# Created by Muxxy in run t-a5f7257a7c80:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

# Created by Muxxy in run t-a5f7257a7c80:run-1.

"""The Overview, needs, next steps and spec routes say what they do, and the spec's text routes say they do not."""

from meta_harness import spoken
from test_spoken_routes import every_route

TEXT_ROUTES = {"/v1/repos/{owner}/{name}/spec-files/text", "/v1/goals/{goal_id}/spec"}


def _entries() -> dict[str, spoken.Spoken | spoken.Unspoken | None]:
    return {route.path: spoken._entry_of(route) for _, route in every_route() if "GET" in (route.methods or set())}


def test_the_routes_that_return_a_files_text_are_unspoken() -> None:
    found = _entries()
    for path in TEXT_ROUTES:
        assert isinstance(found[path], spoken.Unspoken), path


def test_the_listing_of_spec_files_is_spoken() -> None:
    assert isinstance(_entries()["/v1/repos/{owner}/{name}/spec-files"], spoken.Spoken)


def test_the_overview_ask_is_a_question() -> None:
    [entry] = [spoken._entry_of(route) for _, route in every_route() if route.path == "/v1/overview/ask"]
    assert isinstance(entry, spoken.Spoken) and entry.question


def test_draft_from_spec_is_still_a_question() -> None:
    [entry] = [spoken._entry_of(route) for _, route in every_route() if route.path == "/v1/goals/draft-from-spec"]
    assert isinstance(entry, spoken.Spoken) and entry.question
