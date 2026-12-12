"""A repo's open security alerts become issues: one issue for what one change fixes.

A repo's own scans say what its code and its dependencies are open to (docs/technical-design.md). An
alert on the code host is read by whoever opens that page, which is nobody, most days. So once a day the planner
reads each registered repo's open code scanning and dependency alerts, and files the new ones of high or critical
severity as issues in the repo's tracker, with no goal's label: an operator takes one into a goal, as they do a
review's follow-ups. Nothing is fixed unasked, since a dependency's fix can break a build. The day is kept in the
database (`passes.when_due`), so a deploy's restart reads nothing again.

Alerts that one change fixes are one issue (`fixes`): one advisory, a CVE or GHSA id, in a repo, whatever packages
it shows up in; every advisory of one package, since one upgrade fixes them; and a code scanning rule in one file.
An image scan reports a CVE once for each place it finds it, and a package's CVEs one by one, so an issue for each
alert filed the same work many times. A new alert that shares one of these with an open issue goes on that issue as
a comment. Each alert is recorded once (`planner.security_alert`), with what it fixes and the issue it went to. A new
issue carries the security alerts' theme label (`themes.alerts_label`, config/theme_labels.json) and moves to its
project's pick-up status (`filings.settle`), as System health's issues and a review's follow-ups do.

Code scanning and dependency alerts are read apart: a kind the GitHub App lacks the grant for is logged with what to
grant, and the other kind is still read and filed. A repo whose alerts cannot be read for another reason has what
was read filed, the failure logged, and the other repos are still read.
"""

import asyncio
import functools
import logging
from typing import Any

from meta_harness import db, errors, fallback, outbound
from meta_harness.planner import filings, repos, themes
from meta_harness.run_service import provenance
from meta_harness import code_hosts
from meta_harness.trackers.base import TrackerError

log = logging.getLogger("meta_harness.planner")
# How often the alerts are read: once a day.
EVERY_SECONDS = fallback.seconds("MH_SECURITY_ALERTS_SECONDS", 86400.0)
# The severities filed. A lower one stays on the code host.
FILED = ("critical", "high")
# How many issues are filed or added to for a repo in one pass: a first read of a repo with a long list is not a
# flood of issues.
MOST = 10
CODE, DEPENDENCY = "code_scanning", "dependency"
KINDS = {CODE: "Code scanning", DEPENDENCY: "Dependency"}


def _advisory(alert: dict) -> str:
    return str(alert.get("advisory") or "").upper()


def fixes(alert: dict) -> list[str]:
    """What one change fixes, for the alert: its advisory and its package, or its code scanning rule in its file.
    Alerts that share one are one issue."""
    if advisory := _advisory(alert):
        found = [f"advisory:{advisory}"]
        return found + ([f"package:{alert['where']}"] if alert.get("where") else [])
    if alert.get("rule"):
        return [f"rule:{alert['rule']}:{alert.get('where') or ''}"]
    return [f"alert:{alert['kind']}:{alert['number']}"]


