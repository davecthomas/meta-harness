"""Cloud cost, harvested from the Google Cloud billing export in BigQuery.

A billing account's usage cost export (Billing, Billing export, Standard usage cost or Detailed usage cost) writes
the bill of every project on the account to one BigQuery dataset. Either export works. MH_BILLING_EXPORT_TABLE
names where to read it: a dataset, `<project>.<dataset>`, in which the harvest finds the export's table (the
standard export's `gcp_billing_export_v1_<billing account>` when the dataset has one, else the detailed export's
`gcp_billing_export_resource_v1_<billing account>`), or a table or view, `<project>.<dataset>.<table>`. A view is
how a billing team that already exports elsewhere shares only this deployment's costs (deploy/README.md). So the
billing account's id is named nowhere in the repo. With the setting unset there is no cloud cost to read, and the
cost API says so.

The query keeps only the rows of the deployment's own project, MH_PROJECT, so a shared billing account's other
projects never show as this one's. It runs in that project wherever the table or view is: BigQuery needs leave
to run a query only in the project it runs in, and the VM has it in its own (the platform stack's
vm_runs_queries). Listing a dataset's tables asks the dataset's own project. The query reads only columns both
exports have.

The service asks BigQuery for each day's cost by billed service (Compute Engine, Cloud Run, Cloud Logging and
so on), credits taken off, with its own service account through the metadata server's token: no key, no new
library. A bill is restated for days after the fact, so each read takes the last DAYS days again and puts
them in place of what it had. A read scans the whole export, which BigQuery bills by bytes, so the cloud source is
read hourly (costs/api.py), at once when an admin harvests now, and again at the next pass after a failed read.

Temporal has no bill of its own here: it runs on the VM, so its cost is inside Compute Engine's.
"""

import re
from datetime import date, timedelta
from decimal import Decimal

import httpx

from meta_harness import remote, retrying, said
import psycopg

from meta_harness.costs import store
from meta_harness.costs.store import Cost
from meta_harness import errors
from meta_harness import environment

SOURCE = "cloud"
SETTING = environment.MH_BILLING_EXPORT_TABLE.name
PROJECT_SETTING = environment.MH_PROJECT.name
TABLE = re.compile(r"^[A-Za-z0-9_\-]+\.[A-Za-z0-9_]+(\.[A-Za-z0-9_\-]+)?$")
# A Google Cloud project id: 6 to 30 lowercase letters, digits and hyphens, starting with a letter.
PROJECT = re.compile(r"^[a-z][a-z0-9\-]{4,28}[a-z0-9]$")
# The standard usage cost export's table, and the detailed export's: the first one the dataset has is read.
EXPORT_PREFIX = "gcp_billing_export_v1_"
DETAILED_EXPORT_PREFIX = "gcp_billing_export_resource_v1_"
EXPORT_PREFIXES = (EXPORT_PREFIX, DETAILED_EXPORT_PREFIX)
# How far back a harvest reads again: Google restates a day's cost for a while after it. A harvest also reads
# from the first of the previous month, which is how far back Google fills a newly turned-on export.
DAYS = 35


def first_day(today: date) -> date:
    """The first day a harvest reads: DAYS ago, or the first of the previous month when that is earlier."""
    previous_month = (today.replace(day=1) - timedelta(days=1)).replace(day=1)
    return min(today - timedelta(days=DAYS), previous_month)


METADATA_TOKEN = "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token"
QUERY_URL = "https://bigquery.googleapis.com/bigquery/v2/projects/{project}/queries"
TABLES_URL = "https://bigquery.googleapis.com/bigquery/v2/projects/{project}/datasets/{dataset}/tables"


class CloudCostError(errors.OutsideError, RuntimeError):
    pass


class NoExportTable(errors.SettingError, CloudCostError):
    """The dataset holds no billing export table yet: a setting the sysadmin makes, so System health shows it as
    setup. Still a CloudCostError, so every caller that goes on past a failed cost read goes on past it."""


class BadSetting(errors.SettingError):
    """A cloud cost setting is wrong: the service stops at startup, naming it, rather than show wrong costs."""


def table() -> str | None:
    """The billing export's dataset, table or view, as the setting names it, or None when the deployment names
    none.

    Raises:
        BadSetting: The setting is set to something that is not <project>.<dataset>[.<table>].
    """
    name = environment.MH_BILLING_EXPORT_TABLE().strip()
    if not name:
        return None
    if not TABLE.match(name):
        raise BadSetting(
            f"{SETTING} must be <project>.<dataset> or <project>.<dataset>.<table or view>, not {name!r}.",
            "Set it to one of those (deploy/README.md, Cloud costs), or unset it to read no cloud cost",
        )
    return name


