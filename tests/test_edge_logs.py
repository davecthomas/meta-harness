"""No row of the Logs page is blank: every log entry says something, whatever shape it has."""

from meta_harness.edge.logs import blank_line, entry_message, entry_row


def test_a_request_cloud_run_served_reads_as_its_method_path_status_and_time():
    entry = {
        "timestamp": "2026-11-11T15:06:26Z",
        "severity": "INFO",
        "httpRequest": {
            "requestMethod": "GET",
            "requestUrl": "https://mh-edge-abc.a.run.app/v1/tasks?status=running",
            "status": 200,
            "latency": "0.035s",
        },
    }
    row = entry_row(entry)
    assert row["message"] == "GET /v1/tasks?status=running 200, 35 ms"
    assert (row["service"], row["severity"]) == ("edge", "INFO")

    failed = entry_row(
        {"severity": "INFO", "httpRequest": {"requestMethod": "POST", "requestUrl": "/v1/goals", "status": 502}}
    )
    assert failed["message"] == "POST /v1/goals 502" and failed["severity"] == "ERROR"


def test_a_services_line_is_its_text():
    journal = {"jsonPayload": {"_SYSTEMD_UNIT": "mh-tasks.service", "MESSAGE": "[tasks] task t-1 failed"}}
    assert entry_row(journal)["message"] == "[tasks] task t-1 failed"
    assert entry_row(journal)["service"] == "mh-tasks"
    assert entry_message({"textPayload": "Starting the edge"}) == "Starting the edge"
    assert entry_message({"jsonPayload": {"message": {"event": "sign_in", "who": "dave"}}}) == (
        '{"event": "sign_in", "who": "dave"}'
    )


def test_an_entry_with_no_text_of_its_own_is_described_by_what_it_records():
    audit = {"protoPayload": {"methodName": "google.cloud.run.v1.Services.ReplaceService", "status": {"message": "ok"}}}
    assert entry_message(audit) == "google.cloud.run.v1.Services.ReplaceService ok"
    structured = {"jsonPayload": {"level": "warn", "retries": 3}}
    assert entry_message(structured) == '{"level": "warn", "retries": 3}'
    bare = {"logName": "projects/p/logs/run.googleapis.com%2Fvarlog%2Fsystem", "severity": "WARNING"}
    assert entry_message(bare) == "(an entry with no text, in run.googleapis.com%2Fvarlog%2Fsystem)"
    for entry in (audit, structured, bare, {}, {"jsonPayload": {"MESSAGE": "   "}}):
        assert entry_message(entry).strip(), "no entry has an empty message"


def test_a_line_from_an_added_server_names_it_and_one_from_the_main_server_reads_as_before():
    from meta_harness.edge.logs import UNITS

    def row(host: str | None) -> dict:
        payload = {"_SYSTEMD_UNIT": "mh-sandbox-agent.service", "MESSAGE": "ready for 5 task sandboxes"}
        return entry_row({"jsonPayload": payload | ({"_HOSTNAME": host} if host else {})})

    for host in ("mh-server-12", "mh-server-12.us-central1-a.c.example-project.internal"):
        assert row(host)["message"] == "Server 12: ready for 5 task sandboxes"
        assert row(host)["service"] == "mh-sandbox-agent" and "mh-sandbox-agent" in UNITS
    for host in (None, "mh-vm", "mh-vm.us-central1-a.c.example-project.internal", "mh-server-x"):
        assert row(host)["message"] == "ready for 5 task sandboxes"


def test_an_empty_line_a_service_printed_is_left_out():
    assert blank_line({"jsonPayload": {"_SYSTEMD_UNIT": "mh-worker.service", "MESSAGE": ""}})
    assert blank_line({"jsonPayload": {"_SYSTEMD_UNIT": "mh-worker.service", "MESSAGE": "  "}})
    assert not blank_line({"jsonPayload": {"_SYSTEMD_UNIT": "mh-worker.service", "MESSAGE": "x"}})
    assert not blank_line({"httpRequest": {"status": 200}})


def test_a_stream_ticket_in_a_logged_request_is_hidden():
    """The event stream's ticket rides in its query string, so Cloud Run logs it; the logs page does not show it."""
    url = "https://mh-edge-abc.a.run.app/v1/events/tail?task_id=t-1&ticket=eyJhbGciOi.abc.def&from_position=3"
    row = entry_row({"severity": "INFO", "httpRequest": {"requestMethod": "GET", "requestUrl": url, "status": 200}})

    assert row["message"] == "GET /v1/events/tail?task_id=t-1&ticket=(hidden)&from_position=3 200"
    assert "eyJhbGciOi" not in str(row)


