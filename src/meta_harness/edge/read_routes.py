"""Safe names for the reads behind the edge's single `/v1/{rest:path}` route.

Only a template can reach stdout. A private value can look like a word, even a word used on another
route. Match the whole path, with literal routes first. The route test checks the services' declarations.
"""

from starlette.routing import compile_path

from meta_harness.edge import slow

# Keep the same set on every instance, regardless of request order. A new route beyond the limit or one
# missing during a rolling deploy has no attribution. Neither it nor a scan can displace a known route.
READS = (
    "/v1/activity",
    "/v1/activity/merged",
    "/v1/admin/cloud",
    "/v1/admin/deploys",
    "/v1/admin/invite-domains",
    "/v1/admin/invite-email",
    "/v1/admin/logs",
    "/v1/admin/pages",
    "/v1/admin/users",
    "/v1/admin/users/{id}/trust",
    "/v1/conditions",
    "/v1/conditions/everywhere",
    "/v1/config",
    "/v1/config/ai-models",
    "/v1/config/catalog",
    "/v1/config/classifiers",
    "/v1/config/embedding-models",
    "/v1/config/images",
    "/v1/config/images/programs",
    "/v1/config/models",
    "/v1/config/skills/source",
    "/v1/config/tools",
    "/v1/config/{kind}",
    "/v1/config/{kind}/versions",
    "/v1/costs",
    "/v1/costs/goals",
    "/v1/costs/harnesses",
    "/v1/costs/scale",
    "/v1/costs/scale/now",
    "/v1/costs/scale/servers",
    "/v1/display",
    "/v1/events",
    "/v1/events/tail",
    "/v1/github/connection",
    "/v1/goals",
    "/v1/goals/budget-ceiling",
    "/v1/goals/types",
    "/v1/goals/{id}",
    "/v1/goals/{id}/acts-as",
    "/v1/goals/{id}/cancel-effects",
    "/v1/goals/{id}/change",
    "/v1/goals/{id}/document-review",
    "/v1/goals/{id}/issues",
    "/v1/goals/{id}/left-open",
    "/v1/goals/{id}/left-out",
    "/v1/goals/{id}/narrative",
    "/v1/goals/{id}/next-steps",
    "/v1/goals/{id}/plan",
    "/v1/goals/{id}/plan/earlier",
    "/v1/goals/{id}/plan/versions",
    "/v1/goals/{id}/plan/versions/{version}",
    "/v1/goals/{id}/removed",
    "/v1/goals/{id}/spec",
    "/v1/goals/{id}/spend",
    "/v1/goals/{id}/unstick",
    "/v1/goals/{id}/updates",
    "/v1/kill-switch",
    "/v1/labels",
    "/v1/limits",
    "/v1/me",
    "/v1/me/connections",
    "/v1/me/defaults",
    "/v1/me/keys",
    "/v1/me/notices",
    "/v1/me/settings",
    "/v1/me/speech",
    "/v1/me/talk",
    "/v1/me/talk/log",
    "/v1/me/trust",
    "/v1/needs",
    "/v1/outside",
    "/v1/overview/narrative",
    "/v1/overview/personas",
    "/v1/overview/report",
    "/v1/overview/spend-today",
    "/v1/performance",
    "/v1/performance/series",
    "/v1/pulls/{id}/attempts",
    "/v1/pulls/{id}/checks",
    "/v1/pulls/{id}/diff",
    "/v1/repos",
    "/v1/repos/available",
    "/v1/repos/health",
    "/v1/repos/reachable",
    "/v1/repos/{owner}/{name}/checks",
    "/v1/repos/{owner}/{name}/issues",
    "/v1/repos/{owner}/{name}/pulls",
    "/v1/repos/{owner}/{name}/spec-files",
    "/v1/repos/{owner}/{name}/spec-files/text",
    "/v1/reviewers",
    "/v1/search",
    "/v1/supervisor",
    "/v1/supervisor/remedies",
    "/v1/sysadmin/health",
    "/v1/sysadmin/health-assignee",
    "/v1/sysadmin/health-brief",
    "/v1/sysadmin/health-preview",
    "/v1/sysadmin/health/events",
    "/v1/sysadmin/self-healing",
    "/v1/sysadmin/users",
    "/v1/sysadmin/users/activity",
    "/v1/tasks",
    "/v1/tasks/{id}",
    "/v1/tasks/{id}/approval",
    "/v1/tasks/{id}/reviews",
    "/v1/tasks/{id}/spend",
    "/v1/tasks/{id}/workflow-change",
    "/v1/trackers",
    "/v1/trackers/issues/find",
    "/v1/trackers/issues/list",
    "/v1/trackers/issues/search",
    "/v1/trackers/stuck-follow-ups",
    "/v1/trackers/{scheme}/choices/{setting}",
    "/v1/trackers/{scheme}/pickup",
    "/v1/version",
    "/v1/version/gateway",
)

_LITERAL = {name: i for i, name in enumerate(READS) if "{" not in name}
_DYNAMIC = [(compile_path(name)[0], name, i) for i, name in enumerate(READS) if "{" in name]


def route_of(path: str) -> str:
    """Name a GET under /v1, including a redirect to the same route without its final slash."""
    path = path.removesuffix("/")
    if path in _LITERAL:
        return path if _LITERAL[path] < slow.MOST_PAGES else slow.OTHER
    for pattern, name, index in _DYNAMIC:
        if pattern.fullmatch(path):
            return name if index < slow.MOST_PAGES else slow.OTHER
    return slow.OTHER
