# Created by Muxxy in run t-af42222cd08d:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""Every route of the edge a person can call, but /health, has no words and says why."""

from meta_harness import spoken
from meta_harness.edge.app import create_app


def test_every_edge_route_but_health_is_unspoken_with_a_reason() -> None:
    routes = [one for one in spoken.api_routes(create_app()) if spoken.callable(one) and one.path != "/health"]
    assert routes
    for route in routes:
        entry = (route.openapi_extra or {}).get(spoken.KEY)
        assert isinstance(entry, spoken.Unspoken) and entry.why.strip(), route.path


def test_the_proxy_and_the_page_route_are_among_them() -> None:
    paths = {one.path for one in spoken.api_routes(create_app())}
    assert {"/v1/{rest:path}", "/{path:path}", "/auth/google", "/privacy"} <= paths