def _call(**fields) -> dict:
    """A model call's record, as the Ops Agent ships the gateway's cost file to Cloud Logging."""
    payload = {
        "event": "ai_api_request_cost",
        "caller_id": "meta-harness:u-0123456789abcdef",
        "tag_project": "acme/web",
        "served_by": "claude:claude-sonnet-5-5",
        "total_usd": "0.0034836",
        "status": "ok",
    }
    return {"timestamp": "2026-12-15T01:49:33Z", "jsonPayload": {**payload, **fields}}


def test_a_model_call_reads_as_who_it_was_for_its_repo_model_and_cost():
    people = {"u-0123456789abcdef": "dave@example.com"}
    row = entry_row(_call(), people)
    assert row["message"] == "dave@example.com, acme/web, claude:claude-sonnet-5-5, $0.0035"
    assert (row["service"], row["severity"]) == ("model-calls", "INFO")
    # Muxxy's own work names nobody; an id no user has is someone whose access was removed from the list.
    assert entry_row(_call(caller_id="meta-harness"), people)["message"].startswith("Muxxy's own work, ")
    assert entry_row(_call(caller_id="meta-harness:u-gone"), people)["message"].startswith("someone who is no ")
    failed = entry_row(_call(status="error", served_by=None, tag_project=None), people)
    assert failed["message"] == "dave@example.com, no repo, no model answered, $0.0035, ended: error"
    assert failed["severity"] == "WARNING"


def test_model_calls_filter_by_their_user_and_repo_and_a_warning_is_a_failed_call():
    from datetime import datetime, timezone

    from meta_harness.edge.logs import log_filter

    since = datetime(2026, 12, 15, tzinfo=timezone.utc)
    found = log_filter("p", "model-calls", "WARNING", since, None, user_id="u-abc", repo='acme/"web"')
    assert found.startswith('logName="projects/p/logs/mh_gateway_costs" AND jsonPayload.event="ai_api_request_cost"')
    assert 'jsonPayload.caller_id=~":u-abc$"' in found and 'jsonPayload.tag_project="acme/ web "' in found
    assert 'NOT jsonPayload.status="ok"' in found and "severity>=" not in found
    # Below a warning, every call: a call's record has no severity of its own.
    assert "status" not in log_filter("p", "model-calls", "INFO", since, None)


def test_only_model_calls_take_a_person_or_a_repo():
    import asyncio
    from datetime import datetime, timezone

    import pytest

    from meta_harness.edge.logs import BadFilter, read_logs

    with pytest.raises(BadFilter):
        asyncio.run(read_logs("mh-worker", None, datetime.now(timezone.utc), None, repo="acme/web", project="p"))


def test_the_vm_ships_the_gateways_cost_file_as_the_log_the_page_reads():
    """The Ops Agent's file is the gateway unit's HTTP_COST_LOG_PATH, and its log is the one log_filter names."""
    from pathlib import Path

    import yaml

    root = Path(__file__).resolve().parents[1]
    agent = yaml.safe_load((root / "deploy/vm/ops-agent.yaml").read_text())["logging"]
    unit = (root / "deploy/vm/units/mh-gateway@.service").read_text()
    path = unit.split("Environment=HTTP_COST_LOG_PATH=", 1)[1].split()[0]
    assert agent["receivers"]["mh_gateway_costs"]["include_paths"] == [path]
    pipeline = agent["service"]["pipelines"]["mh_gateway_costs"]
    assert pipeline["receivers"] == ["mh_gateway_costs"]
    assert [agent["processors"][p]["type"] for p in pipeline["processors"]] == ["parse_json"]


def test_a_records_caller_names_its_user_by_id_and_muxxys_own_work_by_none():
    from meta_harness import user_keys

    assert user_keys.recorded_user("meta-harness:u-0123") == "u-0123"
    assert user_keys.recorded_user("meta-harness") == user_keys.recorded_user(None) == ""
    assert user_keys.emails_by_id(["dave@example.com"]) == {user_keys.user_id("dave@example.com"): "dave@example.com"}
