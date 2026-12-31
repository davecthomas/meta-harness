"""Report the live planner's progress without depending on event delivery.

The platform's health.tf watches these three gauges. The first write creates
their descriptor under the VM's existing metricWriter grant. No problem,
request, decision or comparison result goes to Monitoring.
"""

import re
from datetime import UTC, datetime

from meta_harness import environment, errors, remote, retrying
from meta_harness.edge import logs

_METRIC = "custom.googleapis.com/muxxy/health"


def _age(now: datetime, at: datetime | None) -> float:
    """A missing or future timestamp is unknown, never a fresh success."""
    return (now - at).total_seconds() if at is not None and at <= now else -1.0


def publish(*, pass_at: datetime | None, reader_at: datetime | None, delivery_ok: bool, now: datetime) -> None:
    """Send one sample per indicator from the live planner. Local runs have no cloud project."""
    project = environment.MH_PROJECT().strip()
    if not project:
        return
    if not re.fullmatch(r"[a-z][a-z0-9-]{4,28}[a-z0-9]", project):
        raise errors.SettingError("MH_PROJECT must name the deployment's Google Cloud project.")

    indicators = {
        "pass_age_seconds": _age(now, pass_at),
        "reader_age_seconds": _age(now, reader_at),
        "delivery_ok": float(delivery_ok),
    }
    series = [
        {
            "metric": {"type": _METRIC, "labels": {"indicator": name}},
            "resource": {"type": "global", "labels": {"project_id": project}},
            "metricKind": "GAUGE",
            "valueType": "DOUBLE",
            "points": [{"interval": {"endTime": now.astimezone(UTC).isoformat()}, "value": {"doubleValue": value}}],
        }
        for name, value in indicators.items()
    ]
    try:
        # Every retry carries the same timestamp. Monitoring cannot append the same point twice.
        with remote.connect_sync("google cloud", timeout=5, policy=retrying.QUICK, repeat=retrying.always) as cloud:
            reply = cloud.get(logs.METADATA_TOKEN, headers={"Metadata-Flavor": "Google"})
            token = reply.get("access_token") if isinstance(reply, dict) else None
            if not isinstance(token, str) or not re.fullmatch(r"[!-~]+", token):
                raise errors.OutsideError("Google Cloud returned no usable token for the server.")
            cloud.post(
                f"https://monitoring.googleapis.com/v3/projects/{project}/timeSeries",
                headers=remote.bearer(token),
                json={"timeSeries": series},
            )
    except remote.Refused as err:
        # A response body could echo a credential. Keep it out of the pass failure.
        raise errors.OutsideError(f"Google Cloud refused the System health report ({err.status}).") from None
