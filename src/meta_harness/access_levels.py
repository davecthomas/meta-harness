"""Each role's level for each area of Muxxy: the one table that decides access (docs/technical-design.md, "Users").

A person's level for a thing is one of four, each holding the ones before it:

- none: they never see it, and it answers as if it did not exist;
- read: they see it and change nothing;
- approve: read, and they approve a pull request that waits for them (its merge, or a workflow change's push);
- change: they do everything the thing offers.

The role is the console user's: `admin` (the sysadmin), `muxxy_dev` or `user` (planner/users.py). The table holds the
goals' areas, which `owners.py` tells apart for whoever asks, and every other area: each configuration kind, Muxxy
Health, the users, the costs and the rest of the console. A sysadmin reads every area but the deployment's
credentials, and changes each that has a change. An area is none to the other roles for one of six reasons, said
beside it: it holds a credential, it shows another person (People), it maps the deployment for an attacker (Probe), it
serves only an area that is none to them (Follows), it sets the bar Muxxy measures them against (Measure), or it is
about the harness profiles, which a user meets nowhere else (Profiles). Every other area they read: a setting that
shapes someone's work explains what they see, and no setting holds a credential.

Each request names its area by its path (`asks`), and its method says the level it needs: a read for a GET and a
change for any other, but for the few requests listed below. The edge and each service ask this module the same
question of the same path (auth.table_refusal), so the two never disagree. A new role, or a new level for a role, is
one line here.
"""

from __future__ import annotations

# The roles, as the edge sends them (X-MH-Role) and the users' store keeps them (planner/users.py ROLES).
ADMIN, MUXXY_DEV, USER = "admin", "muxxy_dev", "user"
ROLES = (ADMIN, MUXXY_DEV, USER)

# The levels, lowest first: each holds the ones before it.
NONE, READ, APPROVE, CHANGE = "none", "read", "approve", "change"
LEVELS = (NONE, READ, APPROVE, CHANGE)

# The goals' areas. A person's own goal (OWN_GOAL). A goal Muxxy runs on itself: the Self-healing system goal and
# System health's goals (SYSTEM_GOAL, `audience` sysadmin, owned by `system`). A goal on Muxxy's own repo that another
# person owns, a Muxxy dev or an admin (TEAM_GOAL): the devs work on that repo together. Anyone else's goal
# (OTHERS_GOAL).
OWN_GOAL, SYSTEM_GOAL, TEAM_GOAL, OTHERS_GOAL = "own_goal", "system_goal", "team_goal", "others_goal"
GOAL_AREAS = (OWN_GOAL, SYSTEM_GOAL, TEAM_GOAL, OTHERS_GOAL)

# The configuration kinds (config/kinds.py KINDS), one area each by the kind's name, its version history and notes
# included: the Configuration page and the Repos page's Settings tab. A kind the table does not name is UNLISTED.
CONFIG_KINDS = (
    "ai_models",
    "tiers",
    "profiles",
    "skills",
    "repos",
    "trackers",
    "planning",
    "task_policy",
    "trust",
    "system_health",
    "other_harnesses",
    "machine_prices",
    "advanced",
)

# The other areas.
HEALTH = "health"
HEALTH_SWITCH = "health_switch"
HEALTH_BRIEF = "health_brief"
LOGS = "logs"
REVIEWERS = "reviewers"
KILL_SWITCH = "kill_switch"
VERSION = "version"
DEPLOYS = "deploys"
CLOUD = "cloud"
GETTING_STARTED = "getting_started"
USERS = "users"
USER_STATISTICS = "user_statistics"
USER_ACTIVITY = "user_activity"
INFORMS = "informs"
INVITES = "invites"
PUBLIC_PAGES = "public_pages"
AUDIT_CHANGES = "audit_changes"
AUDIT_USERS = "audit_users"
COSTS = "costs"
SCALE = "scale"
HARNESS_COMPARISON = "harness_comparison"
REPOS_AVAILABLE = "repos_available"
CREDENTIALS = "credentials"
# A path under /v1/admin or /v1/sysadmin, or a configuration kind, that the table does not name: a route added
# without its row. Only the sysadmin reaches it, as every such path once was, until its row says otherwise.
UNLISTED = "unlisted"


