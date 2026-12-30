# Created by Muxxy in run t-28a9be212f3d:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""The System health, user statistics, outside, reach, repo health and lessons routes say what they do."""

from meta_harness import spoken
from test_spoken_routes import apps, every_route

SIGNATURE_ROUTES = {
    ("POST", "/v1/sysadmin/health/{signature}/file"),
    ("POST", "/v1/sysadmin/health/{signature}/send"),
    ("POST", "/v1/sysadmin/health/{signature}/dismiss"),
    ("POST", "/v1/sysadmin/health/{signature}/undismiss"),
    ("PUT", "/v1/sysadmin/health/{signature}/kind"),
}
# The access table gives the sysadmin alone the change level of System health.
SYSADMIN_ONLY = SIGNATURE_ROUTES
EVERYONE = {("GET", "/v1/sysadmin/health-brief"), ("GET", "/v1/sysadmin/users")}


def _entries() -> dict[tuple[str, str], dict]:
    return {(one["method"], one["path"]): one for one in spoken.entries(apps()["planner"], "planner")}


def test_each_signature_route_takes_the_problem_as_words() -> None:
    found = _entries()
    for key in SIGNATURE_ROUTES:
        assert found[key]["takes"]["signature"] == {"kind": "words"}, key


def test_the_sysadmins_health_routes_are_marked_admin() -> None:
    found = _entries()
    for key in SYSADMIN_ONLY:
        assert found[key]["admin"], key


def test_the_brief_and_user_statistics_every_role_reads_are_not_admin() -> None:
    found = _entries()
    for key in EVERYONE:
        assert not found[key]["admin"], key


def test_the_lessons_routes_a_run_calls_are_unspoken() -> None:
    wanted = {"/v1/repo-guidance/seen", "/v1/repo-guidance/take"}
    seen = {route.path for _, route in every_route() if isinstance(spoken._entry_of(route), spoken.Unspoken)}
    assert wanted <= seen
