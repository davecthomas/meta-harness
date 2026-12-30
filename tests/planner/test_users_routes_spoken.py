# Created by Muxxy in run t-5b66e233b973:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""The users routes say what they do, and each spoken route with an email takes it as words."""

from meta_harness import spoken
from test_spoken_routes import apps, entry_of, every_route

UNSPOKEN = {
    ("POST", "/v1/admin/users/{email}/invite-sent"),
    ("POST", "/v1/admin/users/seed"),
    ("POST", "/v1/admin/users/{email}/signed-in"),
}
EMAIL_ROUTES = {
    ("PATCH", "/v1/admin/users/{email}"),
    ("DELETE", "/v1/admin/users/{email}"),
}


def _routes() -> dict[tuple[str, str], object]:
    found: dict[tuple[str, str], object] = {}
    for service, route in every_route():
        if service == "planner":
            for method in route.methods or ():
                found[(method, route.path)] = entry_of(route)
    return found


def _app_entries() -> dict[str, dict]:
    app = apps()["planner"]
    return {one["id"]: one for one in spoken.entries(app, "planner")}


def test_the_routes_only_services_call_are_unspoken_with_a_reason() -> None:
    found = _routes()
    for key in UNSPOKEN:
        assert isinstance(found[key], spoken.Unspoken), key
        assert found[key].why, key  # type: ignore[attr-defined]


def test_each_spoken_email_route_takes_email_as_words_and_is_admin() -> None:
    found = _routes()
    listed = _app_entries()
    for method, path in EMAIL_ROUTES:
        entry = found[(method, path)]
        assert isinstance(entry, spoken.Spoken), path
        assert entry.takes["email"].kind == "words", path
        assert listed[f"{method} {path}"]["admin"] is True, path


def test_the_users_list_and_invite_routes_are_spoken_for_the_admin() -> None:
    found = _routes()
    listed = _app_entries()
    for key in (("GET", "/v1/admin/users"), ("POST", "/v1/admin/users"), ("PUT", "/v1/admin/invite-domains")):
        assert isinstance(found[key], spoken.Spoken), key
        assert listed[f"{key[0]} {key[1]}"]["admin"] is True, key
    assert isinstance(found[("GET", "/v1/admin/invite-domains")], spoken.Spoken)