def _row(admin: str, muxxy_dev: str = NONE, user: str = NONE) -> dict[str, str]:
    """One area's level for each role."""
    return {ADMIN: admin, MUXXY_DEV: muxxy_dev, USER: user}


TABLE: dict[str, dict[str, str]] = {
    OWN_GOAL: _row(CHANGE, CHANGE, CHANGE),
    SYSTEM_GOAL: _row(CHANGE, READ),
    TEAM_GOAL: _row(APPROVE, APPROVE),
    OTHERS_GOAL: _row(READ),
    # Which model runs each job and which a user may pick (with /v1/config/ai-models). Profiles: it names each coding
    # model with the profile it runs on. A user picks their coding models in Settings, which reads the choices from
    # GET /v1/me/defaults and the prices from GET /v1/config/catalog, both open to every user.
    "ai_models": _row(CHANGE, READ),
    # Which profile and model a task of each difficulty runs on. Profiles.
    "tiers": _row(CHANGE, READ),
    # What an agent may use and how long it may run. Profiles.
    "profiles": _row(CHANGE, READ),
    # The instructions an agent loads. Profiles: the page says which profiles load each skill.
    "skills": _row(CHANGE, READ),
    # Every registered repo, which GET /v1/repos lists to every user, and its checks, which /v1/me/defaults gives.
    "repos": _row(CHANGE, READ, READ),
    # The trackers users pick projects from. Its sign-in is the deployment's MH_JIRA_EMAIL and MH_JIRA_TOKEN, never in
    # the document (trackers/base.py).
    "trackers": _row(CHANGE, READ, READ),
    # The planner's voice and spend limits. Settings shows part of it.
    "planning": _row(CHANGE, READ, READ),
    # The limits on a person's tasks: how many run at once, what each may spend, who reviews them, which autonomy
    # levels a goal may take.
    "task_policy": _row(CHANGE, READ, READ),
    # Measure: the numbers that decide a Muxxy dev's trust level (config/trust.py). A dev who knew them could
    # steer their own level.
    "trust": _row(CHANGE),
    # Follows: it decides only System health's goals, which a user does not see. A Muxxy dev reads those goals.
    "system_health": _row(CHANGE, READ),
    # Follows: it feeds only the comparison with other harnesses.
    "other_harnesses": _row(CHANGE),
    # The price list Scale and cost counts with: Google Cloud's public prices.
    "machine_prices": _row(CHANGE, READ, READ),
    # Spend caps, planning limits, run limits and timing that shape a person's tasks, such as the disk limit a task
    # stopped at (config/advanced.py). None holds a credential.
    "advanced": _row(CHANGE, READ, READ),
    # Muxxy Health's problems (/v1/sysadmin/health, its Events part, assignee and preview). People: a problem is a
    # logged warning or error and may name other users' goals, repos and accounts; a Muxxy dev reads one before
    # steering the goal that fixes it. Filing, sending, dismissing and setting a problem's kind are changes.
    HEALTH: _row(CHANGE, READ),
    # The cleanup includes every user's repair history and changes who can act on it.
    HEALTH_SWITCH: _row(CHANGE),
    # What is wrong with Muxxy and how far its fix is (/v1/sysadmin/health-brief, health/brief.py): counts and states,
    # with no line that was logged and no goal, task, repo or person, so it shows nobody.
    HEALTH_BRIEF: _row(READ, READ, READ),
    # People and Probe: every user's requests and model calls, and any credential that slipped past redaction. A Muxxy
    # dev reads a problem's lines on Muxxy Health.
    LOGS: _row(READ),
    # Reviewer findings (/v1/reviewers): the route counts only the tasks the asker reads and whose spend they see
    # (tasks/store.py readable_figures), so each reader sees their own, and a Muxxy dev the system goals' too.
    REVIEWERS: _row(READ, READ, READ),
    # The kill switch (/v1/kill-switch): the banner says it is on and who can lift it.
    KILL_SWITCH: _row(CHANGE, READ, READ),
    # Deploys: the version and commit a person runs (GET /v1/version), which main's public history explains, and the
    # HTTP Gateway's version (GET /v1/version/gateway), whose repo is public too.
    VERSION: _row(READ, READ, READ),
    # Deploys: the version, the commit and the edge's revision (/v1/admin/deploys). The repo and its deploy runs are
    # public, and every page's footer shows the version and commit.
    DEPLOYS: _row(READ, READ, READ),
    # The Google Cloud page: the deployment's project, region and zone (/v1/admin/cloud). Probe: links into the VM, Logs
    # Explorer and Secret Manager, which only the project's own access opens.
    CLOUD: _row(READ),
    # Getting started: the deployment's steps. Each is something only a sysadmin can do, and a reader is never asked to
    # do what they cannot. The Overview builds it from reads of their own, so it has no path: the console reads its
    # level in GET /v1/me.
    GETTING_STARTED: _row(READ),
    # Users (/v1/admin/users): who may sign in, each role, who invited them. People.
    USERS: _row(CHANGE),
    # User statistics (/v1/sysadmin/users): the totals and how full the sandboxes are, and a row for each user with
    # their sign-in, goal and task counts, spend, key providers and GitHub login. Only a reader of the users (USERS)
    # gets everyone's row. Anyone else gets their own.
    USER_STATISTICS: _row(READ, READ, READ),
    # User activity (/v1/sysadmin/users/activity). People: each user's use of Muxxy over time.
    USER_ACTIVITY: _row(READ),
    # What informs a sysadmin in their Inbox (/v1/sysadmin/informs, planner/informs.py). People: a user's first
    # sign-in, and the deployment's own news.
    INFORMS: _row(CHANGE),
    # Invite domains and invite email (/v1/admin/invite-domains, /v1/admin/invite-email): who can be invited and what
    # they are told. Every invitee gets the email.
    INVITES: _row(CHANGE, READ, READ),
    # Privacy and terms (/v1/admin/pages): published to everyone at /privacy and /terms.
    PUBLIC_PAGES: _row(CHANGE, READ, READ),
    # Audit, changes by people: a configuration saved or rolled back, the kill switch turned on or off. The facts each
    # kind's version history and the banner show. A configuration's row shows only to a reader of its kind (AUDITED).
    AUDIT_CHANGES: _row(READ, READ, READ),
    # Audit, changes by people: a user invited, a role changed, access ended. People.
    AUDIT_USERS: _row(READ),
    # Costs (the Costs page): every user's AI cost and the cloud bill (/v1/costs and /v1/costs/goals beyond a person's
    # own, which Performance shows; /v1/costs/harvest and /v1/costs/sizes). People, and the bill is the deployment's.
    COSTS: _row(CHANGE),
    # Scale and cost (/v1/costs/scale): what Muxxy costs in all with each number of servers, and how many tasks it runs
    # at once, in totals, and each server with how many of its task sandboxes are in use, and the route that adds and
    # removes one (/v1/costs/scale/servers). Who asked for a server, and which tasks are in the task sandboxes or wait
    # for one, show to a reader of the users (USERS).
    SCALE: _row(CHANGE, READ, READ),
    # The comparison with other harnesses (/v1/costs/harnesses). People: it counts every user's work and the cloud
    # bill.
    HARNESS_COMPARISON: _row(READ),
    # Repos the GitHub Apps reach that the registry lacks (/v1/repos/available). Probe: it lists private repos the
    # reader may have no access to.
    REPOS_AVAILABLE: _row(READ),
    # The deployment's credentials: its provider keys, GATEWAY_API_KEY, MH_JIRA_TOKEN, the GitHub Apps' private keys,
    # MH_SERVICE_KEY, MH_SESSION_KEY, MH_OPERATOR_KEY and MH_TASK_API_KEY. Credential: they live in Secret Manager and
    # the environment, and no answer holds one, a sysadmin's included. Another user's provider keys are their owner's
    # alone, who sees which providers have one and each key's last four characters (user_keys.py).
    CREDENTIALS: _row(NONE),
    UNLISTED: _row(CHANGE),
}
# The areas whose level holds only while the work reads widely: a read about one goal or task, or of the list of
# every goal (work.Work.reading, inbound.reads_every_goal). A sysadmin reads another user's goal on its own page and
# in the Goals list, and its tasks on Scale and cost while they are in a task sandbox or wait for one. Activity will
# read every user's goals for a sysadmin the same way, and narrow them with Only mine (owners.owned_tasks). Outside such
# a read their level is none, so a change, and every other list (the Tasks page, Search, costs, needs, the Overview),
# finds no such goal.
WHILE_READING = frozenset({OTHERS_GOAL})
# The areas whose request answers 404 to a role with no level for them, as if they were not there. Every other area a
# role has no level for answers 403 with who can see it.
UNSAID = frozenset({"trust"})
# The roles whose approve holds only once the person is trusted. Until then they read.
APPROVE_NEEDS_TRUST = frozenset({MUXXY_DEV})
# The areas whose spend stays its owner's, and the roles it stays hidden from: a Muxxy dev who reads another dev's
# goal on Muxxy's own repo sees its plan, tasks and history, and none of what it or its tasks spent. A reader of a
# system goal sees its spend, and a sysadmin sees what every goal they read spent.
SPEND_HIDDEN: dict[str, frozenset[str]] = {TEAM_GOAL: frozenset({MUXXY_DEV})}
# The roles that may stop any goal they may not change, whatever their level for it. A sysadmin must be able to halt
# any user's work: Stop pauses the goal for a reason its owner reads, and its owner resumes it (planner/goal_moves.py
# stop). It is the one change a role makes to a goal it may not change, and it widens no level above: a sysadmin
# still reads another user's goal only in a read, and changes nothing else of it.
STOPPERS = frozenset({ADMIN})

