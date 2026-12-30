# Created by Muxxy in run t-b4f9fae3b9dd:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""The configuration and pickup routes say what they do."""

from meta_harness import spoken
from test_spoken_routes import apps, entry_of, every_route

KIND_ROUTES = {
    ("GET", "/v1/config/{kind}"),
    ("GET", "/v1/config/{kind}/versions"),
    ("PUT", "/v1/config/{kind}"),
    ("POST", "/v1/config/{kind}/rollback"),
}
PICKUP = ("GET", "/v1/trackers/{scheme}/pickup")


def _routes() -> dict[tuple[str, str], object]:
    found: dict[tuple[str, str], object] = {}
    for service, route in every_route():
        if service == "planner":
            for method in route.methods or ():
                found[(method, route.path)] = entry_of(route)
    return found


def test_the_pickup_route_takes_scheme_as_a_choice_and_project_as_words() -> None:
    entry = _routes()[PICKUP]
    assert isinstance(entry, spoken.Spoken)
    assert entry.takes["scheme"].kind == "choice"
    assert {one.value for one in entry.takes["scheme"].choices} == {"github", "jira"}
    assert entry.takes["project"].kind == "words"


def test_the_kind_routes_are_unspoken_and_name_the_page_to_use() -> None:
    found = _routes()
    for key in KIND_ROUTES:
        entry = found[key]
        assert isinstance(entry, spoken.Unspoken), key
        assert "Configuration page" in entry.why, key


def test_the_pickup_route_is_listed_for_the_planner() -> None:
    listed = {one["id"] for one in spoken.entries(apps()["planner"], "planner")}
    assert "GET /v1/trackers/{scheme}/pickup" in listed