def groups(alerts: list[dict]) -> list[list[dict]]:
    """The alerts in groups that share what one change fixes, each in the order given, the groups in the order of
    their first alerts."""
    parent = list(range(len(alerts)))

    def root(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    first: dict[str, int] = {}
    for i, alert in enumerate(alerts):
        for key in fixes(alert):
            if key in first:
                parent[root(i)] = root(first[key])
            else:
                first[key] = i
    found: dict[int, list[dict]] = {}
    for i, alert in enumerate(alerts):
        found.setdefault(root(i), []).append(alert)
    return list(found.values())


def _recorded(repo: str) -> list[tuple[str, int, list[str], str]]:
    """Each alert of the repo recorded so far: its kind, number, what it fixes and its issue, oldest first."""
    with db.session(autocommit=True) as conn:
        rows = conn.execute(
            "SELECT kind, number, fixes, ref FROM planner.security_alert WHERE repo = %s ORDER BY filed_at, number",
            (repo.lower(),),
        ).fetchall()
    return [(row[0], row[1], list(row[2] or []), row[3]) for row in rows]


def _known(repo: str) -> set[tuple[str, int]]:
    return {(kind, number) for kind, number, _, _ in _recorded(repo)}


def _note_fixes(repo: str, alerts: list[dict]) -> None:
    """Records what each alert fixes on its row, for alerts recorded before rows said so: a new alert then finds
    the issue they went to."""
    with db.session(autocommit=True) as conn:
        for alert in alerts:
            conn.execute(
                "UPDATE planner.security_alert SET fixes = %s WHERE repo = %s AND kind = %s AND number = %s "
                "AND fixes = '{}'",
                (fixes(alert), repo.lower(), alert["kind"], alert["number"]),
            )


def _remember(repo: str, alerts: list[dict], ref: str) -> None:
    with db.session(autocommit=True) as conn:
        for alert in alerts:
            conn.execute(
                "INSERT INTO planner.security_alert (repo, kind, number, severity, ref, fixes) "
                "VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (repo, kind, number) DO NOTHING",
                (repo.lower(), alert["kind"], alert["number"], alert["severity"], ref, fixes(alert)),
            )


def _worst(alerts: list[dict]) -> str:
    return next((severity for severity in FILED if any(a["severity"] == severity for a in alerts)), "")


def _ordered(alerts: list[dict]) -> list[dict]:
    """Critical first, then high, each by kind and number, so a pass cut at MOST files the worst first."""
    rank = {severity: i for i, severity in enumerate(FILED)}
    return sorted(alerts, key=lambda a: (rank.get(a["severity"], len(FILED)), a["kind"], a["number"]))


def _what(alert: dict) -> str:
    return f"{_advisory(alert)}: {alert['summary']}" if _advisory(alert) else str(alert["summary"])


def title(alerts: list[dict]) -> str:
    """One line for the group: its kind, its worst severity, and its advisory or what the alert says. Several
    advisories are counted, with their package."""
    first = alerts[0]
    kinds = {a["kind"] for a in alerts}
    named = KINDS[first["kind"]] if len(kinds) == 1 else "Security"
    advisories = list(dict.fromkeys(_advisory(a) for a in alerts if _advisory(a)))
    places = list(dict.fromkeys(a["where"] for a in alerts if a.get("where")))
    if len(advisories) > 1:
        where = places[0] if len(places) == 1 else f"{len(places)} packages"
        what = f"{len(advisories)} advisories in {where}"
    else:
        what = _what(first)
    return f"{named} {'alerts' if len(alerts) > 1 else 'alert'}, {_worst(alerts)}: {what}"[:200]


def _facts(alerts: list[dict]) -> list[str]:
    """The lines that say what the alerts report, where, what fixes them, and each alert on the code host."""
    lines = [f"- What: {what}" for what in dict.fromkeys(_what(a) for a in alerts)]
    places = list(dict.fromkeys(a["where"] for a in alerts if a.get("where")))
    if places:
        lines.append(f"- Where: {', '.join(f'`{place}`' for place in places)}")
    fixed = list(dict.fromkeys(a["fix"] for a in alerts if a.get("fix")))
    if fixed:
        lines.append(f"- Fixed in: {', '.join(fixed)}")
    if len(alerts) == 1:
        return [*lines, f"- The alert: {alerts[0]['url']}"]
    return [*lines, *(f"- Alert: {a['url']}" for a in alerts)]


def body(repo: str, alerts: list[dict]) -> str:
    """The issue's text: what the alerts say, where, how severe, and each alert itself on the code host."""
    first = alerts[0]
    if len(alerts) == 1:
        said = f"{repo}'s code host has an open {KINDS[first['kind']].lower()} alert of {first['severity']} severity."
        asked = "Fix what it reports, or dismiss the alert on the code host with the reason."
    else:
        said = (
            f"{repo}'s code host has {len(alerts)} open security alerts that one change fixes. "
            f"The worst is {_worst(alerts)}."
        )
        asked = "Fix what they report, or dismiss the alerts on the code host with the reason."
    return "\n".join([said, "", *_facts(alerts), "", asked])


def added(alerts: list[dict]) -> str:
    """The comment that adds new alerts to the open issue for what they fix."""
    if len(alerts) == 1:
        said = "The code host has a new alert for this issue. The same change fixes it."
    else:
        said = f"The code host has {len(alerts)} new alerts for this issue. The same change fixes them."
    return "\n".join([said, "", *_facts(alerts)])


def _by_ref(tracker: Any, writer: Any, ref: str) -> Any:
    """The tracker that holds the issue at REF, which may be another than the repo's tracker now."""
    return tracker.for_ref(ref) if hasattr(tracker, "for_ref") else writer


async def _open_issue(tracker: Any, writer: Any, refs: list[str]) -> str:
    """The first of the issues that is still open; "" when none is."""
    for ref in refs:
        if await filings.still_open(_by_ref(tracker, writer, ref), ref) is not None:
            return ref
    return ""


async def _file_group(repo: str, alerts: list[dict], tracker: Any, writer: Any, refs: list[str]) -> str:
    """Adds the alerts to the open issue for what they fix, or files a new one for them. Returns the issue's ref.

    Raises:
        TrackerError: The tracker refused, or could not be read.
        ValueError: The tracker has no place for the issue.
    """
    if ref := await _open_issue(tracker, writer, refs):
        signed = provenance.Provenance(provenance.COMMENT)
        text = await outbound.for_tracker(added(alerts), ref, outbound.COMMENT, outbound.FIXED, provenance=signed)
        await _by_ref(tracker, writer, ref).comment(ref, text)
        return ref
    where = getattr(writer, "scheme", "") or "github"
    # Named by the group's first alert, which stays first however many join it before a cut try runs again.
    first = min(alerts, key=lambda a: (a["kind"], a["number"]))
    key = f"security-alert:{repo.lower()}:{first['kind']}:{first['number']}"
    signed = provenance.Provenance(provenance.ISSUE, filing=filings.mark(key))
    text = await outbound.for_tracker(body(repo, alerts), where, outbound.BODY, outbound.FIXED, provenance=signed)
    headed = await outbound.for_tracker(title(alerts), where, outbound.TITLE, outbound.FIXED)
    # The label every issue filed here carries, so a person can find them all.
    label = themes.alerts_label()
    create = functools.partial(writer.create_issue, repo, headed, text, [label] if label else [])
    made = await filings.once(key, writer, repo, text, create, label=label or None)
    settled = await filings.settle(writer, made.ref)
    if settled.moved is not None:
        # Most often the project's workflow has no move to its pick-up status, a tracker setting.
        log.warning(
            "the planner filed %s for security alerts of %s but could not move it to its project's pick-up status: %s",
            made.ref,
            repo,
            settled.moved,
            extra={"problem": "setup", "fix_at": "config:trackers"},
        )
    if settled.unset:
        log.warning(
            "the planner filed %s for security alerts of %s and could not move it to a pick-up status. %s",
            made.ref,
            repo,
            settled.unset,
            extra={"problem": "setup", "fix_at": "config:trackers"},
        )
    return made.ref


async def file_for(repo: str, tracker: Any, events: Any) -> list[str]:
    """Files the repo's new open alerts of high or critical severity: on the open issue for what they fix, or as a
    new issue. Returns the refs of the issues filed or added to.

    A kind that could not be read for a reason other than a missing grant has the other kind's alerts filed, then
    raises.

    Raises:
        code_hosts.CodeHostError: The alerts could not be read.
    """
    failed: code_hosts.AlertsPartlyRead | None = None
    try:
        found = await code_hosts.of().security_alerts(repo)
    except code_hosts.AlertsPartlyRead as err:
        found, failed = err.found, err
    recorded = await asyncio.to_thread(_recorded, repo)
    known = {(kind, number) for kind, number, _, _ in recorded}
    unnoted = {(kind, number) for kind, number, keys, _ in recorded if not keys}
    if old := [a for a in found if (a["kind"], a["number"]) in unnoted]:
        await asyncio.to_thread(_note_fixes, repo, old)
        recorded = await asyncio.to_thread(_recorded, repo)
    issues: dict[str, list[str]] = {}
    for _, _, keys, ref in recorded:
        for key in keys:
            if ref and ref not in issues.setdefault(key, []):
                issues[key].append(ref)
    new = _ordered([a for a in found if a["severity"] in FILED and (a["kind"], a["number"]) not in known])
    together = groups(new)
    writer = tracker.for_repo(repo) if hasattr(tracker, "for_repo") else tracker
    filed: list[str] = []
    for alerts in together[:MOST]:
        refs = list(dict.fromkeys(ref for alert in alerts for key in fixes(alert) for ref in issues.get(key, [])))
        try:
            ref = await _file_group(repo, alerts, tracker, writer, refs)
        except (TrackerError, ValueError) as err:
            # A setting error that names no place asks for a goal's own setting, and this filing is for no goal:
            # no sysadmin page fixes it, so it is Muxxy's own fault. Said as text, so the error's kind does not
            # mark the line a setting. A tracker that did not answer still marks it another system's.
            nowhere = isinstance(err, errors.SettingError) and not err.fix_at
            log.error(
                "the security alert %s #%d of %s could not be filed: %s. It is tried again at the next read",
                alerts[0]["kind"],
                alerts[0]["number"],
                repo,
                str(err) if nowhere else err,
                extra={"problem": "defect"},
            )
            continue
        await asyncio.to_thread(_remember, repo, alerts, ref)
        for alert in alerts:
            events.emit(
                "security_alert_filed",
                {
                    "repo": repo,
                    "kind": alert["kind"],
                    "number": alert["number"],
                    "severity": alert["severity"],
                    "ref": ref,
                },
                actor="planner",
            )
        if ref not in filed:
            filed.append(ref)
    if len(together) > MOST:
        left = sum(len(alerts) for alerts in together[MOST:])
        log.info("%s has %d more new security alerts: they are filed at the next reads", repo, left)
    if failed is not None:
        failed.filed = filed
        raise failed
    return filed


async def file_all(tracker: Any, events: Any) -> list[str]:
    """One pass over every registered repo. A repo that cannot be read is logged, and the rest are read."""
    filed: list[str] = []
    try:
        names = [entry.name for entry in repos.registry().values()]
    except Exception as err:  # noqa: BLE001 - with no registry to read there is no repo to ask about
        # The repo registry is checked when it is saved, so a failed read is most often the database's.
        log.error("security alerts: the repo registry could not be read: %s", err, extra={"problem": "outside"})
        return filed
    for repo in names:
        if code_hosts.is_local(repo):
            continue
        try:
            filed += await file_for(repo, tracker, events)
        except code_hosts.CodeHostError as err:
            # A kind refused for the setup was logged as setup where it was read (code_hosts.of().security_alerts). What
            # is left is an outage or a bug, each kind logged with its own error.
            errors = err.errors if isinstance(err, code_hosts.AlertsPartlyRead) else [("", err)]
            filed += err.filed if isinstance(err, code_hosts.AlertsPartlyRead) else []
            for kind, failed in errors:
                said = f"{kind.replace('_', ' ')} alerts: {failed}" if kind else str(failed)
                # A refusal for the setup is logged where it was read: what is left is most often an outage.
                log.warning(
                    "the security alerts of %s could not be read: %s. The next day's read tries again",
                    repo,
                    said,
                    extra={"problem": "outside"},
                )
    return filed