# Each area's paths. A path is its area's when it is one of these or lies under one, the longest first. A path under
# /v1/config names its kind's area by its first part (CONFIG_KINDS), but for the parts below. Any other path under
# /v1/admin or /v1/sysadmin is UNLISTED, and every other path is about no area of this table: a goal's or a task's,
# whose stores decide (owners.py), or a person's own.
PATHS: dict[str, str] = {
    "/v1/config/ai-models": "ai_models",
    "/v1/sysadmin/health": HEALTH,
    "/v1/sysadmin/health-switch": HEALTH_SWITCH,
    "/v1/sysadmin/health/events": HEALTH,
    "/v1/sysadmin/health-assignee": HEALTH,
    "/v1/sysadmin/health-preview": HEALTH,
    "/v1/sysadmin/health-brief": HEALTH_BRIEF,
    "/v1/admin/logs": LOGS,
    "/v1/reviewers": REVIEWERS,
    "/v1/kill-switch": KILL_SWITCH,
    "/v1/version": VERSION,
    "/v1/admin/deploys": DEPLOYS,
    "/v1/admin/cloud": CLOUD,
    # The Self-healing system goal's card and its Fixing row.
    "/v1/sysadmin/self-healing": SYSTEM_GOAL,
    "/v1/admin/users": USERS,
    "/v1/sysadmin/users": USER_STATISTICS,
    "/v1/sysadmin/users/activity": USER_ACTIVITY,
    "/v1/sysadmin/informs": INFORMS,
    "/v1/admin/invite-domains": INVITES,
    "/v1/admin/invite-email": INVITES,
    "/v1/admin/pages": PUBLIC_PAGES,
    "/v1/costs/harvest": COSTS,
    "/v1/costs/sizes": COSTS,
    "/v1/costs/scale": SCALE,
    "/v1/costs/harnesses": HARNESS_COMPARISON,
    "/v1/repos/available": REPOS_AVAILABLE,
}
# PATHS, the longest first, so a path finds the row nearest it.
_NEAREST_FIRST = tuple(sorted(PATHS, key=len, reverse=True))
# Configuration's paths. The list of kinds itself (CONFIG) shows each person the kinds they read, and the lists a
# configuration form picks from, by the first part under it (OPEN_CONFIG), are open to every user (config/api.py).
CONFIG = "/v1/config"
OPEN_CONFIG = frozenset({"catalog", "models", "embedding-models", "classifiers", "images", "tools"})
# The paths whose every request is the sysadmin's unless a row above says otherwise.
SYSADMIN_PREFIXES = ("/v1/admin", "/v1/sysadmin")