def own_project() -> str:
    """The deployment's own project, whose rows of the bill are its costs and where its queries run.

    Raises:
        BadSetting: MH_PROJECT is unset or not a project id. Without it, the bill of every project on a shared
            billing account would show as this deployment's.
    """
    project = environment.MH_PROJECT().strip()
    if not PROJECT.match(project):
        given = f"is {project!r}, not a project id" if project else "is not set"
        raise BadSetting(
            f"{SETTING} names a billing export, and {PROJECT_SETTING} {given}, "
            "so Muxxy cannot tell which rows of the bill are this deployment's.",
            f"Set {PROJECT_SETTING} to the deployment's project id, or unset {SETTING} to read no cloud cost",
        )
    return project


def check_settings() -> None:
    """At startup: the export's name and, when one is named, the deployment's project.

    Raises:
        BadSetting: Either is wrong.
    """
    if table() is not None:
        own_project()


def harvest(conn: psycopg.Connection, today: date, transport: httpx.BaseTransport | None = None) -> int:
    """Read the last DAYS days of the deployment's own project's bill and put them in place. Returns how many
    rows it read, 0 when the deployment names no billing export.

    Raises:
        BadSetting: A setting is wrong (check_settings stops the service before this).
        CloudCostError: BigQuery or the metadata server refused, with its reason.
    """
    name = table()
    if name is None:
        return 0
    project = own_project()
    first = first_day(today)
    with remote.connect_sync("google cloud", transport=transport, repeat=retrying.always, timeout=60) as cloud:
        headers = remote.bearer(_token(cloud))
        if name.count(".") == 1:
            name = _export_table(cloud, headers, name)
        return _read(conn, cloud, headers, project, name, first, today)


def _token(cloud: remote.SyncRemote) -> str:
    try:
        token = cloud.get(METADATA_TOKEN, headers={"Metadata-Flavor": "Google"})
    except remote.Unreachable as err:
        raise CloudCostError("no Google credentials here: the metadata server did not answer") from err
    except remote.Refused as err:
        raise CloudCostError(f"the metadata server gave no token ({err.status})") from err
    return token["access_token"]


def _export_table(cloud: remote.SyncRemote, headers: dict, dataset: str) -> str:
    """The standard usage cost export's table in the dataset, else the detailed export's.

    Raises:
        NoExportTable: The dataset holds neither.
    """
    project, name = dataset.split(".")
    try:
        listed = cloud.get(
            TABLES_URL.format(project=project, dataset=name), headers=headers, params={"maxResults": 1000}
        )
    except remote.Refused as err:
        raise CloudCostError(
            f"BigQuery would not list {dataset}'s tables ({err.status}): {said.capped(err.detail)}"
        ) from err
    tables = [t["tableReference"]["tableId"] for t in (listed or {}).get("tables") or []]
    for prefix in EXPORT_PREFIXES:
        found = sorted(t for t in tables if t.startswith(prefix))
        if found:
            return f"{dataset}.{found[0]}"
    raise NoExportTable(
        f"{dataset} has no billing export table yet: no {EXPORT_PREFIX}<account> or {DETAILED_EXPORT_PREFIX}<account>. "
        "Turn on Standard usage cost or Detailed usage cost to this dataset in Billing, Billing export; "
        "Google creates the table within a day. When the billing account already exports elsewhere, set "
        f"{SETTING} to a view of this project's costs instead (deploy/README.md, Cloud costs)"
    )


def _parameter(name: str, kind: str, value: str) -> dict:
    """A named query parameter, so no value is written into the query's text."""
    return {"name": name, "parameterType": {"type": kind}, "parameterValue": {"value": value}}


def _read(
    conn: psycopg.Connection,
    cloud: remote.SyncRemote,
    headers: dict,
    project: str,
    name: str,
    first: date,
    today: date,
) -> int:
    """Read the bill of `project` from the table or view `name`, with the query run in `project`."""
    query = (
        "SELECT FORMAT_DATE('%F', DATE(usage_start_time)) AS day, service.description AS service, "
        "SUM(cost) + SUM(IFNULL((SELECT SUM(c.amount) FROM UNNEST(credits) c), 0)) AS usd "
        f"FROM `{name}` WHERE DATE(usage_start_time) >= @first AND project.id = @project GROUP BY day, service"
    )
    asked = {
        "query": query,
        "useLegacySql": False,
        "parameterMode": "NAMED",
        "queryParameters": [_parameter("first", "DATE", first.isoformat()), _parameter("project", "STRING", project)],
        "timeoutMs": 50000,
        "maxResults": 10000,
    }
    try:
        body = cloud.post(QUERY_URL.format(project=project), json=asked, headers=headers)
    except remote.Refused as err:
        raise CloudCostError(f"BigQuery answered {err.status}: {said.capped(err.detail)}") from err
    if not body.get("jobComplete", True):
        raise CloudCostError("the billing query did not finish in time; the next read tries again")
    costs = []
    for row in body.get("rows") or []:
        day, service, usd = (cell.get("v") for cell in row["f"])
        if usd is None or not Decimal(str(usd)):
            continue
        costs.append(Cost(day=date.fromisoformat(day), source=SOURCE, item=service or "Other", usd=Decimal(str(usd))))
    store.replace(conn, SOURCE, first, today, costs)
    return len(costs)
