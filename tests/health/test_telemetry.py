"""An independent report contains only the three gauges the platform watches."""

import json
from datetime import UTC, datetime, timedelta
from functools import partial
from unittest.mock import Mock

import httpx
import pytest

from meta_harness import errors, remote
from meta_harness.health import telemetry

NOW = datetime(2026, 12, 1, 14, 30, tzinfo=UTC)


@pytest.fixture
def cloud(monkeypatch: pytest.MonkeyPatch) -> Mock:
    """Intercept metadata and Monitoring at the network boundary, including retries."""
    monkeypatch.setenv("MH_PROJECT", "health-test")
    answer = Mock(side_effect=[httpx.Response(200, json={"access_token": "test-only"}), httpx.Response(200)])
    monkeypatch.setattr(remote, "connect_sync", partial(remote.connect_sync, transport=httpx.MockTransport(answer)))
    return answer


def test_the_report_uses_the_vm_account_and_one_timestamp_for_all_three_gauges(cloud: Mock) -> None:
    telemetry.publish(
        pass_at=NOW - timedelta(minutes=2), reader_at=NOW - timedelta(seconds=4.5), delivery_ok=False, now=NOW
    )
    metadata, write = (call.args[0] for call in cloud.call_args_list)
    assert metadata.method == "GET" and metadata.url.host == "metadata.google.internal"
    assert metadata.headers["Metadata-Flavor"] == "Google" and "Authorization" not in metadata.headers
    assert write.method == "POST" and write.headers["Authorization"] == "Bearer test-only"
    assert str(write.url) == "https://monitoring.googleapis.com/v3/projects/health-test/timeSeries"
    assert json.loads(write.content) == {
        "timeSeries": [
            {
                "metric": {"type": "custom.googleapis.com/muxxy/health", "labels": {"indicator": name}},
                "resource": {"type": "global", "labels": {"project_id": "health-test"}},
                "metricKind": "GAUGE",
                "valueType": "DOUBLE",
                "points": [{"interval": {"endTime": NOW.isoformat()}, "value": {"doubleValue": value}}],
            }
            for name, value in (("pass_age_seconds", 120), ("reader_age_seconds", 4.5), ("delivery_ok", 0))
        ]
    }


def test_missing_and_future_times_never_claim_a_recent_success(cloud: Mock) -> None:
    telemetry.publish(pass_at=None, reader_at=NOW + timedelta(seconds=1), delivery_ok=True, now=NOW)
    series = json.loads(cloud.call_args.args[0].content)["timeSeries"]
    assert [item["points"][0]["value"]["doubleValue"] for item in series] == [-1, -1, 1]


def test_a_retry_does_not_advance_the_report_clock(cloud: Mock) -> None:
    cloud.side_effect = [
        httpx.Response(200, json={"access_token": "test-only"}),
        httpx.Response(502),
        httpx.Response(200),
    ]
    telemetry.publish(pass_at=NOW, reader_at=NOW, delivery_ok=True, now=NOW)
    _, first, second = cloud.call_args_list
    assert first.args[0].content == second.args[0].content


def test_no_write_after_an_invalid_metadata_answer(cloud: Mock) -> None:
    cloud.side_effect = [httpx.Response(200, json={"access_token": "bad\nvalue"})]
    with pytest.raises(errors.OutsideError, match="no usable token"):
        telemetry.publish(pass_at=NOW, reader_at=NOW, delivery_ok=True, now=NOW)
    cloud.assert_called_once()


def test_a_refusal_reports_the_status_without_echoing_the_token(cloud: Mock) -> None:
    cloud.side_effect = [
        httpx.Response(200, json={"access_token": "test-only"}),
        httpx.Response(403, text="refused token test-only"),
    ]
    with pytest.raises(errors.OutsideError, match="403") as refused:
        telemetry.publish(pass_at=NOW, reader_at=NOW, delivery_ok=True, now=NOW)
    assert "test-only" not in str(refused.value)


def test_no_cloud_call_in_local_runs(cloud: Mock, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MH_PROJECT")
    telemetry.publish(pass_at=NOW, reader_at=NOW, delivery_ok=True, now=NOW)
    cloud.assert_not_called()


def test_a_bad_project_cannot_change_the_write_path(cloud: Mock, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MH_PROJECT", "wrong/path")
    with pytest.raises(errors.SettingError, match="MH_PROJECT"):
        telemetry.publish(pass_at=NOW, reader_at=NOW, delivery_ok=True, now=NOW)
    cloud.assert_not_called()