# The requests whose method does not say the level they need. A GET that makes the server reach an address the asker
# names is a change: GET /v1/config/skills/source runs `git ls-remote` on any URL it is given. The task routes that
# approve a change its pull request holds ask approve: its merge, a decision on a held review, its workflow
# change's push, and the presses on a change that waits for an approval (tasks/service.py loads each with
# store.get_to_approve, and tasks/approvals.py holds each to who may approve that change).
CHANGES_ON_READ = frozenset({"/v1/config/skills/source"})
# A read that takes its words in the body of a POST, which keeps them out of URLs and access logs, is listed here. No
# route does so today.
READS_ON_POST: frozenset[str] = frozenset()
APPROVES = frozenset(
    {
        ("POST", "/v1/tasks/{task_id}/merge"),
        ("POST", "/v1/tasks/{task_id}/reviews/{round_no}/findings/{finding}/dismiss"),
        ("POST", "/v1/tasks/{task_id}/reviews/{round_no}/proceed"),
        ("POST", "/v1/tasks/{task_id}/review/claim"),
        ("POST", "/v1/tasks/{task_id}/review/release"),
        ("POST", "/v1/tasks/{task_id}/review/verdict"),
        ("POST", "/v1/tasks/{task_id}/workflow-change/approve"),
        ("POST", "/v1/tasks/{task_id}/approval/yolo"),
        ("POST", "/v1/tasks/{task_id}/approval/review"),
        ("POST", "/v1/tasks/{task_id}/approval/send-back"),
    }
)
# The methods that change nothing.
READS = frozenset({"GET", "HEAD", "OPTIONS"})

