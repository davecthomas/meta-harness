# Created by Muxxy in run t-43236ee8b624:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""The keys, GitHub, speech, public pages and invite email routes say what they do."""

from meta_harness import spoken
from test_spoken_routes import entry_of, every_route

# Routes that take a key, a token or a code, or that only services call, or that a person uses on a page.
UNSPOKEN = {
    ("PUT", "/v1/me/keys/{provider}"),
    ("DELETE", "/v1/me/keys/{provider}"),
    ("GET", "/v1/payer"),
    ("POST", "/v1/github/connect"),
    ("POST", "/v1/github/connection"),
    ("PUT", "/v1/github/connection/owners"),
    ("POST", "/v1/me/speech"),
    ("PUT", "/v1/admin/invite-email"),
}
PAGES = {
    ("GET", "/v1/admin/pages"),
    ("PUT", "/v1/admin/pages/{name}"),
    ("DELETE", "/v1/admin/pages/{name}"),
    ("POST", "/v1/admin/pages/{name}/preview"),
    ("GET", "/v1/pages/{name}"),
}
SPOKEN = {
    ("GET", "/v1/me/keys"),
    ("GET", "/v1/github/connection"),
    ("DELETE", "/v1/github/connection"),
    ("GET", "/v1/me/speech"),
    ("GET", "/v1/admin/invite-email"),
    ("DELETE", "/v1/admin/invite-email"),
}
# The page each reason that concerns a key or a token must name.
SECRET_PAGES = {
    ("PUT", "/v1/me/keys/{provider}"): "keys page",
    ("DELETE", "/v1/me/keys/{provider}"): "keys page",
    ("POST", "/v1/github/connection"): "GitHub page",
}


def _entries() -> dict[tuple[str, str], object]:
    found: dict[tuple[str, str], object] = {}
    for service, route in every_route():
        if service == "planner":
            for method in route.methods or ():
                found[(method, route.path)] = entry_of(route)
    return found


def test_the_routes_that_take_secrets_or_serve_services_are_unspoken() -> None:
    found = _entries()
    for key in UNSPOKEN:
        assert isinstance(found[key], spoken.Unspoken), key


def test_every_public_pages_route_is_unspoken() -> None:
    found = _entries()
    for key in PAGES:
        assert isinstance(found[key], spoken.Unspoken), key


def test_the_routes_that_say_something_are_spoken() -> None:
    found = _entries()
    for key in SPOKEN:
        assert isinstance(found[key], spoken.Spoken), key


def test_every_secret_reason_names_its_page() -> None:
    found = _entries()
    for key, page in SECRET_PAGES.items():
        assert page in found[key].why, key  # type: ignore[attr-defined]
