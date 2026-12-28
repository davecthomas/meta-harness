# Created by Muxxy in run t-b5d7b1818e5f:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""The costs routes say what they do."""

from meta_harness import spoken
from test_spoken_routes import apps, every_route

ROUTES = {
    ("GET", "/v1/costs"),
    ("GET", "/v1/costs/goals"),
    ("GET", "/v1/costs/harnesses"),
    ("GET", "/v1/costs/scale"),
    ("GET", "/v1/costs/scale/now"),
    ("GET", "/v1/costs/scale/servers"),
    ("POST", "/v1/costs/harvest"),
    ("POST", "/v1/costs/sizes"),
}
UNSPOKEN = {("POST", "/v1/costs/sizes")}
# The access table gives these areas to the sysadmin alone. Scale and cost is read by other roles.
SYSADMIN_ONLY = {
    ("POST", "/v1/costs/harvest"),
    ("GET", "/v1/costs/harnesses"),
}


def _entries() -> dict[tuple[str, str], dict]:
    return {(one["method"], one["path"]): one for one in spoken.entries(apps()["planner"], "planner")}


def test_every_costs_route_has_an_entry() -> None:
    found = {
        (method, route.path): spoken._entry_of(route)
        for _, route in every_route()
        for method in route.methods or ()
        if route.path.startswith("/v1/costs") and method not in {"HEAD", "OPTIONS"}
    }
    # by_hand.py adds POST /v1/costs/scale/servers, which has its own entry.
    assert ROUTES <= set(found)
    assert all(entry is not None for entry in found.values())
    assert UNSPOKEN <= {key for key, entry in found.items() if isinstance(entry, spoken.Unspoken)}


def test_the_routes_the_table_gives_the_sysadmin_alone_are_admin() -> None:
    found = _entries()
    for key in SYSADMIN_ONLY:
        assert found[key]["admin"], key


def test_the_costs_every_role_reads_are_not_admin() -> None:
    found = _entries()
    for key in (("GET", "/v1/costs"), ("GET", "/v1/costs/goals"), ("GET", "/v1/costs/scale")):
        assert not found[key]["admin"], key