# The events about no goal that an area holds, by type: the Audit page's changes by people. A person reads one when
# their role reads its area, and a configuration's change when they read its kind too (its payload's `kind`).
CONFIG_CHANGED = "config_changed"
AUDITED: dict[str, str] = {
    CONFIG_CHANGED: AUDIT_CHANGES,
    "kill_switch_changed": AUDIT_CHANGES,
    "user_invited": AUDIT_USERS,
    "user_role_changed": AUDIT_USERS,
    "user_deprovisioned": AUDIT_USERS,
    "trust_started_over": AUDIT_USERS,
    "trust_change_marked_reverted": AUDIT_USERS,
    "trust_mark_removed": AUDIT_USERS,
}


def _under(path: str, prefix: str) -> bool:
    """Whether a path is this one or lies under it."""
    return path == prefix or path.startswith(prefix + "/")


def area_of(path: str) -> str | None:
    """The area a request's path is about (PATHS), or None for a path about no area of the table: a goal's or a
    task's, whose stores decide, a person's own, or a list every user reads. A path the table does not name under
    /v1/admin, /v1/sysadmin or a configuration kind is UNLISTED."""
    if path == CONFIG:
        return None
    for known in _NEAREST_FIRST:
        if _under(path, known):
            return PATHS[known]
    if path.startswith(CONFIG + "/"):
        kind = path.split("/")[3]
        if kind in OPEN_CONFIG:
            return None
        return kind if kind in CONFIG_KINDS else UNLISTED
    return UNLISTED if any(_under(path, prefix) for prefix in SYSADMIN_PREFIXES) else None


def _fits(pattern: str, path: str) -> bool:
    """Whether a path is a route's, whose parts in braces take any one part."""
    wanted, given = pattern.split("/"), path.split("/")
    return len(wanted) == len(given) and all(
        part == found or (part.startswith("{") and part.endswith("}") and bool(found))
        for part, found in zip(wanted, given)
    )


def wanted(method: str, path: str) -> str:
    """The level a request needs: read for a method that changes nothing, change for any other, and the level
    CHANGES_ON_READ, READS_ON_POST or APPROVES says for the requests they list."""
    if path in CHANGES_ON_READ:
        return CHANGE
    if method == "POST" and path in READS_ON_POST:
        return READ
    if any(method == listed and _fits(pattern, path) for listed, pattern in APPROVES):
        return APPROVE
    return READ if method in READS else CHANGE


def asks(method: str, path: str) -> tuple[str, str] | None:
    """The area a request is about and the level it needs, or None for a request about no area of the table."""
    found = area_of(path)
    return None if found is None else (found, wanted(method, path))


def levels_of(role: str, user: str, trusted: bool | None = None) -> dict[str, str]:
    """Each area's level for this person, in this role, as GET /v1/me serves them to the console, which reads them
    and never works access out from a role. A goal area's level is the one a read of the goal gives (WHILE_READING);
    each goal's row carries the asker's level for it besides. trusted: as `level` takes it."""
    return {found: level(role, found, user, reading=True, trusted=trusted) for found in TABLE if found != UNLISTED}


def is_trusted(user: str) -> bool:
    """Whether this Muxxy dev is trusted to approve another dev's change, by their trust record (planner/trust.py).
    Reads the database."""
    from meta_harness.planner import trust

    return trust.is_trusted(user)


def level(role: str, area: str, user: str, reading: bool = False, trusted: bool | None = None) -> str:
    """The level this person, in this role, has for this area, while their work reads widely or not (reading). A
    role the table does not name has none, and so does an area of WHILE_READING outside such a read. trusted: whether
    the person is trusted, for a caller with no database, the edge, which has it from the planner's list of users;
    read here when not given."""
    if area in WHILE_READING and not reading:
        return NONE
    found = TABLE[area].get(role, NONE)
    if found == APPROVE and role in APPROVE_NEEDS_TRUST and not (is_trusted(user) if trusted is None else trusted):
        return READ
    return found


def at_least(found: str, wanted: str) -> bool:
    """Whether a level holds another: change holds approve, approve holds read, and read holds none."""
    return LEVELS.index(found) >= LEVELS.index(wanted)


def readers(area: str) -> tuple[str, ...]:
    """The roles that read this area at least, whatever their trust: the roles the read rules let see it, for an area
    of WHILE_READING while their work reads widely."""
    return tuple(role for role in ROLES if at_least(TABLE[area].get(role, NONE), READ))


def sees_spend(role: str, area: str) -> bool:
    """Whether a person in this role who reads a goal of this area sees what it and its tasks spent (SPEND_HIDDEN)."""
    return role not in SPEND_HIDDEN.get(area, frozenset())


def may_stop(role: str) -> bool:
    """Whether a person in this role may stop any goal they may not change (STOPPERS). One who may change a goal
    pauses it instead."""
    return role in STOPPERS


def role_of(role: str | None) -> str:
    """A role as a service reads it: one the table names, and a user for any other value, so a role the code does
    not know grants nothing."""
    return role if role in ROLES else USER
