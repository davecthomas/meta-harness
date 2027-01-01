"""The VM deployment hands each service the configuration it can read.

The worker's models.json names `harness` tier candidates, which only the
classify-only router accepts. The HTTP Gateway's completions factory refuses
them, so the gateway must read its own config/models.json. The shared
environment file therefore never sets AI_MODELS_CONFIG; the worker unit does.
"""

import json
import os
import subprocess
import sys
import importlib.util
import ipaddress
import re
from pathlib import Path
from types import ModuleType

import pytest

pytestmark = pytest.mark.console_source

ROOT = Path(__file__).resolve().parents[1]
UNITS = ROOT / "deploy" / "vm" / "units"


def _checks_scripts() -> tuple[ModuleType, ModuleType]:
    """deploy/checks_scope.py and deploy/main_checks.py, imported as the workflows run them: from their folder."""
    sys.path.insert(0, str(ROOT / "deploy"))
    try:
        return importlib.import_module("checks_scope"), importlib.import_module("main_checks")
    finally:
        sys.path.remove(str(ROOT / "deploy"))


def _env_lines(unit: str) -> list[str]:
    text = (UNITS / unit).read_text()
    return [line for line in text.splitlines() if line.startswith("Environment=")]


def test_the_shared_environment_file_never_sets_the_models_config():
    boot = (ROOT / "deploy" / "vm" / "boot.sh").read_text()
    written = [line for line in boot.splitlines() if re.match(r'\s*echo "AI_MODELS_CONFIG=', line)]
    assert written == [], "AI_MODELS_CONFIG in the shared env file reaches the HTTP Gateway, which cannot read it"


def test_every_unit_runs_muxxy_from_the_running_release():
    """A unit starts from the link to the running release, so a process keeps the tree it started from."""
    for unit in UNITS.glob("*.service"):
        text = unit.read_text()
        assert "/opt/meta-harness/" not in text and "=/opt/meta-harness\n" not in text, f"{unit.name} runs the clone"
        # Python finds its packages through the path it was started by: through the link, a module it imports
        # late would come from the next release.
        assert "/opt/meta-harness-current/.venv/bin/python" not in text, f"{unit.name} starts Python through the link"


def test_the_scripts_a_deploy_runs_over_ssh_use_the_running_release():
    for script in ("drain.sh", "smoke.sh", "servers.sh"):
        text = (ROOT / "deploy" / "vm" / script).read_text()
        assert "cd /opt/meta-harness-current 2>/dev/null || cd /opt/meta-harness" in text, script


def test_only_the_worker_unit_gets_the_router_models_config():
    # Relative to the worker's working directory, the release it started from.
    assert _env_lines("mh-worker.service") == ["Environment=AI_MODELS_CONFIG=config/models.json"]
    for unit in UNITS.glob("*.service"):
        if unit.name != "mh-worker.service":
            assert not any("AI_MODELS_CONFIG" in line for line in _env_lines(unit.name)), unit.name


def _stack_blocks(kind: str) -> dict[str, str]:
    """Each resource of the two Terraform stacks whose type ends with KIND: its name in Terraform, and its text."""
    stacks = "\n".join(path.read_text() for path in sorted((ROOT / "deploy" / "terraform").glob("*/*.tf")))
    found = re.findall(rf'^resource "(\w*{kind})" "(\w+)" \{{\n(.*?)^\}}', stacks, re.S | re.M)
    assert found, f"no stack has a {kind}"
    return {f"{type_}.{name}": body for type_, name, body in found}


def _listed(name: str, body: str) -> list[str]:
    """The entries of the list NAME is set to in a resource's text, quotes left out."""
    value = re.search(rf"\b{name}\s*=\s*\[(.*?)\]", body, re.S)
    return [entry.strip().strip('"') for entry in value[1].split(",")] if value else []


def test_the_network_lets_in_these_ports_from_these_places_and_nothing_else() -> None:
    """Google Cloud refuses a connection in that no rule allows, so the rules are the whole of what is open. An
    added server runs model-written code: on the VM it reaches the HTTP Gateway, 8080, and no service."""
    rules = {}
    for address, body in _stack_blocks("google_compute_firewall").items():
        assert "direction" in body and '"INGRESS"' in body, address
        assert re.findall(r"^  (allow|deny|dynamic)\b", body, re.M) == ["allow"], f"{address} is one allow"
        assert re.findall(r'protocol\s*=\s*"(\w+)"', body) == ["tcp"], address
        assert "service_accounts" not in body, f"{address} picks its machines by tag"
        name = re.search(r'name\s*=\s*"([^"]+)"', body)[1]
        sources = _listed("source_ranges", body) + _listed("source_tags", body)
        rules[name] = (sources, _listed("target_tags", body), _listed("ports", body))
    assert rules == {
        "mh-allow-iap-ssh": (["35.235.240.0/20"], ["mh-vm", "mh-server"], ["22"]),
        "mh-allow-edge": (["var.subnet_range"], ["mh-vm"], ["8301-8304"]),
        "mh-allow-server-to-gateway": (["mh-server"], ["mh-vm"], ["8080"]),
        "mh-allow-vm-to-server": (["mh-vm"], ["mh-server"], ["8306", "8091-8099"]),
    }


def test_added_servers_have_addresses_the_edges_rule_leaves_out_and_a_way_to_the_internet() -> None:
    variables = (ROOT / "deploy" / "terraform" / "platform" / "variables.tf").read_text()
    ranges = {
        name: ipaddress.ip_network(re.search(rf'variable "{name}" \{{.*?default\s*=\s*"([^"]+)"', variables, re.S)[1])
        for name in ("subnet_range", "server_subnet_range")
    }
    # mh-allow-edge admits all of subnet_range to the services' ports. Google Cloud also refuses two subnets that
    # overlap, which would fail the apply and stop every deploy after it.
    assert not ranges["subnet_range"].overlaps(ranges["server_subnet_range"])
    subnet = _stack_blocks("google_compute_subnetwork")["google_compute_subnetwork.servers"]
    assert re.search(r"ip_cidr_range\s*=\s*var\.server_subnet_range\n", subnet)
    # No server has a public address: packages and the release come through the NAT, and logs go to Google inside.
    assert re.search(r"private_ip_google_access\s*=\s*true", subnet)
    nat = _stack_blocks("google_compute_router_nat")["google_compute_router_nat.nat"]
    assert re.search(r'source_subnetwork_ip_ranges_to_nat\s*=\s*"ALL_SUBNETWORKS_ALL_IP_RANGES"', nat)


def test_an_added_server_reads_no_secret_and_only_the_vm_and_the_deploy_can_read_the_servers_key() -> None:
    key = _stack_blocks("random_password")["random_password.servers_key"]
    assert int(re.search(r"length\s*=\s*(\d+)", key)[1]) >= 32
    secret = _stack_blocks("google_secret_manager_secret")["google_secret_manager_secret.servers_key"]
    assert 'secret_id = "MH_SERVERS_KEY"' in secret
    grants = _stack_blocks("_iam_member")
    # The VM reads it by its grant to every secret but the one its condition names, and the deploy account manages
    # every secret. vm_user_keys reaches only the secrets that hold users' keys. No grant names the key.
    readers = {
        address
        for address, body in grants.items()
        if "servers_key" in body
        or (address.startswith("google_project_iam_member.") and '"roles/secretmanager.' in body)
    }
    assert readers == {f"google_project_iam_member.{name}" for name in ("vm_secrets", "vm_user_keys", "deploy")}
    assert "secrets/aiapi-" in grants["google_project_iam_member.vm_user_keys"]
    assert "MH_SERVERS_KEY" not in grants["google_project_iam_member.vm_secrets"]
    given = {
        address: re.findall(r'"(roles/[^"]+)"', body)
        for address, body in grants.items()
        if re.search(r"^  member\s*=.*(local\.server_sa|google_service_account\.server\.)", body, re.M)
    }
    assert given == {"google_project_iam_member.server": ["roles/logging.logWriter", "roles/monitoring.metricWriter"]}


def test_the_deploy_may_act_as_every_account_a_machine_or_the_edge_runs_as() -> None:
    """Without it Google Cloud refuses to create the machine, or to let the deploy sign in to it."""
    accounts = {address.split(".")[1] for address in _stack_blocks("google_service_account")} - {"deploy"}
    acts_as = _stack_blocks("_iam_member")["google_service_account_iam_member.deploy_acts_as"]
    assert set(re.findall(r"=\s*google_service_account\.(\w+)\.name", acts_as)) == accounts
    assert '"roles/iam.serviceAccountUser"' in acts_as and "local.deploy_sa" in acts_as


def test_every_tier_candidate_is_a_harness_pair():
    """Why the file is the worker's alone: nothing in it is a model the gateway could call directly."""
    config = json.loads((ROOT / "config" / "models.json").read_text())
    candidates = [model for tier in config["router"]["tiers"] for model in tier["models"]]
    assert candidates and all(c.startswith("harness:") for c in candidates)


WORKFLOWS = ROOT / ".github" / "workflows"


VM_SSH = ROOT / "deploy" / "vm_ssh.sh"
# Two commits.
A, B = "a" * 40, "b" * 40


def _startup_result(status: int, ref: str, failed: str = "", previous: str = "") -> str:
    """What the startup script reports in mh/boot once boot.sh exited with STATUS: its result function, run alone.
    FAILED: the commit whose smoke task failed, in a rollback to REF."""
    startup = (ROOT / "deploy" / "vm" / "startup.sh").read_text()
    function = startup[startup.index("result() {") : startup.index("\n}\n", startup.index("result() {")) + 3]
    mode = "rollback" if failed else "update"
    why = "WHY='the smoke task failed'" if failed else ""
    script = f"MODE={mode} REF={ref} FAILED={failed} {why} MH_PREVIOUS_COMMIT={previous}\n{function}result {status}"
    return subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=True).stdout.strip()


def _startup_setup(tmp_path: Path, env: dict[str, str]) -> tuple[int, str, list[str]]:
    """Runs the startup script from where it reads the commit in mh-ref to the check of a rollback's commit, with a
    stand-in curl: mh-ref names B. Returns the exit status (0 when it went on), what it set and the reports it made."""
    startup = (ROOT / "deploy" / "vm" / "startup.sh").read_text()
    begin = startup.index("MD=http://metadata.google.internal")
    check = startup.index("a rollback needs the commit to go back to")
    end = startup.index("\nfi\n", check) + 4
    reports = tmp_path / "reports"
    stub = f"""
curl() {{
  case "$*" in
    *"-X PUT"*) echo "${{@: -2:1}}" >>{reports} ;;
    *attributes/mh-ref) echo {B} ;;
  esac
}}
"""
    script = stub + startup[begin:end] + 'echo "MODE=$MODE REF=$REF FAILED=$FAILED WHY=$WHY"\n'
    run = subprocess.run(["bash", "-c", script], capture_output=True, text=True, env={**os.environ, **env})
    made = reports.read_text().splitlines() if reports.exists() else []
    return run.returncode, run.stdout.strip().splitlines()[-1] if run.stdout.strip() else "", made


def test_the_startup_script_reports_the_commit_the_deploy_waits_for():
    """CI waits for the guest attribute mh/boot to read "ok <commit>"; the startup script must write exactly that."""
    startup = (ROOT / "deploy" / "vm" / "startup.sh").read_text()
    deploy = (WORKFLOWS / "deploy.yml").read_text()
    assert _startup_result(0, A) == f"ok {A}"
    assert _startup_result(1, A) == f"failed {A}"
    assert _startup_result(3, A, previous=B) == f"failed {A}: rolled back to {B}"
    assert "guest-attributes/mh/boot" in startup and 'report "$(result "$status")"' in startup
    assert "--query-path mh/boot" in VM_SSH.read_text() and "result=$(vm_read)" in deploy
    assert 'vm_await "$left" "ok $GITHUB_SHA" "failed $GITHUB_SHA*"' in deploy


def test_a_rollback_after_a_failed_smoke_task_names_the_failed_commit_and_ends_rolled_back_only_when_back():
    """The deploy reads "rolled back to <commit>" as: the VM runs that commit again, healthy. A rollback that did not
    get there must not end that way, and production_needs reads the commit it ends with."""
    module = _production_needs()
    back = _startup_result(0, A, failed=B)
    assert back == f"failed {B}: the smoke task failed; rolled back to {A}" and module.vm_runs(back) == A
    for status in (1, 3, 4):
        report = _startup_result(status, A, failed=B, previous=B)
        assert report.startswith(f"failed {B}: the smoke task failed") and "rolled back to" not in report
        assert module.vm_runs(report) == "", report
    assert _startup_result(3, A, failed=B, previous=B).endswith(f"so the VM runs {B} again")
    startup = (ROOT / "deploy" / "vm" / "startup.sh").read_text()
    # The commit it goes to is checked before anything is fetched, and the mode reaches boot.sh unchanged.
    assert startup.index("REF=${MH_ROLLBACK_TO:-}") < startup.index("^[0-9a-f]{40}$") < startup.index("fetch -q origin")


def test_a_rollback_goes_to_the_commit_it_is_given_and_reports_the_one_that_failed(tmp_path: Path):
    smoke = {"MH_DEPLOY_MODE": "rollback", "MH_ROLLBACK_FOR": "smoke"}
    code, made, reports = _startup_setup(tmp_path, {**smoke, "MH_ROLLBACK_TO": A})
    assert code == 0 and made == f"MODE=rollback REF={A} FAILED={B} WHY=the smoke task failed", made
    assert reports == ["running"]
    _code, made, _reports = _startup_setup(
        tmp_path, {"MH_DEPLOY_MODE": "rollback", "MH_ROLLBACK_TO": A, "MH_ROLLBACK_FOR": "boot"}
    )
    assert made.endswith("WHY=its boot failed")
    # An update or a boot goes to the commit in mh-ref, and reports it as it always has.
    code, made, _reports = _startup_setup(tmp_path, {"MH_DEPLOY_MODE": "update"})
    assert code == 0 and made == f"MODE=update REF={B} FAILED= WHY="


@pytest.mark.parametrize("given", ["", "main", A[:12], f"{A};reboot"])
def test_a_rollback_without_a_whole_commit_stops_before_it_touches_anything(tmp_path: Path, given: str):
    rollback = {"MH_DEPLOY_MODE": "rollback", "MH_ROLLBACK_FOR": "smoke", "MH_ROLLBACK_TO": given}
    code, _made, reports = _startup_setup(tmp_path, rollback)
    assert code == 1
    assert reports[0] == "running" and reports[1].startswith(f"failed {B}: the smoke task failed, and going back to")
    assert "rolled back to" not in reports[1]


def test_the_commit_to_go_back_to_is_the_edges_the_last_to_pass_its_smoke_task():
    back_to = _production_needs().back_to
    edge = f"host/mh/edge:{A}"
    assert back_to(f"ok {A}", edge)[0] == A
    commit, why = back_to(f"ok {B}", edge)
    assert commit == A and B[:8] in why and A[:8] in why, "the edge's wins, and the log says the two differed"
    assert back_to(f"failed {B}: the smoke task failed; rolled back to {A}", edge)[0] == A
    assert back_to(f"ok {B}", "")[0] == B, "the VM's, when the edge's cannot be read"
    assert back_to(f"ok {B}", "host/mh/edge")[0] == B
    for boot in ("", "running", f"failed {B}"):
        assert back_to(boot, "")[0] == "", boot


def test_the_commit_the_vm_runs_is_read_from_its_report():
    vm_runs = _production_needs().vm_runs
    assert vm_runs(f"ok {A}") == A and vm_runs(f" ok {A}\n") == A
    assert vm_runs(f"failed {B}: rolled back to {A}") == A, "a failed update's rollback"
    for report in ("", "running", "ok", "ok main", f"failed {A}", f"failed {B}: rollback failed, a service is down"):
        assert vm_runs(report) == "", report


def test_the_vm_state_lives_on_the_data_disk():
    """A deploy replaces the VM and its boot disk, so everything that must survive is under the mount."""
    startup = (ROOT / "deploy" / "vm" / "startup.sh").read_text()
    release = (ROOT / "deploy" / "terraform" / "release" / "main.tf").read_text()
    assert "/dev/disk/by-id/google-data" in startup and 'device_name = "data"' in release
    assert 'mount -o discard,defaults "$DEV" "$STATE"' in startup
    postgres = (UNITS / "mh-postgres.service").read_text()
    assert "-v /var/lib/meta-harness/postgres:/var/lib/postgresql/data" in postgres
    temporal = (UNITS / "mh-temporal.service").read_text()
    assert "--db-filename /var/lib/meta-harness/temporal.db" in temporal


# A postgres image reference: "postgres:" then a tag, so volume paths such as
# "postgres:/var/lib/postgresql/data" and the compose service key do not match.
POSTGRES_IMAGE = re.compile(r"(?<![\w/.-])postgres:(?P<tag>\w[\w.-]*)(?:@sha256:(?P<digest>[^\s\"']*))?")


def test_every_postgres_image_is_pinned_to_one_multi_platform_digest():
    """A tag can be pushed again; the digest names the one image the VM, compose and CI all run."""
    files = [
        UNITS / "mh-postgres.service",
        ROOT / "compose.yaml",
        WORKFLOWS / "control-plane.yml",
        WORKFLOWS / "e2e.yml",
    ]
    refs = [(path.name, match) for path in files for match in POSTGRES_IMAGE.finditer(path.read_text())]
    assert sorted(name for name, _ in refs) == [
        "compose.yaml",
        "control-plane.yml",
        "e2e.yml",
        "mh-postgres.service",
    ]
    for name, match in refs:
        assert match["tag"] == "16.4", (name, match[0])
        assert match["digest"] and re.fullmatch(r"[0-9a-f]{64}", match["digest"]), (name, match[0])
    assert len({match["digest"] for _, match in refs}) == 1, [match[0] for _, match in refs]


def test_every_shell_script_a_workflow_or_the_vm_runs_parses():
    """A quote left open in one step stopped every deploy until it was fixed, and only a run on main found it.
    Each workflow step that runs in bash, and each shell script in the repo, must parse."""
    import yaml

    scripts = {}
    for workflow in sorted(WORKFLOWS.glob("*.yml")):
        found = yaml.safe_load(workflow.read_text())
        for name, job in (found.get("jobs") or {}).items():
            for at, step in enumerate(job.get("steps") or []):
                shell = step.get("shell") or job.get("defaults", {}).get("run", {}).get("shell") or "bash"
                if "run" in step and shell.split()[0] == "bash":
                    # An expression is filled in before bash reads the step, so it stands for a plain word here.
                    run = re.sub(r"\$\{\{.*?\}\}", "X", step["run"], flags=re.S)
                    scripts[f"{workflow.name} {name} {step.get('name', at)}"] = run
    files = subprocess.run(["git", "ls-files", "*.sh"], cwd=ROOT, capture_output=True, text=True, check=True)
    for path in files.stdout.split():
        scripts[path] = (ROOT / path).read_text()
    assert len(scripts) > 50, "the workflows were not read"
    broken = {}
    for where, script in scripts.items():
        checked = subprocess.run(["bash", "-n"], input=script, capture_output=True, text=True)
        if checked.returncode:
            broken[where] = checked.stderr.strip()
    assert broken == {}


def _check_jobs() -> dict[str, dict]:
    """The jobs of the two check workflows by name, without the two that only say which jobs to skip."""
    import yaml

    found = {}
    for workflow in ("control-plane.yml", "e2e.yml"):
        for job in yaml.safe_load((WORKFLOWS / workflow).read_text())["jobs"].values():
            found[job["name"]] = job
    return {name: job for name, job in found.items() if "which" not in name}


def _whole(name: str) -> str | None:
    """The check a part job stands under: its result job's name, which the scope job lists and the deploy waits for.
    None for a job that is no part."""
    if name.startswith("sandbox check part "):
        return "sandbox runs this repo's checks"
    whole, part, _ = name.partition(" part (")
    return whole if part else None


def test_the_deploy_workflow_waits_for_every_check_main_runs():
    """A renamed CI job would leave the deploy waiting for a check that never comes."""
    scope, checks = _checks_scripts()
    # A pull request's own reports of what it adds unchecked never run on main, so no deploy waits for them. The
    # sandbox check's parts have one result, "sandbox runs this repo's checks", and that is the one waited for.
    on_main = {
        name
        for name, job in _check_jobs().items()
        if "github.event_name == 'pull_request'" not in job["if"] and not _whole(name)
    }
    assert set(checks.REQUIRED) == on_main
    assert set().union(*scope.SKIPS.values()) == {n for n in _check_jobs() if not _whole(n)}
    # Each part's check has its result job, under a name that does not start the part's: Muxxy finds a check's job by
    # the name before " (" (planner/check_limits.py), and a part must not find its result job too.
    for name in _check_jobs():
        if whole := _whole(name):
            assert whole in _check_jobs() and not name.startswith(f"{whole} ("), name


def test_the_deploy_workflow_signs_in_with_what_the_platform_stack_creates():
    platform = (ROOT / "deploy" / "terraform" / "platform" / "main.tf").read_text()
    deploy = (WORKFLOWS / "deploy.yml").read_text()
    assert "workloadIdentityPools/github/providers/github" in deploy
    assert 'workload_identity_pool_provider_id = "github"' in platform
    assert 'account_id   = "mh-deploy-sa"' in platform and "mh-deploy-sa@${{ env.PROJECT }}" in deploy
    assert "projects/${{ env.PROJECT_NUMBER }}/locations/global/workloadIdentityPools" in deploy
    assert "assertion.ref=='refs/heads/main'" in platform


def test_the_release_stack_gets_the_commit_and_the_image_the_workflow_built():
    deploy = (WORKFLOWS / "deploy.yml").read_text()
    release = (ROOT / "deploy" / "terraform" / "release" / "main.tf").read_text()
    assert '-var "commit=${{ github.sha }}" -var "edge_image=$EDGE_IMAGE"' in deploy
    assert '/mh/edge"\' "$settings"):${{ github.sha }}' in deploy
    # A deploy keeps the VM: no -replace, so running tasks survive a merge.
    assert "-replace=" not in deploy
    assert re.search(r'startup-script\s+= file\("\$\{path.module\}/../../vm/startup.sh"\)', release)


def test_the_edge_reads_every_sign_in_setting_the_release_stack_gives_it():
    """A renamed variable on either side would start the edge without sign-in, or refuse to start it."""
    release = (ROOT / "deploy" / "terraform" / "release" / "main.tf").read_text()
    # The edge reads the console's addresses through console_links.py, which the services share.
    edge = "".join((ROOT / "src" / "meta_harness" / path).read_text() for path in ("edge/app.py", "console_links.py"))
    declared = (ROOT / "src" / "meta_harness" / "environment.py").read_text()
    for name in (
        "MH_GOOGLE_CLIENT_ID",
        "MH_CONSOLE_ORIGIN",
        "MH_STREAM_ORIGIN",
        "MH_CONSOLE_OPERATORS",
        "MH_SERVICE_KEY",
        "MH_SESSION_KEY",
    ):
        assert name in release, name
        # The edge reads a setting by its declaration in environment.py, which holds the variable's name.
        assert f"environment.{name}()" in edge or f'"{name}"' in edge, name
        assert f'{name} = Setting("{name}"' in declared, name
    assert "MH_EDGE_IAP_AUDIENCE" not in release


def test_the_vm_s_services_get_the_console_s_addresses_the_edge_gets():
    """The release stack gives the VM the console's addresses as metadata, and boot.sh writes that metadata as the
    services' MH_CONSOLE_ORIGIN, the setting console_links.py reads: a renamed key on either side links nothing."""
    release = (ROOT / "deploy" / "terraform" / "release" / "main.tf").read_text()
    boot = (ROOT / "deploy" / "vm" / "boot.sh").read_text()
    assert "mh-console-origin = local.console_origins" in release
    assert "MH_CONSOLE_ORIGIN   = local.console_origins" in release, "the edge gets the same addresses"
    assert "/attributes/mh-console-origin" in boot and 'echo "MH_CONSOLE_ORIGIN=$console_origin"' in boot
    assert 'SETTING = "MH_CONSOLE_ORIGIN"' in (ROOT / "src" / "meta_harness" / "console_links.py").read_text()


def test_the_console_address_forwards_everything_to_the_edge_and_nothing_else_signs_in():
    release = (ROOT / "deploy" / "terraform" / "release" / "main.tf").read_text()
    platform = (ROOT / "deploy" / "terraform" / "platform" / "main.tf").read_text()
    variables = (ROOT / "deploy" / "terraform" / "platform" / "variables.tf").read_text()
    assert 'variable "console_site"' in variables
    assert 'resource "google_firebase_hosting_site" "console"' in platform
    assert 'glob = "**"' in release and "service_id = google_cloud_run_v2_service.edge.name" in release
    # Firebase Hosting calls without credentials: Cloud Run is open, IAP is off, and the edge's session decides.
    assert "iap_enabled         = false" in release
    assert 'member   = "allUsers"' in release
    assert "iap_web_cloud_run_service_iam_member" not in platform


def test_a_deploy_updates_the_running_vm_in_place_unless_terraform_replaced_it():
    deploy = (WORKFLOWS / "deploy.yml").read_text()
    release = (ROOT / "deploy" / "terraform" / "release" / "main.tf").read_text()
    platform = (ROOT / "deploy" / "terraform" / "platform" / "main.tf").read_text()
    assert "if: steps.release_plan.outputs.boots == 'false'" in deploy
    # Whether the VM boots by itself comes from Terraform's plan: replaced, or created by the first deploy to a
    # project, when an update over SSH would run on top of its first boot.
    assert 'select(.address == "google_compute_instance.vm")' in deploy and 'index("delete") != null' in deploy
    assert '.change.actions == ["create"]' in deploy
    # A new machine type stops and starts the VM, which boots the commit: no update over SSH on top of it.
    assert ".change.before.machine_type != .change.after.machine_type" in deploy
    assert "allow_stopping_for_update = true" in release
    assert "terraform apply -input=false vm.tfplan" in deploy
    # A failed resize never leaves the VM stopped: it is started, and put back on its old type if it must be.
    assert "if: failure() && steps.apply.outcome == 'failure'" in deploy
    assert "gcloud compute instances start mh-vm" in deploy and "set-machine-type mh-vm" in deploy
    vm_ssh = VM_SSH.read_text()
    assert "--tunnel-through-iap" in vm_ssh and "systemd-run --wait --collect" in vm_ssh
    assert '--setenv=MH_DEPLOY_MODE=$(printf %q "$mode")' in vm_ssh
    assert 'vm_startup "mh-update-${GITHUB_RUN_ID}" update' in deploy
    assert re.search(r'enable-oslogin\s+= "TRUE"', release)
    assert '"roles/iap.tunnelResourceAccessor"' in platform and '"roles/compute.osAdminLogin"' in platform


def test_the_update_logs_in_until_the_vm_takes_the_jobs_key_and_starts_the_update_once():
    deploy = (WORKFLOWS / "deploy.yml").read_text()
    for step in ("update the running VM in place", "put the VM back on the commit before"):
        run = deploy.split(f"- name: {step}")[1].split("- name:")[0]
        assert run.index("vm_login") < run.index("vm_startup"), "the login that does nothing comes first"
        assert run.count("vm_startup") == 1, "the update itself is not in the retry loop"
    vm_ssh = VM_SSH.read_text()
    login = vm_ssh[vm_ssh.index("vm_login() {") : vm_ssh.index("\n}\n", vm_ssh.index("vm_login() {"))]
    assert "tries=${1:-6}" in login and "vm_ssh true 120" in login and "systemd-run" not in login
    assert "could not log in to the VM in $tries tries" in login


def test_a_failed_smoke_task_puts_the_vm_back_before_the_edge_and_the_console_move():
    """A display change broke every task run, the smoke task failed, and the deploy left it running for 45 minutes.
    The smoke task runs once the VM runs the commit and before the edge and console move, and a failure puts the
    VM back on the commit it ran before, read before the VM moved."""
    deploy = (WORKFLOWS / "deploy.yml").read_text()
    job = deploy.split("\n  deploy:\n")[1]
    steps = re.findall(r"^      - name: (.+)$", job, re.M)
    order = [
        "read the commit to go back to if this deploy fails",
        "move the VM to the commit",
        "wait for the VM to boot the commit",
        "run a smoke task through the deployed system",
        "put the VM back on the commit before",
        "name the commit the VM runs in its metadata",
        "move the edge and the console to the commit",
        "publish the deployed version as a release",
        "open an issue for the failed deploy",
    ]
    assert [step for step in steps if step in order] == order
    before = job.split("- name: read the commit to go back to if this deploy fails")[1].split("- name:")[0]
    assert "id: before" in before and "gcloud run services describe mh-edge" in before
    assert 'BOOT="$boot" IMAGE="$image" python3 deploy/production_needs.py back' in before
    rollback = job.split("- name: put the VM back on the commit before")[1].split("- name:")[0]
    # Only a smoke task that ran and failed, or a boot that failed, puts the VM back: a login that failed checked
    # nothing.
    assert "steps.smoke.outputs.result == 'failed'" in rollback and "steps.smoke.outcome" not in rollback
    assert "steps.release_plan.outputs.boots == 'true'" in rollback
    assert "startsWith(steps.wait.outputs.result, format('failed {0}', github.sha))" in rollback
    assert "BACK: ${{ steps.before.outputs.commit }}" in rollback, "never written into the script"
    assert "add-metadata" not in rollback, "one step names the commit, for every way the VM went back"
    smoke = job.split("- name: run a smoke task through the deployed system")[1].split("- name:")[0]
    assert 'echo \\"[smoke] exit \\$?\\"' in smoke, "the smoke script's own status, not the connection's"
    issue = job.split("- name: open an issue for the failed deploy")[1]
    assert "steps.smoke.outcome" in issue and "rollback.txt" in issue and "steps.platform.outputs.applied" in issue
    assert "Task runs were not checked again after the VM went back." in issue
    # Each step that can run long has a limit, so a job that runs out never skips going back or the issue.
    for name in ("drain the sandboxes before the VM is replaced", "run a smoke task through the deployed system"):
        assert "timeout-minutes:" in job.split(f"- name: {name}")[1].split("- name:")[0], name
    assert "timeout-minutes:" in rollback
    assert "BACK_WHY: ${{ steps.before.outputs.why }}" in issue and "The commit to go back to:" in issue


def _deploy_steps() -> list[dict]:
    """The deploy job's steps, as the workflow file lists them."""
    import yaml

    return yaml.safe_load((WORKFLOWS / "deploy.yml").read_text())["jobs"]["deploy"]["steps"]


def _drain_times(tmp_path: Path) -> dict[str, int]:
    """What the step that works out the drain's times answers, in minutes: `wait` and `minutes`."""
    outputs = tmp_path / "drain-outputs"
    env = {**os.environ, "GITHUB_OUTPUT": str(outputs)}
    script = _step_run("work out how long a drain may last")
    subprocess.run(["bash", "-e", "-c", script], cwd=ROOT, env=env, check=True)
    return {name: int(value) for name, value in (line.split("=") for line in outputs.read_text().splitlines())}


def test_the_drain_waits_as_long_as_the_longest_task_may_run_and_the_job_leaves_room_for_it(tmp_path: Path):
    """A drain cut short interrupts long tasks. The step's limit is longer than its own wait, so only the wait running
    out goes on to the apply, and the job's limit holds the wait and the rest of a deploy that goes back."""
    import yaml

    job = yaml.safe_load((WORKFLOWS / "deploy.yml").read_text())["jobs"]["deploy"]
    drain = next(step for step in job["steps"] if step.get("name") == "drain the sandboxes before the VM is replaced")
    profiles = json.loads((ROOT / "config" / "harness_profiles.json").read_text())["profiles"]
    longest = max(profile["max_minutes"] for profile in profiles.values())
    assert _drain_times(tmp_path)["wait"] == longest + 10
    assert drain["env"]["WAIT"] == "${{ steps.drain.outputs.wait }}" and "WAIT * 60" in drain["run"]
    assert drain["timeout-minutes"] > longest + 10 and "continue-on-error" not in drain
    assert drain["timeout-minutes"] + 150 <= job["timeout-minutes"] <= 360, (
        "the drain, a deploy that goes back, GitHub's most"
    )


def test_the_drains_end_time_covers_its_wait_and_every_step_until_the_new_vms_boot_ends_it(tmp_path: Path):
    """An end time before the VM restarted would start tasks on a VM about to stop. One long after it would keep Muxxy
    from starting anything when the deploy could not end its drain."""
    steps = _deploy_steps()
    names = [step.get("name") for step in steps]
    drain, booted = (
        names.index("drain the sandboxes before the VM is replaced"),
        names.index("wait for the VM to boot the commit"),
    )
    times = _drain_times(tmp_path)
    # An in-place update restarts no VM, so its step never runs under a drain.
    after = [step for step in steps[drain + 1 : booted + 1] if step["name"] != "update the running VM in place"]
    assert len(after) == 3, "a new step before the boot has ended the drain takes time too"
    left_after_the_wait = steps[drain]["timeout-minutes"] - times["wait"]
    limits = [_limit_of_a_vm_that_boots(step) for step in after]
    assert times["minutes"] == times["wait"] + left_after_the_wait + sum(limits), (
        "a step's limit changed: change the minutes in the step that works out how long a drain may last"
    )
    assert 'drain.sh on $DRAIN_MINUTES"' in steps[drain]["run"]
    assert steps[drain]["env"]["DRAIN_MINUTES"] == "${{ steps.drain.outputs.minutes }}"


def _limit_of_a_vm_that_boots(step: dict) -> int:
    """A step's limit in a deploy that stops the VM and starts it again, in minutes."""
    either = re.fullmatch(
        r"\$\{\{ steps\.release_plan\.outputs\.boots == 'true' && (\d+) \|\| \d+ \}\}", str(step["timeout-minutes"])
    )
    return int(either[1]) if either else step["timeout-minutes"]


END_DRAIN = "end the drain of a deploy that stopped before the VM restarted"
OVER = "tell the main server that this deploy is over"


def test_a_deploy_that_fails_or_is_canceled_ends_its_drain():
    """Only the new VM's boot ended a deploy's drain, so a deploy that stopped before it left Muxxy starting nothing."""
    steps = _deploy_steps()
    names = [step.get("name") for step in steps]
    end = steps[names.index(END_DRAIN)]
    assert end["if"] == "(failure() || cancelled()) && steps.draining.outcome != 'skipped'"
    draining = [step["name"] for step in steps if step.get("id") == "draining"]
    assert draining == ["drain the sandboxes before the VM is replaced"], "the one step that starts a drain"
    assert [step["name"] for step in steps if "drain.sh on" in step.get("run", "")] == draining
    assert "drain.sh off" in end["run"]
    # It never fails the job further, and GitHub stops a canceled job's last steps after five minutes.
    assert end["continue-on-error"] is True and end["timeout-minutes"] < 5
    # Only the deploy's word that it is over comes after it, and the issue, which runs only once a step before failed.
    assert names[names.index(END_DRAIN) + 1 :] == [OVER, "open an issue for the failed deploy"]
    assert steps[-1]["if"] == "failure()"


def test_ending_the_drain_tries_three_times_and_never_fails(tmp_path: Path):
    run, calls = _run_step(tmp_path, END_DRAIN, {}, [f"ok {B}"])
    assert run.returncode == 0, run.stdout + run.stderr
    assert sum("drain.sh off" in call for call in calls) == 3
    assert "it ends by itself at its end time" in run.stdout


@pytest.mark.parametrize(("given", "size"), [("", "e2-highmem-16"), ("n2-highmem-32", "n2-highmem-32")])
def test_a_deploy_keeps_the_machine_type_the_main_server_runs_unless_it_is_given_one(
    tmp_path: Path, given: str, size: str
):
    """Nothing but the person who starts a deploy by hand changes the main server's size, so no pass of the planner's,
    and no ask left from before added servers, stops the tasks on it."""
    run, calls = _run_size_step(tmp_path, given)
    assert run.returncode == 0, run.stdout + run.stderr
    assert (tmp_path / "outputs").read_text() == f"machine_type={size}\n"
    assert not [call for call in calls if "ssh" in call], "the main server is asked nothing"


def test_a_deploy_given_no_machine_type_of_google_clouds_stops_before_it_changes_anything(tmp_path: Path):
    run, _calls = _run_size_step(tmp_path, "large; rm -rf /")
    assert run.returncode == 1 and "is not a Compute Engine machine type" in run.stdout


def _run_size_step(tmp_path: Path, given: str):
    """Runs the step that works out the VM's size on a VM at e2-highmem-16. Returns the run and gcloud's calls."""
    bin_dir, calls = tmp_path / "bin", tmp_path / "gcloud-calls"
    bin_dir.mkdir()
    calls.touch()
    (bin_dir / "gcloud").write_text(f'#!/bin/bash\necho "$*" >>{calls}\necho e2-highmem-16\n')
    (bin_dir / "gcloud").chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "ZONE": "z",
        "PROJECT": "p",
        "GIVEN": given,
        "GITHUB_OUTPUT": str(tmp_path / "outputs"),
    }
    script = _step_run("work out the VM's size")
    run = subprocess.run(["bash", "-e", "-c", script], cwd=tmp_path, env=env, capture_output=True, text=True)
    return run, calls.read_text().splitlines()


@pytest.mark.parametrize(
    ("script", "args", "runs"),
    [
        ("drain.sh", ["on", "210"], "scheduler|drain|on|--minutes|210"),
        ("drain.sh", ["on"], "scheduler|drain|on"),
        ("drain.sh", ["off"], "scheduler|drain|off"),
        ("drain.sh", ["off", "the deploy stopped"], "scheduler|drain|off|--reason|the deploy stopped"),
        # The slots held, never the tasks that run: a task between its runs has no sandbox to wait for.
        ("drain.sh", ["running"], "scheduler|sandboxes"),
        ("servers.sh", [], "deploy|servers"),
        ("servers.sh", ["--keys", "mh-server-1,mh-server-2"], "deploy|servers|--keys|mh-server-1,mh-server-2"),
        ("servers.sh", ["--there", '{"mh-server-1": {}}'], 'deploy|servers|--there|{"mh-server-1": {}}'),
        ("servers.sh", ["--over", "900"], "deploy|servers|--over|900"),
    ],
)
def test_the_scripts_a_deploy_runs_on_the_vm_run_these_commands(
    tmp_path: Path, script: str, args: list[str], runs: str
):
    (tmp_path / "env").write_text("MH_SERVICE_KEY=k\n")
    (tmp_path / "sudo").write_text('#!/bin/bash\nshift 4\nIFS="|"\necho "$*"\n')
    (tmp_path / "sudo").chmod(0o755)
    text = (ROOT / "deploy" / "vm" / script).read_text()
    assert ".venv/bin/mh" in text
    text = text.replace("/etc/meta-harness/env", str(tmp_path / "env")).replace("/opt/meta-harness", str(tmp_path))
    env = {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"}
    run = subprocess.run(["bash", "-c", text, script, *args], env=env, capture_output=True, text=True)
    assert (run.returncode, run.stdout.strip()) == (0, runs), run.stderr


def test_an_update_keeps_the_databases_running_and_swaps_services_one_at_a_time():
    boot = (ROOT / "deploy" / "vm" / "boot.sh").read_text()
    branch = boot[boot.index('if [ "$MODE" = boot ]; then') :]
    assert branch[branch.index("else") : branch.index("\nfi\n")] == 'else\n  update_services "$MODE"'
    services = (ROOT / "deploy" / "vm" / "services.sh").read_text()
    start = services.index("update_services() {")
    update = services[start : services.index("\n}\n", start)]
    assert "mh-postgres" not in update.replace("systemctl start mh-postgres mh-temporal", "")
    assert "systemctl start mh-postgres mh-temporal" in update
    assert update.index("swap_services") < update.index("restart mh-worker")
    # A gateway or egress restart disturbs running sandbox model calls, so each restarts only when it changed.
    assert "changed samples/temporal-run-task/egress-proxy samples/temporal-run-task/Makefile" in services
    assert "if egress_changed || ! verify_egress; then\n    restart mh-egress" in update
    assert "verify_egress" in update
    assert 'if gateway_changed; then\n    swap_gateway "$GW_REL"' in update
    startup = (ROOT / "deploy" / "vm" / "startup.sh").read_text()
    assert startup.index("MH_PREVIOUS_COMMIT=$(git") < startup.index("checkout -q -f FETCH_HEAD")


def test_a_deploy_applies_the_platform_stack_before_the_release_stack_and_only_past_the_guard():
    """An infrastructure change needs no one to run Terraform: the merge applies it, platform first,
    because the release stack reads the platform's outputs."""
    deploy = (WORKFLOWS / "deploy.yml").read_text()
    platform = deploy.index("working-directory: deploy/terraform/platform")
    release = deploy.index("working-directory: deploy/terraform/release")
    assert platform < release
    step = deploy[platform:release]
    assert "terraform plan -input=false -detailed-exitcode -out=platform.tfplan" in step
    # The guard reads the plan before the apply, and the apply is of that plan, not a new one.
    assert step.index("deploy/platform_guard.py") < step.index("terraform apply -input=false platform.tfplan")


def test_the_platform_stack_lets_the_deploy_account_apply_it():
    platform = (ROOT / "deploy" / "terraform" / "platform" / "main.tf").read_text()
    for role in (
        "roles/compute.networkAdmin",
        "roles/compute.securityAdmin",
        "roles/iam.serviceAccountAdmin",
        "roles/iam.workloadIdentityPoolAdmin",
        "roles/resourcemanager.projectIamAdmin",
        "roles/secretmanager.admin",
        "roles/artifactregistry.admin",
        "roles/serviceusage.serviceUsageAdmin",
        "roles/firebase.admin",
        "roles/storage.admin",
    ):
        assert f'"{role}"' in platform, role


def test_only_the_deploy_account_can_configure_the_independent_health_alerts() -> None:
    grants = _stack_blocks("google_project_iam_member")
    assert {
        address: re.findall(r'"(roles/monitoring\.[^"]+)"', body)
        for address, body in grants.items()
        if '"roles/monitoring.' in body
    } == {
        "google_project_iam_member.vm": ["roles/monitoring.metricWriter"],
        "google_project_iam_member.server": ["roles/monitoring.metricWriter"],
        "google_project_iam_member.deploy": [
            "roles/monitoring.alertPolicyEditor",
            "roles/monitoring.notificationChannelEditor",
        ],
    }
    assert 'member  = "serviceAccount:${local.deploy_sa}"' in grants["google_project_iam_member.deploy"]


def test_monitoring_watches_the_planners_gauges_on_the_same_stall_deadline() -> None:
    from meta_harness.health import decisions, telemetry

    health = (ROOT / "deploy/terraform/platform/health.tf").read_text()
    metric = telemetry._METRIC.replace("/", ":", 1).replace(".", "_").replace("/", "_")
    assert f"{metric}{{" in health
    assert 'for name in ["pass_age_seconds", "reader_age_seconds", "delivery_ok"]' in health
    assert f"${{local.health_pass}} >= {decisions.STALL.total_seconds():g} " in health
    assert "notification_channels = google_monitoring_notification_channel.health[*].name" in health
    assert "email_address = distinct(var.admins)[count.index]" in health
    assert "var.operators" not in health


def test_the_deploy_can_configure_the_default_bucket_and_the_two_edge_log_views() -> None:
    """Cloud Logging checks the parent bucket at creation and the named view on later deploys."""
    platform = (ROOT / "deploy" / "terraform" / "platform" / "main.tf").read_text()
    assert 'log_bucket     = "projects/${var.project}/locations/global/buckets/_Default"' in platform
    grant = _stack_blocks("google_project_iam_member")["google_project_iam_member.deploy_edge_log_views"]
    assert 'member  = "serviceAccount:${local.deploy_sa}"' in grant
    assert 'role    = "roles/logging.configWriter"' in grant
    condition = re.search(r"condition \{.*?expression\s*=\s*<<-EOT\n(.*?)\n\s*EOT", grant, re.S)
    assert condition
    assert " ".join(condition[1].split()) == (
        'resource.name == "${local.log_bucket}" || '
        'resource.name == "${local.log_bucket}/views/mh-edge-measurements" || '
        'resource.name == "${local.log_bucket}/views/mh-edge-requests"'
    )


def test_the_deploy_and_vm_cannot_read_project_wide_logs() -> None:
    """Only the edge reads project logs, for the console's Logs page."""
    grants = _stack_blocks("google_project_iam_member")
    assert {
        address: re.findall(r'"(roles/logging\.[^"]+)"', body)
        for address, body in grants.items()
        if '"roles/logging.' in body
    } == {
        "google_project_iam_member.vm": ["roles/logging.logWriter"],
        "google_project_iam_member.server": ["roles/logging.logWriter"],
        "google_project_iam_member.deploy_edge_log_views": ["roles/logging.configWriter"],
        "google_project_iam_member.vm_edge_view": ["roles/logging.viewAccessor"],
        "google_project_iam_member.edge_reads_logs": ["roles/logging.viewer"],
    }
    assert 'member  = "serviceAccount:${local.edge_sa}"' in grants["google_project_iam_member.edge_reads_logs"]
    grant = grants["google_project_iam_member.vm_edge_view"]
    assert "for_each = google_logging_log_view.edge" in grant
    assert 'member   = "serviceAccount:${local.vm_sa}"' in grant
    assert "condition {" in grant
    assert r'expression = "resource.name == \"${each.value.id}\""' in grant


def test_the_vm_can_read_all_edge_revisions_but_no_other_stdout() -> None:
    views = _stack_blocks("google_logging_log_view")["google_logging_log_view.edge"]
    assert "bucket = local.log_bucket" in views
    assert "name   = each.key" in views
    assert re.findall(r'^\s+(mh-edge-\S+)\s+= "(.*)"$', views.replace('\\"', '"'), re.M) == [
        ("mh-edge-measurements", 'log_id("run.googleapis.com/stdout") AND labels.mh_measurement="edge_request"'),
        ("mh-edge-requests", 'log_id("run.googleapis.com/requests")'),
    ]
    assert 'filter = join(" AND ", [' in views
    assert re.findall(r'^\s+"(.*)",$', views.replace('\\"', '"'), re.M) == [
        'source("projects/${var.project}")',
        'resource.type="cloud_run_revision"',
        'resource.labels.location="${var.region}"',
        'resource.labels.service_name="mh-edge"',
    ]
    assert "each.value," in views


def test_the_vm_works_out_its_run_slots_from_its_own_memory():
    """The machine type in variables.tf is the one edit a resize needs: boot writes MH_MAX_SANDBOXES from
    capacity.py's rule, and no file names a count of runs that would go stale when the machine changes."""
    boot = (ROOT / "deploy" / "vm" / "boot.sh").read_text()
    # A run that fails falls through to the check below, whose message names what to do.
    assert 'slots=$(sudo -u mh python3 -I "$MH/src/meta_harness/capacity.py" || true)' in boot
    assert 'echo "MH_MAX_SANDBOXES=$slots"' in boot
    assert not re.search(r"MH_MAX_SANDBOXES=\d", boot), "boot works the count out, it does not write one down"
    variables = (ROOT / "deploy" / "terraform" / "release" / "variables.tf").read_text()
    comment = re.search(r'variable "machine_type" \{(.*?)default', variables, re.S)[1]
    assert "capacity.py" in comment and not re.search(r"\b\d+ runs\b", comment)


def test_capacity_runs_on_the_systems_python_alone():
    """Boot runs capacity.py with the system's Python before any release is installed, so it imports nothing
    outside the standard library."""
    source = (ROOT / "src" / "meta_harness" / "capacity.py").read_text()
    imported = set(re.findall(r"^(?:from|import) (\w+)", source, re.M))
    assert imported <= {"__future__", "json", "math", "sys", "pathlib", "typing"}, imported


def test_terraform_init_is_tried_again_after_a_passing_storage_error():
    """A deploy failed once on 'Failed to get existing workspaces: querying Cloud Storage failed'."""
    deploy = (WORKFLOWS / "deploy.yml").read_text()
    assert (
        deploy.count(
            'for try in 1 2 3; do terraform init -input=false -backend-config="bucket=$STATE_BUCKET" && break;'
        )
        == 2
    )


def test_each_plan_is_tried_again_when_reading_the_state_fails():
    """A deploy failed once on 'error loading state: Failed to open state file at gs://...'."""
    deploy = (WORKFLOWS / "deploy.yml").read_text()
    assert deploy.count("for try in 1 2 3; do") == 10, (
        "init and plan in both stacks, the edge's plan and the state it reads before it, the VM's size, the edge's "
        "commit to go back to, the end of a stopped deploy's drain, and a deploy's word that it is over. The added "
        "servers' plan has its own loop (tests/test_deploy_servers.py)"
    )
    for reads in ("vm_read", "vm_servers", "vm_keep_commit"):
        body = VM_SSH.read_text().split(f"\n{reads}() {{")[1].split("\n}")[0]
        assert "for try in 1 2 3; do" in body, reads


def test_a_deploy_blocked_by_a_failed_check_opens_an_issue_that_names_the_check():
    """A failed check on main used to open an issue saying only "The VM reported: nothing" (#116)."""
    deploy = (WORKFLOWS / "deploy.yml").read_text()
    assert "id: checks" in deploy
    assert 'if [ "${{ steps.checks.outcome }}" = "failure" ]; then' in deploy
    assert "blocked: a check failed on main" in deploy and "$(cat failed-checks.txt" in deploy


def test_the_e2e_judges_a_starter_crash_after_a_completed_workflow_by_its_result():
    stack = (ROOT / "samples" / "temporal-run-task" / "stack.sh").read_text()
    assert '[ "$status" -eq 139 ] && grep -q' in stack


def test_a_deploy_that_replaces_the_vm_drains_its_sandboxes_first():
    """#99: so no new task starts on a VM about to go, and the sandboxes alive finish, up to a ceiling."""
    deploy = (WORKFLOWS / "deploy.yml").read_text()
    drain, apply = (
        deploy.index("name: drain the sandboxes before the VM is replaced"),
        deploy.index("name: move the VM to the commit"),
    )
    assert deploy.index("name: plan the VM's move to the commit") < drain < apply
    assert "if: steps.release_plan.outputs.replaced == 'true'" in deploy[drain:apply]
    assert "drain.sh on" in deploy[drain:apply]
    assert "### Sandboxes the VM replacement interrupted" in deploy[drain:apply], "those past the ceiling are named"
    assert "$GITHUB_STEP_SUMMARY" in deploy[drain:apply]
    boot = (ROOT / "deploy" / "vm" / "boot.sh").read_text()
    assert 'drain.sh" off' in boot, "the new VM's boot ends the drain"


def test_both_plans_of_the_vm_are_given_the_size_worked_out_before_them():
    """A merge once could move the VM back to the release stack's default size."""
    deploy = (WORKFLOWS / "deploy.yml").read_text()
    size, plan = deploy.index("name: work out the VM's size"), deploy.index("name: plan the VM's move to the commit")
    assert size < plan
    step = deploy[size:plan]
    assert "GIVEN: ${{ inputs.machine_type }}" in step, "the input is read from the environment, never the script"
    assert deploy.count('[ -n "$MACHINE_TYPE" ] && sizing=(-var "machine_type=$MACHINE_TYPE")') == 2, "both plans"
    assert deploy.count('"${sizing[@]}" && break') == 2
    assert "machine_type:" in deploy[: deploy.index("concurrency:")], "Run workflow takes a machine type"


# The deployment's settings are local (git-ignored): the repo is public. The example stands in where the real
# file is missing, as in CI, which writes it from the MH_ENVIRONMENT secret only for a deploy.
EXAMPLE = ROOT / "deploy" / "environment.example.json"
REAL = ROOT / "deploy" / "environment.json"
SETTINGS = REAL if REAL.exists() else EXAMPLE
# Projects the deployment ran in before. Nothing may name them again.
RETIRED = ("meta-harness-prod", "57473592166")


def _deploy_files() -> list[Path]:
    """What deploys, runs or shows the deployment: everything but tests, which may use any name as data."""
    files = [ROOT / "Makefile", *WORKFLOWS.glob("*.yml")]
    for folder, patterns in (
        ("deploy", ("*.tf", "*.sh", "*.py", "*.md", "*.example", "*.json", "*.yaml", "*.service")),
        ("src", ("*.py",)),
        ("console/src", ("*.ts", "*.tsx")),
        ("docs", ("*.md",)),
    ):
        for pattern in patterns:
            files += (ROOT / folder).rglob(pattern)
    return [f for f in files if f not in (REAL, EXAMPLE) and "node_modules" not in f.parts]


def test_only_the_settings_file_names_the_project():
    """Moving the deployment is a change to deploy/environment.json alone: no stack, script, workflow, page or
    doc names a project, its number or its state bucket, and none names a project it used to run in."""
    settings = json.loads(SETTINGS.read_text())
    names = (settings["project"], settings["project_number"], settings["state_bucket"], *RETIRED)
    found = [(f.relative_to(ROOT), n) for f in _deploy_files() for n in names if n in f.read_text()]
    assert found == []


def test_the_real_settings_are_never_in_the_repo():
    """The repo is public: which project, bucket and site production is stays on the machines that deploy, and
    in the MH_ENVIRONMENT secret. The example has the same keys, so it shows the whole shape."""
    tracked = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    assert "deploy/environment.json" not in tracked.splitlines()
    ignored = subprocess.run(["git", "check-ignore", "-q", "deploy/environment.json"], cwd=ROOT)
    assert ignored.returncode == 0, ".gitignore must keep deploy/environment.json out"
    assert json.loads(EXAMPLE.read_text()).keys() == json.loads(SETTINGS.read_text()).keys()
    if REAL.exists():
        values = [str(v) for k, v in json.loads(REAL.read_text()).items() if k not in ("region", "zone", "github_repo")]
        files = [ROOT / f for f in tracked.splitlines() if (ROOT / f).is_file()]
        found = [(str(f.relative_to(ROOT)), v) for f in files for v in values if v in f.read_text(errors="ignore")]
        assert found == [], "a tracked file names the deployment"
    deploy = (WORKFLOWS / "deploy.yml").read_text()
    assert "secrets.MH_ENVIRONMENT" in deploy and "::add-mask::" in deploy


def test_the_settings_file_is_exactly_the_platform_stacks_settings():
    """It is passed to the platform stack with -var-file, so each key is a variable there, and none of
    those variables has a default that could stand in for a missing setting."""
    settings = json.loads(SETTINGS.read_text())
    variables = (ROOT / "deploy" / "terraform" / "platform" / "variables.tf").read_text()
    for key in settings:
        block = re.search(rf'variable "{key}" \{{(.*?)\n\}}', variables, re.S)
        assert block, f"{key} is not a platform variable"
        assert "default" not in block[1], f"{key} has a default"
    assert {"project", "project_number", "region", "zone", "state_bucket", "console_site"} <= settings.keys()


def test_both_stacks_take_their_state_bucket_from_the_settings_file():
    for stack in ("platform", "release"):
        main = (ROOT / "deploy" / "terraform" / stack / "main.tf").read_text()
        backend = re.search(r'backend "gcs" \{(.*?)\}', main, re.S)[1]
        assert "bucket" not in backend, stack
    release = (ROOT / "deploy" / "terraform" / "release" / "main.tf").read_text()
    assert "bucket = var.state_bucket" in release
    makefile = (ROOT / "Makefile").read_text()
    assert "-backend-config=bucket=$(STATE_BUCKET)" in makefile and "-var-file=$(CURDIR)/$(SETTINGS)" in makefile
    deploy = (WORKFLOWS / "deploy.yml").read_text()
    assert (
        '-var-file="$GITHUB_WORKSPACE/deploy/environment.json"' in deploy
        and '-var "state_bucket=$STATE_BUCKET"' in deploy
    )


def test_the_platform_stack_checks_the_project_number_it_is_given():
    platform = (ROOT / "deploy" / "terraform" / "platform" / "main.tf").read_text()
    assert "self.number == var.project_number" in platform


def test_a_change_to_documentation_alone_runs_no_check():
    """A new line in AGENTS.md ran the console's and the control plane's tests (2026-12-24)."""
    scope, _ = _checks_scripts()

    for paths in (["AGENTS.md"], ["README.md"], ["docs/technical-design.md", "AGENTS.md", ""]):
        assert scope.scope(paths) == "docs", paths
        assert set(scope.skips(paths)) == {name for name in _check_jobs() if not _whole(name)}, paths


def test_no_test_reads_the_documentation_whose_change_runs_none():
    """One that did would fail first on main, or on a later pull request that has nothing to do with it."""
    read = re.compile(r'(?:\b(?:\w*ROOT|root)|parents\[\d\])\s*/\s*"(?:AGENTS\.md|README\.md|docs\b)')
    readers = [
        path.relative_to(ROOT).as_posix() for path in (ROOT / "tests").rglob("*.py") if read.search(path.read_text())
    ]
    assert not readers, f"checks_scope.py runs no check for these files, so no test may read them: {readers}"
    for name in ("AGENTS.md", "README.md", "docs"):
        assert read.search(f'(ROOT / "{name}").read_text()'), f"the search finds a read of {name}"


def test_a_change_beside_the_consoles_source_and_docs_runs_the_checks():
    scope, _ = _checks_scripts()

    # A dependency, a build setting, any service or image code, a workflow: the checks run.
    for path in (
        "console/package-lock.json",
        "console/vite.config.ts",
        "src/meta_harness/planner/service.py",
        "images/harness-pi/server/harness.ts",
        "samples/temporal-run-task/stack.sh",
        ".github/workflows/e2e.yml",
        "config/models.json",
        "tests/test_edge.py",
    ):
        assert scope.scope(["console/src/api.ts", "AGENTS.md", path]) == "run", path
    assert scope.scope([]) == "run", "with nothing to go on, the checks run"


def test_a_change_to_the_consoles_source_alone_runs_only_the_console_check():
    """A string's wording took a five-minute Python suite (2026-11-29): no Python file had changed."""
    scope, _ = _checks_scripts()

    assert scope.scope(["console/src/features/config/SkillsView.tsx"]) == "console"
    assert scope.scope(["console/src/api.ts", "docs/technical-design.md", "README.md", "AGENTS.md"]) == "console"
    assert scope.scope(["console/package.json"]) == "run"
    assert "console web app" not in scope.SKIPS["console"] and "control plane tests" in scope.SKIPS["console"]
    workflow = (ROOT / ".github" / "workflows" / "control-plane.yml").read_text()
    console_job = workflow.split("  console-parts:", 1)[1].split("\n  console:", 1)[0]
    # Every test that reads the console's source runs there (tests/test_console_source_mark.py), and none skips.
    assert "uv run pytest -q -rs -n auto -m console_source tests | tee pytest.out" in console_job, "the scan moves"
    assert console_job.count("if: needs.scope.outputs.scope == 'console' && matrix.part == 'browser'") == 2
    assert 'if grep "SKIPPED" pytest.out; then' in console_job and "set -o pipefail" in console_job


def test_each_check_skips_only_when_the_scope_job_names_it():
    """With no list, when the scope job fails or times out, `'[]'` stands in and the check runs."""
    for name, job in _check_jobs().items():
        listed = _whole(name) or name
        quoted = listed.replace("'", "''")
        skips = f"!contains(fromJSON(needs.scope.outputs.skip || '[]'), '{quoted}') }}}}"
        assert job["if"] in (
            f"${{{{ !cancelled() && {skips}",
            f"${{{{ github.event_name == 'pull_request' && {skips}",
        ), name
        assert "scope" in job["needs"], name
    for workflow in ("control-plane.yml", "e2e.yml"):
        text = (WORKFLOWS / workflow).read_text()
        assert 'run: python3 deploy/checks_scope.py "$GITHUB_EVENT_NAME" "$GITHUB_SHA" >>"$GITHUB_OUTPUT"' in text
        assert "skip: ${{ steps.scope.outputs.skip }}" in text and "fetch-depth: 2" in text


def test_the_job_with_the_deploy_identity_runs_no_file_from_src():
    """A task's pull request can change src/, and merges on a review. The deploy job signs in to Google Cloud
    as the deploy account, so the version is worked out in a job with no identity and checked before use."""
    deploy = (WORKFLOWS / "deploy.yml").read_text()
    version_job, deploy_job = (
        deploy.split("\n  production:\n")[0].split("\n  version:\n")[1],
        deploy.split("\n  deploy:\n")[1],
    )
    assert "python3 src/" not in deploy_job and "uv run" not in deploy_job
    assert "needs: [version, production]" in deploy_job
    production = deploy.split("\n  production:\n")[1].split("\n  deploy:\n")[0]
    assert "python3 src/" not in production and "uv run" not in production
    assert "MH_VERSION: ${{ needs.version.outputs.version }}" in deploy_job
    assert '[[ "$MH_VERSION" =~ ^[0-9]+\\.[0-9]+\\.[0-9]+$ ]]' in deploy_job, "the whole answer is checked before use"
    assert "needs.version.outputs" not in deploy_job.split("steps:", 1)[1], "never written into a script"
    assert "contents: read" in version_job and "id-token" not in version_job
    assert 'TF_VAR_operators: ""' in version_job, "the workflow's secrets do not reach the version job"
    assert "persist-credentials: false" in version_job


def test_the_boot_script_does_not_run_the_version_file_as_root():
    boot = (ROOT / "deploy" / "vm" / "boot.sh").read_text()
    assert 'sudo -u mh python3 "$MH/src/meta_harness/versioning.py"' in boot
    assert 'echo "MH_VERSION=$(' not in boot, "what the file prints is checked before it is written to the environment"


def test_the_vm_runs_the_gateway_image_this_repo_names_by_version_and_digest():
    """The gateway starts with the provider keys, and nothing here checks its code: it runs the image an
    operator-merged file names, by digest, so a release republished under its tag could not change what runs."""
    services = (ROOT / "deploy" / "vm" / "services.sh").read_text()
    repo = re.search(r"^GATEWAY_IMAGE_REPO=(\S+)$", services, re.M).group(1)
    ref = (ROOT / "deploy" / "vm" / "gateway.ref").read_text().strip()
    assert re.fullmatch(re.escape(repo) + r":[0-9]+\.[0-9]+\.[0-9]+@sha256:[0-9a-f]{64}", ref)
    boot = (ROOT / "deploy" / "vm" / "boot.sh").read_text()
    assert "GW_REL=$(tr -d '[:space:]' <\"$MH/deploy/vm/gateway.ref\")" in boot
    assert 'if ! gateway_image "$GW_REL" || ! [[ "$GW_REL" =~ :[0-9]+\\.[0-9]+\\.[0-9]+@sha256:[0-9a-f]{64}$ ]]' in boot
    assert repo not in boot, "the image's name is services.sh's"
    smoke = (ROOT / "deploy" / "gateway_image.sh").read_text()
    assert repo not in smoke, "the smoke check reads the image's name from gateway.ref"


def test_the_gateway_runs_in_its_image_as_mh_svc_with_no_capabilities():
    """Root runs only the docker client; mh-svc stays outside the docker group (VL-14400)."""
    unit = (UNITS / "mh-gateway@.service").read_text()
    assert "\nUser=" not in unit
    run = re.search(r"^ExecStart=(.*?[^\\])$", unit, re.M | re.S).group(1)
    for flag in (
        "--init",
        "--network host",
        "--user ${GATEWAY_USER}",
        "--cap-drop ALL",
        "--security-opt no-new-privileges",
        "--env-file /etc/meta-harness/env",
        "--volume /etc/meta-harness/gateway-%i-serve.py:/opt/mh-gateway-serve.py:ro",
        "--entrypoint /venv/bin/python ${GATEWAY_RELEASE} -P /opt/mh-gateway-serve.py",
    ):
        assert flag in run, flag
    services = (ROOT / "deploy" / "vm" / "services.sh").read_text()
    assert '"$GATEWAY_SLOTS/gateway-$2-serve.py"' in services
    assert "GATEWAY_USER=%s:%s" in services


def test_the_smoke_check_starts_the_image_as_the_unit_does():
    """What CI checks is what the VM runs: the same flags, the same launcher and entry point."""
    smoke = (ROOT / "deploy" / "gateway_image.sh").read_text()
    for flag in (
        "--init",
        "--network host",
        "--cap-drop ALL",
        "--security-opt no-new-privileges",
        ':/opt/mh-gateway-serve.py:ro"',
        '--entrypoint /venv/bin/python "$ref" -P /opt/mh-gateway-serve.py 8080',
    ):
        assert flag in smoke, flag
    workflow = (ROOT / ".github" / "workflows" / "gateway-image.yml").read_text()
    for path in ("deploy/vm/gateway.ref", "src/meta_harness/handover.py", "deploy/vm/units/mh-gateway@.service"):
        assert f"      - {path}\n" in workflow, f"a change to {path} runs the smoke check"


def test_the_smoke_check_covers_every_gateway_route_muxxy_names():
    """A route Muxxy calls that a new gateway image dropped fails the image's check, not production. The routes are
    read from every module that calls the gateway, so a new call there fails this test until the check covers it."""
    from meta_harness import ai

    named: set[str] = set()
    for path in (ROOT / "src" / "meta_harness").rglob("*.py"):
        text = path.read_text()
        if "GATEWAY_URL()" not in text:
            continue
        for line in text.splitlines():
            if not re.search(r"@(app|router)\.", line):
                named |= {re.sub(r"\{[^}]*\}", "{}", p) for p in re.findall(r'f?"(/v1/[^"\s]+)"', line)}
    assert ai.STRUCTURED in named and "/v1/run-grants" in named, "the scan reads the modules that call the gateway"
    smoke = (ROOT / "deploy" / "gateway_image.sh").read_text()
    block = smoke[smoke.index("ROUTES=(") : smoke.index(")\nSMOKE=")]
    checked = {re.sub(r"\{[^}]*\}", "{}", r.strip().strip("'")) for r in block.splitlines()[1:] if r.strip()}
    # Talk's WebSocket is not in the gateway's OpenAPI document; its capabilities route stands for it.
    assert named - {ai.SPOKEN} <= checked, named - {ai.SPOKEN} - checked


def _secret_functions(tmp_path, gcloud: str) -> str:
    """A script holding boot.sh's secret functions, with a stand-in gcloud and no waits between tries."""
    boot = (ROOT / "deploy" / "vm" / "boot.sh").read_text()
    functions = boot[boot.index("SECRET_WAITS=(") : boot.index("umask 077")]
    stub = tmp_path / "bin" / "gcloud"
    stub.parent.mkdir()
    stub.write_text("#!/bin/bash\n" + gcloud)
    stub.chmod(0o755)
    return (
        f'set -eEuo pipefail\nPATH="{stub.parent}:$PATH"\nPROJECT=p\nlog() {{ echo "[boot] $*"; }}\n'
        + functions
        + "SECRET_WAITS=(0 0 0 0 0)\n"
    )


def _bash(script: str):
    import subprocess

    return subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=30)


def test_a_secret_read_that_fails_at_first_is_tried_again_before_the_boot_gives_up(tmp_path):
    count = tmp_path / "count"
    flaky = f'n=$(cat {count} 2>/dev/null || echo 0); echo $((n + 1)) >{count}; [ "$n" -ge 2 ] || {{ echo "UNAVAILABLE" >&2; exit 1; }}; echo sk-value'
    ran = _bash(_secret_functions(tmp_path, flaky) + 'key=$(secret ANTHROPIC_API_KEY)\necho "KEY=$key"\n')

    assert ran.returncode == 0 and ran.stdout == "KEY=sk-value\n"
    assert ran.stderr.count("reading the secret ANTHROPIC_API_KEY failed") == 2 and "try 2 of 5" in ran.stderr


def test_a_secret_that_stays_unreadable_or_is_empty_stops_the_boot_naming_it_and_writes_no_key(tmp_path):
    for gcloud in ('echo "PERMISSION_DENIED" >&2; exit 1', "exit 0"):
        ran = _bash(_secret_functions(tmp_path, gcloud) + 'key=$(secret OPENAI_API_KEY)\necho "OPENAI_API_KEY=$key"\n')

        assert ran.returncode != 0 and "OPENAI_API_KEY=" not in ran.stdout, "no empty key is written"
        assert "the secret OPENAI_API_KEY could not be read or is empty" in ran.stderr
        assert "gcloud secrets versions add OPENAI_API_KEY" in ran.stderr, "the message says what to do"
        (tmp_path / "bin" / "gcloud").unlink()
        (tmp_path / "bin").rmdir()


def test_an_optional_secret_is_nothing_when_missing_and_stops_the_boot_when_it_exists_but_cannot_be_read(tmp_path):
    missing = _bash(
        _secret_functions(tmp_path, 'echo "ERROR: NOT_FOUND: Secret not found or has no versions" >&2; exit 1')
        + 'email=$(optional_secret MH_JIRA_EMAIL)\necho "email=[$email]"\n'
    )
    assert missing.returncode == 0 and missing.stdout == "email=[]\n" and missing.stderr == ""

    (tmp_path / "bin" / "gcloud").unlink()
    (tmp_path / "bin").rmdir()
    outage = _bash(
        _secret_functions(tmp_path, 'echo "UNAVAILABLE" >&2; exit 1')
        + 'email=$(optional_secret MH_JIRA_EMAIL)\necho "email=[$email]"\n'
    )
    assert outage.returncode != 0 and "email=" not in outage.stdout
    assert "the optional secret MH_JIRA_EMAIL exists but could not be read" in outage.stderr


@pytest.mark.parametrize(
    ("answer", "key"), [('echo "NOT_FOUND" >&2; exit 1', ""), ('echo "a key of 32 characters or more"', "a key of 32")]
)
def test_the_main_server_learns_the_key_of_the_added_servers_once_the_deployment_has_one(tmp_path, answer, key):
    """A deploy from before the platform stack made it writes an empty one, which means no added servers
    (tests/run_service/test_sandbox_agent.py)."""
    boot = (ROOT / "deploy" / "vm" / "boot.sh").read_text()
    lines = "\n".join(line for line in boot.splitlines() if "servers_key" in line)
    ran = _bash(_secret_functions(tmp_path, answer) + lines)
    assert ran.returncode == 0 and ran.stdout.startswith(f"MH_SERVERS_KEY={key}"), ran.stderr
    assert key or ran.stdout == "MH_SERVERS_KEY=\n"


def test_the_boot_script_reads_no_secret_where_a_failure_would_go_unnoticed():
    """echo "NAME=$(secret NAME)" and a read in a loop's word list both succeed whatever the read did."""
    import re

    boot = (ROOT / "deploy" / "vm" / "boot.sh").read_text()
    code = [line for line in boot.splitlines() if not line.lstrip().startswith("#")]
    assert not [line for line in code if re.search(r"echo .*\$\((optional_)?secret ", line)]
    assert not [line for line in code if re.search(r"for .* in .*\$\((optional_)?secret ", line)]
    assert not [line for line in code if re.search(r"^\s*(optional_)?secret \S+ *[>|]", line)]


def test_a_newer_merge_never_cancels_the_checks_the_deploy_of_an_earlier_one_waits_for():
    """Two merges minutes apart: the first commit's checks were cancelled by the second, its deploy read the
    cancelled check as failed, stopped, and opened a 'deploy blocked' issue. On main each commit's checks are
    a concurrency group of their own; a pull request's still replace one another."""
    for name in ("control-plane.yml", "e2e.yml"):
        workflow = (WORKFLOWS / name).read_text()
        assert "-${{ github.event_name == 'pull_request' && github.ref || github.sha }}" in workflow, name
        assert "-${{ github.ref }}\n" not in workflow, name


class _GitHub:
    """GitHub's answers about one merged commit, `merge`, the commit before it, `before`, and the pull request's last
    one, `head`. A check is named by its first word, and one left out did not run. One that ran twice names both
    endings, oldest first: "failure success". GitHub lists the newest first."""

    def __init__(self, **checks: dict[str, str]) -> None:
        self.checks = checks
        self.trees = {"merge": "t1", "head": "t1"}
        self.pulls = [{"merged_at": "2026-12-13T20:00:00Z", "head": {"sha": "head"}}]

    def __call__(self, path: str) -> object:
        where = path.removeprefix("repos/o/r/")
        if where == "commits/merge/pulls":
            return self.pulls
        if where.startswith("git/commits/"):
            return {"tree": {"sha": self.trees[where.removeprefix("git/commits/")]}}
        commit = re.fullmatch(r"commits/(\w+)/check-runs\?per_page=100", where).group(1)
        ran = [(first, how) for first, ways in self.checks.get(commit, {}).items() for how in ways.split()]
        return {"check_runs": [_run(first, how, number) for number, (first, how) in enumerate(ran)][::-1]}


CHECKS = {
    "control": "control plane tests",
    "console": "console web app",
    "e2e": "zero-cost end-to-end check",
    "harness": "harness server tests",
    "sandbox": "sandbox runs this repo's checks",
}


def _run(first: str, how: str, number: int = 0) -> dict:
    """A check's run that ended this way, or that is still `running`."""
    name, done = CHECKS.get(first, first), how != "running"
    ended = {"status": "completed", "conclusion": how} if done else {"status": "in_progress", "conclusion": None}
    return {"id": number, "name": name, **ended, "html_url": f"https://x/{first}"}


def _all(how: str, **but: str) -> dict[str, str]:
    return {**dict.fromkeys(CHECKS, how), **but}


def _settled(github: _GitHub, unaltered: str = "run") -> set[str]:
    scope, checks = _checks_scripts()
    found = checks.settled("o/r", "merge", "before", scope.SKIPS[unaltered], github)
    return {first for first, name in CHECKS.items() if name in found}


def test_main_skips_each_check_that_passed_on_the_pull_request_on_the_same_files():
    """Main ran for thirteen minutes after each merge, on exactly the files that had just passed."""
    assert _settled(_GitHub(head=_all("success"))) == set(CHECKS)
    # One that did not pass there runs, however it ended. Of two runs, the newest counts.
    for how in ("failure", "cancelled", "neutral", "skipped", "running", "success failure", "success running"):
        assert _settled(_GitHub(head=_all("success", e2e=how))) == set(CHECKS) - {"e2e"}, how
    assert _settled(_GitHub(head=_all("cancelled success", e2e="failure success"))) == set(CHECKS)
    # Main moved under the pull request, or nobody merged one: the files were never tested together.
    moved, by_hand = _GitHub(head=_all("success")), _GitHub(head=_all("success"))
    moved.trees["head"] = "t2"
    by_hand.pulls = [{"merged_at": None, "head": {"sha": "head"}}]
    assert _settled(moved) == _settled(by_hand) == set()


def test_main_skips_what_the_change_cannot_alter_only_when_the_commit_before_passed_it():
    """A console change merged after one that broke the control plane must not make main look healthy."""
    not_the_consoles = set(CHECKS) - {"console"}
    console_only = {**_all("skipped"), "console": "success"}
    assert _settled(_GitHub(head=console_only, before=_all("success")), "console") == set(CHECKS)
    # A check skipped on main is one main passes, so a run of such merges skips them all.
    assert _settled(_GitHub(head=console_only, before=_all("skipped")), "console") == set(CHECKS)
    for how in ("failure", "running", "cancelled"):
        github = _GitHub(head=console_only, before=_all("success", control=how))
        assert _settled(github, "console") == set(CHECKS) - {"control"}, how
    # With main moved under it, the console's own check runs and the rest still cannot have changed.
    moved = _GitHub(head=console_only, before=_all("success"))
    moved.trees["head"] = "t2"
    assert _settled(moved, "console") == not_the_consoles
    assert _settled(_GitHub(head=_all("skipped"), before=_all("success")), "docs") == set(CHECKS)
    # A change to code is never excused by the commit before it.
    assert _settled(_GitHub(head=_all("failure"), before=_all("success"))) == set()


def test_every_check_runs_when_github_cannot_be_read(monkeypatch):
    _, checks = _checks_scripts()
    waits: list[float] = []
    monkeypatch.setattr(checks.time, "sleep", waits.append)

    def down(*args: object, **kwargs: object) -> None:
        raise subprocess.CalledProcessError(1, "gh", stderr="HTTP 503")

    monkeypatch.setattr(checks.subprocess, "run", down)
    assert checks.settled("o/r", "merge", "before", checks.REQUIRED) == []
    assert waits == [2.0, 4.0, 8.0], "a read that fails is tried again before it counts"


@pytest.mark.parametrize(
    "event, skip", [("push", ["console web app"]), ("pull_request", ["sandbox runs this repo's checks"])]
)
def test_the_scope_job_prints_the_scope_and_the_jobs_to_skip(monkeypatch, event, skip):
    scope, checks = _checks_scripts()
    asked = []
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    monkeypatch.setattr(scope, "git", lambda *args: "before\n" if args[0] == "rev-parse" else "src/a.py\n")
    monkeypatch.setattr(checks, "settled", lambda *args: asked.append(args) or ["console web app"])
    printed = scope.outputs(event, "merge")
    assert printed.splitlines() == ["scope=run", f"skip={json.dumps(skip)}"], "two outputs, one line each"
    unaltered = (["sandbox runs this repo's checks"],)
    assert asked == ([("o/r", "merge", "before", *unaltered)] if event == "push" else []), "a pull request asks nothing"


def test_the_deploy_waits_until_main_has_passed_or_skipped_every_check(monkeypatch, tmp_path):
    _, checks = _checks_scripts()
    monkeypatch.chdir(tmp_path)
    github = _GitHub(merge={})
    # What main says at each look: nothing yet, a check still running, then each one passed or skipped.
    # A check that failed and is running again has not failed.
    looks = iter([_all("skipped", e2e="failure running"), _all("skipped", e2e="failure success")])

    def pause(seconds: float) -> None:
        assert seconds == checks.LOOK_SECONDS
        github.checks["merge"] = next(looks)

    assert checks.wait("o/r", "merge", github, pause) == 0
    assert next(looks, None) is None and not checks.FAILED_CHECKS.exists()

    # A check that ended any other way stops the deploy, and the issue it opens names it and links its run.
    for how in ("failure", "cancelled", "timed_out", "neutral"):
        github.checks["merge"] = {**_all("success", control=how, e2e="running"), "deploy to Google Cloud": "failure"}
        assert checks.wait("o/r", "merge", github, pause) == 1
        assert checks.FAILED_CHECKS.read_text() == f"- control plane tests: {how}, https://x/control\n"


def test_the_deploy_keeps_looking_while_github_does_not_answer_and_gives_up_in_time(monkeypatch, tmp_path):
    _, checks = _checks_scripts()
    monkeypatch.chdir(tmp_path)
    answers = iter([checks.Unread("down"), {"check_runs": [_run(first, "success") for first in CHECKS]}])

    def once_down(path: str) -> object:
        if isinstance(answer := next(answers), Exception):
            raise answer
        return answer

    assert checks.wait("o/r", "merge", once_down, lambda _: None) == 0
    waited: list[float] = []
    assert checks.wait("o/r", "merge", _GitHub(merge=_all("running")), waited.append) == 1
    assert sum(waited) == (checks.LOOKS - 1) * checks.LOOK_SECONDS
    assert checks.FAILED_CHECKS.read_text() == "The checks did not finish in 30 minutes.\n"


def test_a_waiting_deploy_ships_its_own_commit_when_main_moves_on():
    """Each deploy once canceled itself when main had a newer commit. With merges landing faster than main's checks
    finished, every deploy stopped, and twelve in a row shipped nothing. Now the running deploy waits for its own
    checks and ships, and the concurrency group keeps the newest merge waiting behind it."""
    deploy = (WORKFLOWS / "deploy.yml").read_text()
    assert "gh run cancel" not in deploy and "actions: write" not in deploy
    wait = deploy.split("- name: wait for main's checks to pass at this commit")[1].split("- name:")[0]
    assert "commits/main" not in wait, "the wait reads only its own commit's checks"
    assert "group: deploy\n  cancel-in-progress: false" in deploy, "a running deploy is never canceled"


def test_every_platform_default_passes_its_own_validation():
    """`terraform validate` does not apply a variable's validation to its default, so a default that fails its
    own rule passed CI and stopped the deploy: "muxxy" is 5 letters, and the site rule wanted 6."""
    text = (ROOT / "deploy" / "terraform" / "platform" / "variables.tf").read_text()
    checked = 0
    for name, body in re.findall(r'variable "([\w]+)" \{(.*?)\n\}', text, re.S):
        rule = re.search(r'regex\("((?:[^"\\]|\\.)*)"', body)
        default = re.search(r"default\s*=\s*(\[[^\]]*\]|\"[^\"]*\")", body)
        if not rule or not default:
            continue
        pattern = rule.group(1).replace("\\\\", "\\")
        values = re.findall(r'"([^"]*)"', default.group(1))
        for value in values:
            assert re.fullmatch(pattern, value), f"{name}'s default {value!r} fails its own validation {pattern}"
            checked += 1
    assert checked >= 3, "the site names' defaults are checked"
    # A name of five letters is a site name Firebase accepts.
    site = re.search(r'variable "console_next_site" \{.*?regex\("([^"]+)"', text, re.S).group(1).replace("\\\\", "\\")
    assert re.fullmatch(site, "muxxy") and not re.fullmatch(site, "muxx")


def test_no_plan_prints_who_may_use_the_console() -> None:
    """The lists of people are sensitive, variable and output alike: the deploy's plan is in a public log."""
    platform = ROOT / "deploy/terraform/platform"
    for name, text in (
        ("variable", (platform / "variables.tf").read_text()),
        ("output", (platform / "outputs.tf").read_text()),
    ):
        for who in ("operators", "admins"):
            block = re.search(rf'{name} "{who}" \{{(.*?)\n\}}', text, re.DOTALL)
            assert block, f"the platform stack has no {name} {who}"
            assert re.search(r"sensitive\s*=\s*true", block.group(1)), f"the {name} {who} is not sensitive"


def test_the_sandbox_checks_parts_run_everything_the_one_command_runs():
    """The sandbox check runs in parts, side by side, to cut a pull request's wait. Between them they run what
    `make image-checks` runs as one command, and the check the deploy waits for passes only when all did."""
    workflow = (ROOT / ".github" / "workflows" / "e2e.yml").read_text()
    whole = re.search(
        r"^IMAGE_CHECKS \?= (.+)$", (ROOT / "samples/temporal-run-task/Makefile").read_text(), re.M
    ).group(1)
    parts = dict(re.findall(r"- part: (\S+)\n\s+checks: (.+)", workflow))
    assert set(parts) == {"python-a", "python-b", "console"}
    python, console = whole.split(" && cd console && ", 1)
    assert parts["console"] == f"cd console && {console}"
    # The two Python parts: the first names some test folders, the second ignores exactly those and runs the rest.
    # Across cores, as a task's agent runs them: run one at a time, the check never met the run that filled the
    # sandbox's database.
    named = parts["python-a"].split("uv run pytest -q -n auto ", 1)[1].split()
    assert named and all((ROOT / folder).is_dir() for folder in named)
    ignored = " ".join(f"--ignore={folder}" for folder in named)
    assert parts["python-b"] == f"uv sync && uv run pytest -q -n auto {ignored}"
    assert parts["python-a"].replace(" " + " ".join(named), "") == python
    # One check, under its old name, stands for all the parts.
    result = workflow.split("  image-checks:", 1)[1].split("\n  harness-server:", 1)[0]
    assert "name: sandbox runs this repo's checks" in result and "needs: [scope, image-check-parts]" in result
    assert '[ "$PARTS" = success ]' in result


def _matrix(workflow: str, job: str) -> list[dict]:
    """A job's matrix rows, as the workflow file lists them."""
    import yaml

    return yaml.safe_load((WORKFLOWS / workflow).read_text())["jobs"][job]["strategy"]["matrix"]["include"]


def test_the_control_plane_tests_split_the_suite_where_the_sandbox_check_does():
    """Three parts side by side. The first two run, between them, the folders the sandbox check's first Python part
    names, and the last ignores exactly those, so a new folder runs in it without a change here.

    The planner's folder is most of what those folders take, so it is cut by file name: the first part runs the files
    a pattern matches, with the other folders, and the second runs the planner's folder without them. Every file is
    in one of the two, a new one included. As one part the folders ran up to a 15-minute limit, which stopped the part
    four times on Dec 22, 2026 with no test failed."""
    import fnmatch

    sandbox = dict(re.findall(r"- part: (\S+)\n\s+checks: (.+)", (WORKFLOWS / "e2e.yml").read_text()))
    named = sandbox["python-a"].split("uv run pytest -q -n auto ", 1)[1].split()
    first, second, rest = _matrix("control-plane.yml", "test-parts")
    # The same pattern, run by the first part and left out by the second. The first part names every other folder.
    *others, pattern = first["tests"].split()
    assert pattern.startswith("tests/planner/test_")
    assert sorted([*others, "tests/planner"]) == sorted(named)
    assert second["tests"] == f"tests/planner --ignore-glob={pattern}"
    files = [f"tests/planner/{path.name}" for path in (ROOT / "tests/planner").glob("test_*.py")]
    matched = [name for name in files if fnmatch.fnmatchcase(name, pattern)]
    assert matched and len(matched) < len(files), "each part runs some of the planner's test files"
    # The shell reads the pattern for the first part and pytest for the second. They agree on lowercase names.
    assert all(name == name.lower() for name in files), "a planner test file's name is lowercase"
    assert rest["tests"] == " ".join(f"--ignore={folder}" for folder in named)
    # Each part keeps the lines its tests ran under a name of its own. One part runs the lint and the version check.
    assert [part["data"] for part in (first, second, rest)] == ["planner", "planner-2", "rest"]
    job = (WORKFLOWS / "control-plane.yml").read_text().split("  test-parts:", 1)[1].split("\n  test:", 1)[0]
    assert job.count("matrix.data == 'planner'") == 2
    # The step runs the tests unquoted, so the shell turns the first part's pattern into its files.
    assert "uv run pytest -q -rs -n auto $COVER $TESTS | tee pytest.out" in job


def test_the_coverage_report_runs_no_test_and_reads_what_the_test_parts_recorded():
    """The suite ran twice, once under coverage, and the coverage run set how long a pull request waited: 11 to 20
    minutes, cut off twice at its limit. Now the test parts record coverage on a pull request, with the core that adds
    almost nothing to a run, and the report only combines it."""
    import yaml

    jobs = yaml.safe_load((WORKFLOWS / "control-plane.yml").read_text())["jobs"]
    parts, report = jobs["test-parts"], jobs["quality"]
    assert parts["env"]["COVERAGE_CORE"] == "sysmon"
    run = next(
        step for step in parts["steps"] if step.get("name") == "make test, with every database test required to run"
    )
    assert (
        run["env"]["COVER"]
        == "${{ github.event_name == 'pull_request' && '--cov=src/meta_harness --cov-report=' || '' }}"
    )
    assert "uv run pytest -q -rs -n auto $COVER $TESTS | tee pytest.out" in run["run"]
    upload = next(step for step in parts["steps"] if "upload-artifact" in step.get("uses", ""))
    assert upload["with"]["include-hidden-files"] is True and upload["with"]["name"] == "coverage-${{ matrix.data }}"
    assert report["needs"] == ["scope", "test-parts"]
    script = "\n".join(step.get("run", "") for step in report["steps"])
    assert "pytest" not in script and "uv run coverage combine .coverage.*" in script
    download = next(step for step in report["steps"] if "download-artifact" in step.get("uses", ""))
    assert download["with"] == {"pattern": "coverage-*", "merge-multiple": True}


def test_the_end_to_end_parts_run_every_step_once():
    """The end-to-end check runs in parts side by side. Between them they run every step of e2e.sh, each once."""
    script = (ROOT / "samples/temporal-run-task/e2e.sh").read_text()
    steps = re.search(r'^STEPS="(.+)"$', script, re.M).group(1).split()
    assert re.findall(r"^if wanted ([\w-]+); then$", script, re.M) == steps
    parted = [step for row in _matrix("e2e.yml", "e2e-parts") for step in row["steps"].split()]
    assert sorted(parted) == sorted(steps)
    result = (WORKFLOWS / "e2e.yml").read_text().split("\n  e2e:\n", 1)[1].split("\n  # The checks a task", 1)[0]
    assert "name: zero-cost end-to-end check" in result and "needs: [scope, e2e-parts]" in result
    assert '[ "$PARTS" = success ]' in result


def test_only_the_end_to_end_server_step_runs_with_a_second_server():
    """Production has none, so every other step has to run as it does: with no key for one and no limit of its own."""
    script = (ROOT / "samples/temporal-run-task/e2e.sh").read_text()
    before, server = script.split("\nif wanted server; then\n")
    assert "export MH_SERVERS_KEY MH_MAX_SANDBOXES=" in server
    assert "MH_SERVERS_KEY" not in before and "MH_MAX_SANDBOXES" not in before
    assert server.count("\nif wanted ") == 0, "the settings last until the script ends"


def test_the_e2e_script_refuses_a_step_it_does_not_have(tmp_path):
    script = ROOT / "samples/temporal-run-task/e2e.sh"
    refused = subprocess.run(
        ["bash", str(script)], env={"PATH": "/usr/bin:/bin", "GATEWAY": "fake", "E2E_STEPS": "run no-such-step"},
        capture_output=True, text=True, check=False, cwd=tmp_path,
    )  # fmt: skip
    assert refused.returncode == 2 and "e2e.sh has no step no-such-step" in refused.stdout


def test_the_console_parts_run_every_check_the_one_job_ran():
    """The console's check runs in parts side by side, the unit tests cut in two by vitest's --shard."""
    checks = " && ".join(row["checks"] for row in _matrix("control-plane.yml", "console-parts"))
    for command in (
        "npm run typecheck",
        "npm test -- --shard=1/2",
        "npm test -- --shard=2/2",
        "npm run build",
        "npx playwright install --with-deps chromium",
        'npm run test:browser -- --grep-invert "color contrast"',
    ):
        assert command in checks, command
    result = (WORKFLOWS / "control-plane.yml").read_text().split("\n  console:\n", 1)[1]
    assert "name: console web app" in result and "needs: [scope, console-parts]" in result


def test_the_sandbox_check_runs_only_for_a_change_to_what_it_proves():
    """It took 9 to 12 minutes on every pull request. It proves the image and the sandbox can run this repo's checks,
    so only a change to those, or to what installs or runs the checks, runs it."""
    scope, _ = _checks_scripts()
    for path in (
        "images/harness-pi/Dockerfile",
        "samples/temporal-run-task/stack.sh",
        "src/meta_harness/run_service/sandbox.py",
        "src/meta_harness/run_service/egress_check.py",
        "uv.lock",
        "pyproject.toml",
        "console/package-lock.json",
        "console/vite.config.ts",
        "tests/conftest.py",
        ".github/workflows/e2e.yml",
    ):
        assert scope.touches_the_sandbox(["src/meta_harness/said.py", path]), path
        assert "sandbox runs this repo's checks" not in scope.skips(["src/meta_harness/said.py", path]), path
    assert scope.touches_the_sandbox([]), "with nothing to go on, the check runs"
    for paths in (["src/meta_harness/said.py"], ["tests/supervisor/test_rules.py", "console/src/api.ts"]):
        assert not scope.touches_the_sandbox(paths)
        assert scope.skips(paths) == ["sandbox runs this repo's checks"]
    # A scope that skips it already lists it once.
    assert scope.skips(["console/src/api.ts", "AGENTS.md"]) == list(scope.SKIPS["console"])


def test_the_vm_and_ci_keep_a_runs_sandbox_off_this_machines_own_services(monkeypatch):
    """VL-14401: a sandbox on its run's internal network could reach the gateway and the control-plane services
    at the network's gateway address. One script holds the rule; the VM's boot and CI's end-to-end check run it,
    and the egress check proves it from inside a sandbox."""
    from meta_harness.run_service.egress_check import guarded_ports

    monkeypatch.delenv("MH_GUARDED_PORTS", raising=False)
    services = [8301, 8302, 8303, 8304]
    assert guarded_ports() == [8080, *services]
    script = (ROOT / "deploy/vm/host-firewall.sh").read_text()
    assert "-i br-+" in script and "--dst-type LOCAL --limit-iface-in" in script and "-j DROP" in script
    assert "8080,8301:8304" in script and "iptables -C" in script, "the rule is added once, however often boot runs"
    boot = (ROOT / "deploy/vm/boot.sh").read_text()
    assert boot.index('"$MH/deploy/vm/host-firewall.sh"') < boot.index("systemctl enable mh-postgres"), (
        "the rule is in place before a service starts"
    )
    e2e = (ROOT / ".github/workflows/e2e.yml").read_text()
    assert e2e.index("deploy/vm/host-firewall.sh") < e2e.index("run: make e2e")
    firewall, checked = re.findall(r'MH_GUARDED_PORTS: "([^"]+)"', e2e)
    assert firewall == checked
    monkeypatch.setenv("MH_GUARDED_PORTS", checked)
    assert guarded_ports() == [8099, *services], "CI uses its fake gateway and the same service ports as the VM"
    check = (ROOT / "src/meta_harness/run_service/egress_check.py").read_text()
    assert "guarded_ports()" in check and "host-firewall.sh" in check


def test_only_the_units_that_run_containers_run_as_the_docker_user():
    """VL-14400: access to Docker is control of the VM. The services that answer requests run as mh-svc, which
    boot.sh keeps out of the docker group; Temporal, which listens on 127.0.0.1 alone, and the migration job
    stay as they were. The gateway's unit runs only the docker client, as root, and the gateway in its container
    runs as mh-svc."""
    users = {}
    for unit in sorted(UNITS.glob("*.service")):
        named = [line.split("=", 1)[1] for line in unit.read_text().splitlines() if line.startswith("User=")]
        users[unit.stem] = named[0] if named else "root"
    assert {name for name, user in users.items() if user == "mh"} == {
        "mh-worker", "mh-images", "mh-egress", "mh-temporal", "mh-migrate", "mh-sandbox-agent",
    }  # fmt: skip
    assert {name for name, user in users.items() if user == "mh-svc"} == {
        "mh-planner@", "mh-tasks@", "mh-events@", "mh-scheduler@",
    }  # fmt: skip
    assert users["mh-postgres"] == "root" and len(users) == 12
    assert users["mh-gateway@"] == "root"
    assert "--user ${GATEWAY_USER}" in (UNITS / "mh-gateway@.service").read_text()
    services = (ROOT / "deploy/vm/services.sh").read_text()
    assert '"$(id -u mh-svc)" "$(id -g mh-svc)"' in services, "the container's user is mh-svc"
    boot = (ROOT / "deploy/vm/boot.sh").read_text()
    assert "usermod -aG mh mh-svc" in boot and "usermod -aG docker mh\n" in services and "\nmh_user\n" in boot
    assert "docker mh-svc" not in boot.replace("gpasswd -d mh-svc docker", ""), "nothing adds mh-svc to docker"
    assert "grep -qx docker" in boot, "a boot stops when mh-svc is in the docker group"


def test_systemd_restarts_only_the_services_that_tell_it_their_event_loop_turns():
    """systemd would end any other unit after five minutes, however well it runs: only these five send the message
    (src/meta_harness/watchdog.py)."""
    from meta_harness import watchdog

    limits = {}
    for unit in UNITS.iterdir():
        lines = unit.read_text().splitlines()
        if named := [line for line in lines if line.startswith("WatchdogSec")]:
            limits[unit.name] = named
            assert "Restart=always" in lines, f"{unit.name} would stay stopped"
    watched = ("mh-planner@", "mh-tasks@", "mh-scheduler@", "mh-events@", "mh-worker")
    assert limits == {f"{name}.service": ["WatchdogSec=300"] for name in watched}
    assert watchdog.TELL_SECONDS == 30, "ten messages fit in the limit, so a few lost ones end nothing"


def test_nothing_starts_the_sandbox_agent_on_the_main_server():
    """A deploy copies every unit file to the main server, where the worker uses Docker itself. The agent is for a
    server that holds only task sandboxes, and that server's own boot starts it."""
    agent = "mh-sandbox-agent"
    for script in (ROOT / "deploy/vm").glob("*.sh"):
        if script.name == "boot-server.sh":
            continue
        text = script.read_text()
        assert agent not in text, f"{script.name} names the agent"
        assert not re.search(r"systemctl [^\n]*mh-[\w-]*\*", text), f"{script.name} starts units by a pattern"
    for unit in UNITS.glob("*.service"):
        if unit.stem != agent:
            assert agent not in unit.read_text(), f"{unit.name} brings the agent up with it"


def test_the_sandbox_agent_listens_on_the_servers_private_address_alone():
    unit = (UNITS / "mh-sandbox-agent.service").read_text()
    assert "sandbox-agent serve --host ${MH_SERVER_ADDRESS} --port 8306\n" in unit
    assert """ExecStartPre=/bin/sh -c 'test -n "$$MH_SERVER_ADDRESS"'\n""" in unit, "with none, it does not start"
    assert "Restart=always\n" in unit
    boot = (ROOT / "deploy/vm/boot.sh").read_text()
    assert "MH_SERVER_ADDRESS" not in boot, "the main server has none, so the agent cannot start there by hand either"


def test_the_planner_reads_an_images_programs_from_the_file_the_image_builder_writes():
    """The planner has no Docker, so mh-images writes the list after each build and both read one directory."""
    images = (UNITS / "mh-images.service").read_text()
    assert "-m meta_harness.config.programs" in images
    boot = (ROOT / "deploy/vm/boot.sh").read_text()
    assert 'echo "MH_IMAGE_PROGRAMS_DIR=$STATE/programs"' in boot and '"$STATE/programs"' in boot


def test_the_gateway_writes_its_cost_log_and_artifacts_where_its_user_may_write():
    """Both default to the gateway's checkout, which mh-svc may not write: each call's cost then failed to write.
    The paths are in the unit, since an update restarts the gateway only when its unit or its code changed."""
    unit = (UNITS / "mh-gateway@.service").read_text().splitlines()
    assert "Environment=HTTP_COST_LOG_PATH=/var/lib/meta-harness/gateway/cost-events.jsonl" in unit
    assert "Environment=HTTP_ARTIFACT_DIR=/var/lib/meta-harness/gateway/artifacts" in unit
    boot = (ROOT / "deploy/vm/boot.sh").read_text()
    made = boot.index('install -d -o mh-svc -g mh -m 750 "$STATE/gateway"')
    assert boot.index("useradd --system --create-home --shell /usr/sbin/nologin mh-svc") < made, "its owner exists"
    assert made < boot.index('log "systemd units"'), "the directory is there before the gateway restarts"


def _guard():
    spec = importlib.util.spec_from_file_location("platform_guard", ROOT / "deploy" / "platform_guard.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _change(address, actions, before=None, after=None):
    return {
        "address": address,
        "type": address.split(".")[0],
        "change": {"actions": actions, "before": before, "after": after},
    }


def test_guard_refuses_authoritative_grants_condition_edits_and_unlisted_deletes():
    guard = _guard()
    binding = _change("google_project_iam_binding.x", ["create"], None, {"role": "roles/owner"})
    assert guard.refusals({"resource_changes": [binding]})
    provider = _change(
        "google_iam_workload_identity_pool_provider.github",
        ["update"],
        {"attribute_condition": "a"},
        {"attribute_condition": "b"},
    )
    assert guard.refusals({"resource_changes": [provider]})
    assert guard.refusals({"resource_changes": [_change("google_storage_bucket.b", ["delete"], {})]})
    firewall = _change("google_compute_firewall.edge", ["delete"], {"name": "x"})
    assert guard.refusals({"resource_changes": [firewall]}) == []


def _production_needs():
    spec = importlib.util.spec_from_file_location("production_needs", ROOT / "deploy" / "production_needs.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _runs(*ended: tuple[str, str]) -> list[dict]:
    """Deploy runs, oldest first, each a commit and how its run ended."""
    return [
        {"head_sha": sha, "conclusion": how, "created_at": f"2026-12-01T10:{minute:02}:00Z"}
        for minute, (sha, how) in enumerate(ended)
    ]


def test_a_canceled_run_stops_its_jobs():
    """With always(), a job runs on after its run is canceled, and the next version's checks wait for it."""
    for name in ("control-plane.yml", "e2e.yml"):
        workflow = (ROOT / ".github" / "workflows" / name).read_text()
        kept = re.findall(r"^ +if: .*always\(\).*$", workflow, re.M)
        assert not kept, f"{name}: {kept}"
        assert "cancel-in-progress: true" in workflow


def test_only_docs_the_deployment_never_reads_count_as_documentation():
    only_docs = _production_needs().only_docs
    assert only_docs(["docs/technical-design.md", "README.md", "AGENTS.md"])
    assert not only_docs([]) and not only_docs(["", " "])
    for path in (
        "config/skills/no-ai-slop2/SKILL.md",
        "deploy/README.md",
        "console/README.md",
        "src/meta_harness/cli.py",
        ".github/workflows/deploy.yml",
    ):
        assert not only_docs(["docs/technical-design.md", path]), path


def test_nothing_deploys_when_only_documentation_changed_since_the_commit_production_runs():
    module = _production_needs()
    answer, why = module.needed(f"ok {A}", f"host/mh/edge:{A}", _runs((A, "success")), lambda _: ["docs/a.md"])
    assert not answer and A[:8] in why
    # A deploy that was canceled while it waited, or a documentation merge's own skipped one, changed nothing.
    runs = _runs((A, "success"), (B, "cancelled"), (B, "success"))
    assert not module.needed(f"ok {A}", f"host/mh/edge:{A}", runs, lambda _: ["docs/a.md"])[0]


def test_a_documentation_merge_deploys_the_code_whose_deploy_it_replaced():
    changed = lambda since: ["docs/a.md", "src/meta_harness/cli.py"] if since == A else ["docs/a.md"]  # noqa: E731
    runs = _runs((A, "success"), (B, "cancelled"))
    answer, why = _production_needs().needed(f"ok {A}", f"host/mh/edge:{A}", runs, changed)
    assert answer and "more than documentation" in why


def test_it_deploys_whenever_what_production_runs_is_in_doubt():
    module = _production_needs()
    edge, passed = f"host/mh/edge:{A}", _runs((A, "success"))

    def deploys(boot: str, image: str, runs: list[dict], paths: list[str] | None = ["docs/a.md"]) -> bool:  # noqa: B006
        return module.needed(boot, image, runs, lambda _: paths)[0]

    assert not deploys(f"ok {A}", edge, passed), "the case each of these changes"
    for boot in ("", f"failed {A} worker", "ok", "ok main", A):
        assert deploys(boot, edge, passed), f"the VM says {boot!r}"
    for image in ("", "host/mh/edge", f"host/mh/edge:{B}"):
        assert deploys(f"ok {A}", image, passed), f"the edge runs {image!r}"
    # Its deploy never passed, as when its smoke task failed, or a later one failed partway.
    assert deploys(f"ok {A}", edge, []) and deploys(f"ok {A}", edge, _runs((A, "failure")))
    for how in ("failure", "timed_out", "startup_failure"):
        assert deploys(f"ok {A}", edge, _runs((A, "success"), (B, how))), how
    assert not deploys(f"ok {A}", edge, _runs((B, "failure"), (A, "success"))), "a failure a later deploy fixed"
    assert deploys(f"ok {A}", edge, passed, None), "not an ancestor, or not in the history"


def test_a_file_moved_into_the_docs_is_a_change_to_where_it_was(tmp_path, monkeypatch):
    module = _production_needs()

    def git(*args: str) -> str:
        who = ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]
        return subprocess.run(
            ["git", *who, *args], cwd=tmp_path, check=True, capture_output=True, text=True
        ).stdout.strip()

    git("init", "-q")
    (tmp_path / "src").mkdir()
    (tmp_path / "docs").mkdir()
    (tmp_path / "src" / "notes.md").write_text("the same words\n" * 20)
    git("add", ".")
    git("commit", "-qm", "one")
    first = git("rev-parse", "HEAD")
    git("mv", "src/notes.md", "docs/notes.md")
    git("commit", "-qm", "two")
    head = git("rev-parse", "HEAD")
    monkeypatch.chdir(tmp_path)
    changed = module.changed_since(first, head)
    assert sorted(changed) == ["docs/notes.md", "src/notes.md"] and not module.only_docs(changed)
    assert module.changed_since(head, first) is None, "the commit production runs is newer than this one"
    assert module.changed_since(A, head) is None, "a commit this history does not hold"


def test_the_answer_is_to_deploy_when_it_cannot_be_worked_out():
    script = [sys.executable, str(ROOT / "deploy" / "production_needs.py"), "needed", A]
    for runs in ("not json", '{"message": "error"}', '[{"head_sha": 1}]', "[null]", ""):
        env = {**os.environ, "BOOT": f"ok {A}", "IMAGE": f"host/mh/edge:{A}", "RUNS": runs}
        said = subprocess.run(script, env=env, capture_output=True, text=True, check=True).stdout
        assert said.startswith("needed=true\nwhy="), runs


def test_a_merge_skips_its_deploy_only_on_an_explicit_answer_and_a_deploy_by_hand_never_does():
    deploy = (WORKFLOWS / "deploy.yml").read_text()
    production = deploy.split("\n  production:\n")[1].split("\n  deploy:\n")[0]
    job = deploy.split("\n  deploy:\n")[1]
    guard = "if: ${{ !cancelled() && needs.version.result == 'success' && needs.production.outputs.needed != 'false' }}"
    assert guard in job.split("\n    steps:", 1)[0]
    # Only a push whose own changes are documentation asks production. Any other has no answer, and deploys.
    assert '[ "${{ github.event_name }}" = "push" ]' in production and "docs=false" in production
    asks = production.split("- name: read where production is")[1]
    assert asks.count("if: steps.merge.outputs.docs == 'true'") == 4 == asks.count("continue-on-error: true")
    assert "--no-renames" in production and "fetch-depth: 0" in production
    # It only reads, with no one's sign-in list, and leaves nothing to write with.
    assert (
        "contents: read" in production
        and "actions: read" in production
        and "write" not in re.sub("id-token: write", "", production.split("    steps:")[0].split("permissions:")[1])
    )
    assert 'TF_VAR_operators: ""' in production and "persist-credentials: false" in production
    assert "terraform" not in production and "compute ssh" not in production
    # It reads the VM's report through the shared file, and logs in to nothing.
    assert not re.search(r"\bvm_(login|startup)\b|\bvm_ssh\b(?!\.sh)", production)
    # What it compares is what the deploy writes: the VM's report and the edge's image.
    assert "BOOT=$(vm_read)" in production and "gcloud run services describe mh-edge" in production
    assert "--query-path mh/boot" in VM_SSH.read_text()
    assert re.search(r'edge\s+= "mh-edge"', (ROOT / "deploy/terraform/release/main.tf").read_text())
    assert '/mh/edge"' in deploy and '"$settings"):${{ github.sha }}"' in deploy, "the edge image's tag is its commit"


def test_every_deploy_waits_for_mains_checks():
    """The code a documentation merge deploys included, whose own deploy it replaced: main says whether it passes."""
    deploy = (WORKFLOWS / "deploy.yml").read_text()
    step = deploy.split("- name: wait for main's checks to pass at this commit")[1].split("      - ")[0]
    assert 'run: python3 deploy/main_checks.py "$GITHUB_SHA"' in step and "if:" not in step
    assert "id: checks" in step and "checks: read" in deploy


def test_only_the_job_that_deploys_is_named_for_it():
    """A task takes the one check whose name says it deploys for the one that says its change is live."""
    from meta_harness.planner import repos

    names = re.findall(r"^    name: (.+)$", (WORKFLOWS / "deploy.yml").read_text(), re.M)
    assert "what production needs" in names
    assert repos.found_deploy_check(names) == "deploy to Google Cloud"


# A stand-in for docker that keeps the egress proxy containers and the per-run networks in a JSON file, and
# logs each run, rename, rm and network connect. A container's open connections come from its "open" field.
_DOCKER = r"""#!/usr/bin/env python3
import json, os, re, sys

path = os.path.join(os.environ["DOCKER_STATE"], "state.json")
state = json.load(open(path)) if os.path.exists(path) else {"containers": {}, "networks": [], "calls": []}
containers = state["containers"]
args = sys.argv[1:]


def flag(name):
    return [args[i + 1] for i, a in enumerate(args) if a == name]


def matches(name, c):
    for f in flag("--filter"):
        key, _, value = f.partition("=")
        if key == "name" and not re.search(value, name):
            return False
        if key == "label" and value not in c["labels"]:
            return False
    return "--all" in args or c["running"]


out, code = "", 0
if args[0] == "image":
    out = open(os.path.join(os.environ["DOCKER_STATE"], "image_id")).read()
elif args[0] == "ps":
    found = [n for n, c in containers.items() if matches(n, c)]
    out = "".join((n if "--format" in args else containers[n]["id"]) + "\n" for n in found)
elif args[0] == "inspect":
    name = args[-1]
    label = re.search(r'"(meta-harness[^"]+)"', " ".join(args))
    if name not in containers:
        code = 1
    elif "{{.State.Running}}" in args:
        out = str(containers[name]["running"]).lower() + "\n"
    else:
        out = containers[name]["labels"].get(label.group(1) if label else "", "") + "\n"
elif args[0] == "rm":
    for name in [a for a in args[1:] if not a.startswith("-")]:
        for n, c in list(containers.items()):
            if name in (n, c["id"]):
                del containers[n]
                state["calls"].append(f"rm {n}")
elif args[0] == "run":
    name = flag("--name")[0]
    labels = dict(l.partition("=")[::2] for l in flag("--label"))
    containers[name] = {"id": f"id{len(state['calls'])}", "labels": labels, "running": True, "open": 0}
    state["calls"].append(f"run {name}")
    state["publish"] = flag("--publish")
elif args[0] == "rename":
    containers[args[2]] = containers.pop(args[1])
    state["calls"].append(f"rename {args[1]} {args[2]}")
elif args[0] == "network":
    if args[1] == "ls":
        out = "".join(n + "\n" for n in state["networks"])
    elif args[1] == "connect" and args[-2] in state.get("gone", []):
        sys.stderr.write(f"Error response from daemon: network {args[-2]} not found\n")
        code = 1
    elif args[1] == "connect":
        state["calls"].append(f"connect {args[-2]} {args[-1]} as {flag('--alias')[0]}")
    elif args[1] == "inspect" and args[2] in state.get("gone", []):
        code = 1
elif args[0] in ("kill", "update"):
    state["calls"].append(f"{args[0]} {' '.join(args[1:])}")
elif args[0] == "logs":
    out = "control listener\n"
elif args[0] == "port":
    out = "127.0.0.1:49153\n"
elif args[0] == "exec":
    # The IPv4 table holds the connections, in several states; the IPv6 table holds only a listener.
    states = ["01", "08", "04"]
    count = containers[args[1]]["open"] if args[-1] == "/proc/net/tcp" else 0
    rows = "".join(f"   {i}: 0100007F:0C38 0100007F:D431 {states[i % 3]} 0\n" for i in range(count))
    rows += "   9: 00000000:1F90 00000000:0000 0A 0\n   10: 0100007F:0C38 0100007F:D432 06 0\n"
    out = "  sl  local_address rem_address   st tx_queue\n" + rows
json.dump(state, open(path, "w"))
sys.stdout.write(out)
sys.exit(code)
"""


def _stack(
    tmp_path: Path, *command: str, image_id: str = "sha256:a", allow: str = "github.com:443", publish: str = "",
    fails: bool = False,
) -> str:  # fmt: skip
    """Runs stack.sh COMMAND against the stand-in docker; returns what it logged."""
    state = tmp_path / "state"
    bindir = tmp_path / "bin"
    if not bindir.exists():
        bindir.mkdir()
        state.mkdir()
        (bindir / "docker").write_text(_DOCKER)
        (bindir / "docker").chmod(0o755)
    (state / "image_id").write_text(image_id + "\n")
    env = {
        **os.environ,
        "PATH": f"{bindir}:{os.environ['PATH']}",
        "DOCKER_STATE": str(state),
        "EGRESS_IMAGE": "mh-egress-proxy:dev",
        "EGRESS_ALLOW": allow,
        "WAIT_SECONDS": "2",
        "RETIRE_RECHECK_SECONDS": "0",
        "EGRESS_CONTROL_PUBLISH": publish,
    }
    run = subprocess.run(
        ["bash", str(ROOT / "samples" / "temporal-run-task" / "stack.sh"), *command],
        env=env,
        capture_output=True,
        text=True,
    )
    assert (run.returncode != 0) is fails, run.stdout + run.stderr
    return run.stdout


def _docker_state(tmp_path: Path) -> dict:
    return json.loads((tmp_path / "state" / "state.json").read_text())


def _set_docker_state(tmp_path: Path, change) -> None:
    state = _docker_state(tmp_path)
    change(state)
    (tmp_path / "state" / "state.json").write_text(json.dumps(state))


def test_start_egress_keeps_a_proxy_with_the_same_image_and_allowlist(tmp_path):
    _stack(tmp_path, "egress")
    _stack(tmp_path, "egress")
    assert _docker_state(tmp_path)["calls"] == [
        "run mh-egress-proxy-next",
        "rename mh-egress-proxy-next mh-egress-proxy",
    ], "nothing replaced it"


def test_the_control_listener_is_this_machines_alone_unless_the_server_gives_its_address(tmp_path):
    _stack(tmp_path, "egress")
    assert _docker_state(tmp_path)["publish"] == ["127.0.0.1::8091"], "as it has always been"
    _stack(tmp_path, "egress", image_id="sha256:b", publish="10.10.1.2:8091-8099")
    assert _docker_state(tmp_path)["publish"] == ["10.10.1.2:8091-8099:8091"], "a new proxy finds a port beside the old"


@pytest.mark.parametrize(
    "publish", ("0.0.0.0:8091-8099", ":8091", "8091", "10.10.1.2", "[::]:8091", "10.10.1.2:80 -v /:/x")
)
def test_the_control_listener_is_never_open_to_every_address(tmp_path, publish):
    said = _stack(tmp_path, "egress", publish=publish, fails=True)
    assert f"EGRESS_CONTROL_PUBLISH is {publish}. Set it to one address of this server" in said
    assert _docker_state(tmp_path)["calls"] == [], "no proxy started"


def test_a_new_proxy_starts_beside_the_old_one_and_takes_its_name_on_every_run_network(tmp_path):
    """Running sandboxes keep reaching the proxy at the name they were given, and the old proxy keeps its open
    connections, so a replacement cuts no run."""
    _stack(tmp_path, "egress", allow="github.com:443,pypi.org:443")
    _set_docker_state(tmp_path, lambda s: s.update(networks=["mh-run-a", "mh-run-b"], calls=[]))
    _stack(tmp_path, "egress")

    calls = _docker_state(tmp_path)["calls"]
    retired = next(c.split()[2] for c in calls if c.startswith("rename mh-egress-proxy "))
    assert retired.startswith("mh-egress-proxy-retired-")
    assert calls == [
        "run mh-egress-proxy-next",
        "connect mh-run-a mh-egress-proxy-next as mh-egress-proxy",
        "connect mh-run-b mh-egress-proxy-next as mh-egress-proxy",
        f"rename mh-egress-proxy {retired}",
        "rename mh-egress-proxy-next mh-egress-proxy",
        f"update --restart no {retired}",
        f"kill --signal USR1 {retired}",
        "connect mh-run-a mh-egress-proxy as mh-egress-proxy",
        "connect mh-run-b mh-egress-proxy as mh-egress-proxy",
    ], "nothing is removed: the old proxy runs on beside the new one, taking no new connection"
    _stack(tmp_path, "egress", image_id="sha256:b")
    assert (
        sum(c.startswith("rename mh-egress-proxy mh-egress-proxy-retired-") for c in _docker_state(tmp_path)["calls"])
        == 2
    )


def test_a_proxy_from_before_retires_has_its_name_taken_and_is_sent_no_signal(tmp_path):
    """The proxy running when this shipped had no alias and does not know SIGUSR1, whose default ends it."""
    _stack(tmp_path, "egress", allow="pypi.org:443")
    _set_docker_state(
        tmp_path, lambda s: s["containers"]["mh-egress-proxy"]["labels"].pop("meta-harness.egress-retire")
    )
    _stack(tmp_path, "egress")

    calls = _docker_state(tmp_path)["calls"]
    assert any(c.startswith("update --restart no mh-egress-proxy-retired-") for c in calls)
    assert not any(c.startswith("kill") for c in calls)


def test_a_run_network_gone_during_the_replacement_does_not_stop_it(tmp_path):
    """A run that ends takes its network away between the list and the connect."""
    _stack(tmp_path, "egress", allow="pypi.org:443")
    _set_docker_state(tmp_path, lambda s: s.update(networks=["mh-run-gone", "mh-run-a"], gone=["mh-run-gone"]))
    _stack(tmp_path, "egress")

    calls = _docker_state(tmp_path)["calls"]
    assert "rename mh-egress-proxy-next mh-egress-proxy" in calls
    assert "connect mh-run-a mh-egress-proxy as mh-egress-proxy" in calls


def test_a_new_proxy_a_failed_start_left_is_retired_and_not_cut(tmp_path):
    """It may already serve sandboxes on the networks it joined."""
    _stack(tmp_path, "egress", allow="pypi.org:443")
    _set_docker_state(
        tmp_path,
        lambda s: s["containers"].update(
            {
                "mh-egress-proxy-next": {
                    "id": "stale",
                    "labels": {"meta-harness.egress-retire": "usr1"},
                    "running": True,
                    "open": 1,
                }
            }
        ),
    )
    _stack(tmp_path, "egress")

    calls = _docker_state(tmp_path)["calls"]
    assert "rm mh-egress-proxy-next" not in calls
    stale = next(c.split()[2] for c in calls if c.startswith("rename mh-egress-proxy-next mh-egress-proxy-retired-"))
    assert f"kill --signal USR1 {stale}" in calls


def test_a_new_proxy_a_start_left_between_the_renames_takes_the_name(tmp_path):
    """The start failed after it renamed the old proxy away: the new one is the only one serving sandboxes."""
    _stack(tmp_path, "egress", allow="pypi.org:443")

    def left_between(s):
        s["containers"]["mh-egress-proxy-next"] = s["containers"].pop("mh-egress-proxy")

    _set_docker_state(tmp_path, left_between)
    _stack(tmp_path, "egress", allow="pypi.org:443")

    calls = _docker_state(tmp_path)["calls"]
    assert "rename mh-egress-proxy-next mh-egress-proxy" in calls
    assert not any(c.startswith("kill") for c in calls), "no signal to the one serving"
    assert "using the egress proxy already running" in _stack(tmp_path, "egress", allow="pypi.org:443")


def test_a_proxy_retired_after_the_worker_started_stays_while_that_worker_runs(tmp_path):
    """The worker reads the proxy's control address when it takes a run back: one retired after the worker
    started may still be the one it reads through."""
    _stack(tmp_path, "egress", allow="pypi.org:443")
    _stack(tmp_path, "egress")
    retired = next(n for n in _docker_state(tmp_path)["containers"] if "-retired-" in n)
    since = int(retired.split("-retired-")[1].split("-")[0])

    out = _stack(tmp_path, "egress-retire", "0", str(since))
    assert f"kept the retired egress proxy {retired}" in out
    assert retired in _docker_state(tmp_path)["containers"]

    out = _stack(tmp_path, "egress-retire", "0", str(since + 1))
    assert f"removed the retired egress proxy {retired}" in out


def test_a_stopped_retired_proxy_is_removed_at_once(tmp_path):
    """After a reboot a retired proxy stays stopped (its restart policy is off) and holds nothing."""
    _stack(tmp_path, "egress", allow="pypi.org:443")
    _stack(tmp_path, "egress")
    retired = next(n for n in _docker_state(tmp_path)["containers"] if "-retired-" in n)
    _set_docker_state(tmp_path, lambda s: s["containers"][retired].update(running=False, open=0))

    assert f"removed the retired egress proxy {retired} (open connections: stopped)" in _stack(
        tmp_path, "egress-retire"
    )


def test_a_retired_proxy_is_removed_once_its_connections_end(tmp_path):
    _stack(tmp_path, "egress", allow="pypi.org:443")
    _stack(tmp_path, "egress")
    retired = next(n for n in _docker_state(tmp_path)["containers"] if "-retired-" in n)
    _set_docker_state(tmp_path, lambda s: s["containers"][retired].update(open=2))

    assert "1 retired egress proxies still have open connections" in _stack(tmp_path, "egress-retire")
    assert retired in _docker_state(tmp_path)["containers"]

    _set_docker_state(tmp_path, lambda s: s["containers"][retired].update(open=0))
    assert f"removed the retired egress proxy {retired} (open connections: 0)" in _stack(tmp_path, "egress-retire")
    assert list(_docker_state(tmp_path)["containers"]) == ["mh-egress-proxy"]


def test_a_retired_proxy_still_busy_hours_later_is_removed_anyway(tmp_path):
    _stack(tmp_path, "egress", allow="pypi.org:443")
    _stack(tmp_path, "egress")
    retired = next(n for n in _docker_state(tmp_path)["containers"] if "-retired-" in n)
    since = int(retired.split("-retired-")[1].split("-")[0])
    old = f"mh-egress-proxy-retired-{since - 21601}-7"
    _set_docker_state(tmp_path, lambda s: s["containers"].update({old: {**s["containers"].pop(retired), "open": 3}}))

    assert f"removed the retired egress proxy {old} (open connections: 3)" in _stack(tmp_path, "egress-retire")


def test_a_stopped_egress_proxy_starts_again_by_its_restart_policy():
    stack = (ROOT / "samples" / "temporal-run-task" / "stack.sh").read_text()
    body = stack[stack.index("start_egress() {") :].split("\n}\n")[0]
    assert "--restart unless-stopped" in body


def test_stop_egress_removes_every_proxy_so_a_stopped_local_stack_stays_stopped():
    stack = (ROOT / "samples" / "temporal-run-task" / "stack.sh").read_text()
    body = stack[stack.index("stop_egress() {") :].split("\n}\n")[0]
    assert "proxies=$(egress_proxies)" in body and "docker rm --force $proxies" in body


def test_the_gateway_restart_waits_for_running_calls_and_systemd_waits_longer():
    """uvicorn waits 600 seconds for running model calls; systemd must not kill it before that."""
    unit = (UNITS / "mh-gateway@.service").read_text()
    assert "/opt/mh-gateway-serve.py 8080 600 --own 808%i\n" in unit
    assert "TimeoutStopSec=660" in unit
    graceful = int(re.search(r"gateway-serve.py 8080 (\d+)", unit).group(1))
    docker_stop = int(re.search(r"^ExecStop=/usr/bin/docker stop --time (\d+) mh-gateway-%i$", unit, re.M).group(1))
    stop = int(re.search(r"^TimeoutStopSec=(\d+)$", unit, re.M).group(1))
    assert graceful < docker_stop < stop, "docker waits longer than uvicorn does, and systemd longer than docker"


PINNED_DOCKERFILES = (
    ROOT / "deploy" / "edge.Dockerfile",
    ROOT / "images" / "harness-pi" / "Dockerfile",
    ROOT / "samples" / "temporal-run-task" / "egress-proxy" / "Dockerfile",
)
PINNED_IMAGE = re.compile(r"^[a-z0-9][a-z0-9._/:-]*:[A-Za-z0-9_][A-Za-z0-9_.-]*@sha256:[0-9a-f]{64}$")


def _outside_images(dockerfile: Path) -> list[str]:
    """Each image a FROM or COPY --from= line pulls from a registry, leaving out the file's own stage names."""
    stages: set[str] = set()
    images: list[str] = []
    for line in dockerfile.read_text().splitlines():
        words = line.split()
        if len(words) >= 2 and words[0].upper() == "FROM":
            source = next(word for word in words[1:] if not word.startswith("--"))
            if source not in stages:
                images.append(source)
            if len(words) >= 4 and words[-2].upper() == "AS":
                stages.add(words[-1])
        elif words and words[0].upper() == "COPY":
            for word in words[1:]:
                if word.startswith("--from="):
                    source = word.removeprefix("--from=")
                    if source not in stages and not source.isdigit():
                        images.append(source)
    return images


def test_every_outside_image_is_pinned_by_tag_and_digest():
    """A tag can be moved to another image; the index digest cannot, and still builds on amd64 and arm64."""
    for dockerfile in PINNED_DOCKERFILES:
        images = _outside_images(dockerfile)
        assert images, dockerfile
        for image in images:
            assert PINNED_IMAGE.match(image), f"{dockerfile.relative_to(ROOT)}: {image} needs name:tag@sha256:<64 hex>"


def test_local_stage_names_are_not_taken_for_outside_images(tmp_path):
    dockerfile = tmp_path / "Dockerfile"
    dockerfile.write_text(
        "FROM ghcr.io/astral-sh/uv:0.12.5 AS uv\nFROM uv AS again\nFROM node:22\n"
        "COPY --from=uv /uv /bin/\nCOPY --from=0 /x /y\nCOPY --from=python:3.12 /a /b\n"
    )
    images = _outside_images(dockerfile)
    assert images == ["ghcr.io/astral-sh/uv:0.12.5", "node:22", "python:3.12"]
    assert not any(PINNED_IMAGE.match(image) for image in images)


def _boot_lines() -> list[str]:
    """What a boot runs, on the main server or on one that holds only task sandboxes, and the functions both use."""
    names = ("boot.sh", "boot-server.sh", "services.sh")
    text = "\n".join((ROOT / "deploy" / "vm" / name).read_text() for name in names)
    return [line for line in text.splitlines() if not line.lstrip().startswith("#")]


def test_boot_pipes_no_download_into_a_shell():
    for line in _boot_lines():
        assert not re.search(r"\|\s*(env\s+\S+=\S+\s+)*(sudo\s+)?(ba|z)?sh\b", line), line


def test_boot_runs_no_downloaded_install_script():
    text = "\n".join(_boot_lines())
    assert "install.sh" not in text
    assert "cli.sh" not in text
    assert "add-ops-agent-repo" not in text and "add-google-cloud-ops-agent-repo" not in text
    assert not re.search(r"\b(ba)?sh\s+/tmp/", text)


def test_boot_checks_the_uv_and_temporal_archives_before_unpacking():
    text = "\n".join(_boot_lines())
    assert "sha256sum --check" in text
    for name, var in (("uv", "UV_SHA256"), ("temporal", "TEMPORAL_SHA256")):
        assert re.search(rf"^{var}=[0-9a-f]{{64}}$", text, re.M), var
        fetch = text.index(f'"${var}"')
        unpack = text.index(f'tar -xzf "$TOOLS_TMP/{name}.tar.gz"')
        assert fetch < unpack


def test_boot_installs_the_ops_agent_from_the_signed_repository():
    text = "\n".join(_boot_lines())
    assert "signed-by=" in text
    assert "google-cloud-ops-agent=2.*" in text


def test_the_edge_image_runs_as_a_non_root_user():
    lines = [ln.strip() for ln in (ROOT / "deploy" / "edge.Dockerfile").read_text().splitlines()]
    start = max(i for i, ln in enumerate(lines) if ln.startswith("FROM "))
    stage = lines[start:]
    users = [i for i, ln in enumerate(stage) if ln.startswith("USER ")]
    assert users, "the last stage sets no USER"
    user = stage[users[-1]].split()[1].split(":")[0]
    assert user not in ("root", "0")
    last_copy = max(i for i, ln in enumerate(stage) if ln.startswith("COPY "))
    cmd = next(i for i, ln in enumerate(stage) if ln.startswith("CMD "))
    assert last_copy < users[-1] < cmd


def test_the_edge_image_copies_every_fixture_the_console_imports_from_the_python_tests() -> None:
    """The console's build type-checks its tests, so a fixture they import from tests/ must be in the image:
    three new ones were left out, and the deploy of 3e452803 failed at the build (2026-12-05)."""
    import fnmatch
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    copied = re.findall(r"^COPY tests/(\S+) /tests/", (root / "deploy" / "edge.Dockerfile").read_text(), re.M)
    imported = set()
    for source in (root / "console" / "src").rglob("*.ts*"):
        imported.update(re.findall(r'from "(?:\.\./)+tests/([\w.-]+\.json)"', source.read_text()))
    assert imported, "the console imports shared fixtures"
    left_out = sorted(name for name in imported if not any(fnmatch.fnmatch(name, pattern) for pattern in copied))
    assert not left_out, f"deploy/edge.Dockerfile copies none of these into /tests: {left_out}"


def test_a_stopping_worker_lets_its_activities_finish_and_systemd_waits_longer():
    """A deploy stops the worker on every merge: its activities get time to finish before they are cut short."""
    from meta_harness.run_service import worker

    unit = (UNITS / "mh-worker.service").read_text()
    stop = int(re.search(r"^TimeoutStopSec=(\d+)$", unit, re.M).group(1))
    assert stop >= worker.GRACEFUL_STOP.total_seconds() + 20, "time after the drain to send the worker's events"


def test_rebuilding_the_images_restarts_neither_the_proxy_nor_the_worker():
    """systemd restarts a unit that Requires one being restarted: the proxy and the worker only want theirs, so a
    rebuild of the sandbox images leaves the runs' proxy and the worker running."""
    egress = (UNITS / "mh-egress.service").read_text()
    work = (UNITS / "mh-worker.service").read_text()
    requires = {line for unit in (egress, work) for line in unit.splitlines() if line.startswith("Requires=")}
    assert not any("mh-images" in line or "mh-egress" in line for line in requires)
    assert "Wants=mh-images.service" in egress and "Wants=mh-egress.service" in work


def test_the_vm_moves_to_the_commit_before_the_edge_and_the_console():
    """An edge or a console that moved first called routes the old services lacked."""
    deploy = (WORKFLOWS / "deploy.yml").read_text()
    plan = deploy.index("terraform plan -input=false -target=google_compute_instance.vm -out=vm.tfplan")
    booted = deploy.index("name: wait for the VM to boot the commit")
    edge = deploy.index("name: move the edge and the console to the commit")
    assert plan < deploy.index("terraform apply -input=false vm.tfplan") < booted < edge
    assert "terraform apply -input=false release.tfplan" in deploy[edge:]
    release = (ROOT / "deploy" / "terraform" / "release" / "main.tf").read_text()
    vm = release.split('resource "google_compute_instance" "vm"')[1].split("\nresource ")[0]
    assert "cloud_run" not in vm and "firebase" not in vm, "the VM's own apply leaves the edge and the console"


def test_a_moved_file_is_listed_under_its_old_path_too(monkeypatch):
    scope, _ = _checks_scripts()
    asked = []
    monkeypatch.setattr(scope, "git", lambda *args: asked.append(args) or "docs/a.md\n")
    assert scope.outputs("pull_request", "merge").startswith("scope=docs\n")
    assert asked == [("diff", "--name-only", "--no-renames", "HEAD^1", "HEAD")]


def test_a_file_moved_into_docs_or_the_console_still_runs_the_checks():
    module, _ = _checks_scripts()
    assert module.scope(["src/a.py", "docs/a.py"]) == "run"
    assert module.scope(["src/a.py", "console/src/a.ts"]) == "run"


def test_no_unit_puts_a_secret_on_its_command_line():
    """The journal records each process's command line and the Ops Agent sends it on, so a secret goes in a file:
    Postgres reads its password from a root-only env file the boot script writes."""
    secret = re.compile(r"\$\{?MH_[A-Z_]*(PASSWORD|KEY|TOKEN|SECRET)|(PASSWORD|_KEY|TOKEN|SECRET)=")
    for unit in UNITS.glob("*.service"):
        for line in unit.read_text().splitlines():
            if line.startswith(("ExecStart", "ExecStartPre", "ExecStop")):
                assert not secret.search(line), (unit.name, line.split("=", 1)[0])
    postgres = (UNITS / "mh-postgres.service").read_text()
    assert "--env-file /etc/meta-harness/postgres.env" in postgres
    boot = (ROOT / "deploy" / "vm" / "boot.sh").read_text()
    written = boot.index('>"$ETC/postgres.env.new"')
    last_umask = boot[:written].rsplit("umask ", 1)[1].split()[0]
    assert last_umask == "077", "written root's alone"
    assert 'mv "$ETC/postgres.env.new" "$ETC/postgres.env"' in boot


def test_the_journal_goes_to_cloud_logging_without_command_lines():
    """A journal entry's _CMDLINE is the writing process's command line, which no page reads and which once held
    the database password."""
    import yaml

    agent = yaml.safe_load((ROOT / "deploy" / "vm" / "ops-agent.yaml").read_text())["logging"]
    processors = [agent["processors"][name] for name in agent["service"]["pipelines"]["mh"]["processors"]]
    dropped = [p["fields"]["jsonPayload._CMDLINE"]["omit_if"] for p in processors if p["type"] == "modify_fields"]
    assert dropped == ['jsonPayload._CMDLINE =~ ".*"']


def _failed_deploy_script() -> str:
    """The run script of the step that opens an issue for a failed deploy, with its expressions filled in."""
    import yaml

    steps = yaml.safe_load((WORKFLOWS / "deploy.yml").read_text())["jobs"]
    step = next(
        s
        for job in steps.values()
        for s in job.get("steps", [])
        if s.get("name") == "open an issue for the failed deploy"
    )
    values = {"github.repository": "o/r", "steps.checks.outcome": "success"}
    return re.sub(r"\$\{\{\s*(.*?)\s*\}\}", lambda m: values.get(m.group(1), "x"), step["run"])


def _fail_deploy(tmp_path: Path, sha: str, search_fails: bool = False) -> list[list[str]]:
    """Run the step as a failed deploy of `sha` with a stand-in gh and gcloud; return the issues, as [title, comments...]."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    state = tmp_path / "issues.json"
    (bin_dir / "gcloud").write_text("#!/bin/sh\necho nothing\n")
    (bin_dir / "gh").write_text(
        f"""#!{sys.executable}
import json, os, sys
a, path = sys.argv[1:], {str(state)!r}
issues = json.load(open(path)) if os.path.exists(path) else []
def flag(name):
    return a[a.index(name) + 1]
if a[:2] == ["issue", "list"]:
    if {search_fails!r}:
        sys.exit(1)
    print("\\n".join(str(i + 1) for i, x in enumerate(issues) if x[0] == a[a.index("--search") + 1].split('"')[1]))
elif a[:2] == ["issue", "comment"]:
    issues[int(a[2]) - 1].append(flag("--body"))
elif a[:2] == ["issue", "create"]:
    assert flag("--label") == "meta-harness:operations"
    issues.append([flag("--title")])
json.dump(issues, open(path, "w"))
"""
    )
    (bin_dir / "gh").chmod(0o755)
    (bin_dir / "gcloud").chmod(0o755)
    # The step runs from the checkout, and reads the VM's report through the shared file.
    (tmp_path / "deploy").mkdir(exist_ok=True)
    (tmp_path / "deploy" / "vm_ssh.sh").write_text(VM_SSH.read_text())
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "GITHUB_SHA": sha, "ZONE": "z", "PROJECT": "p"}
    subprocess.run(["bash", "-e", "-c", _failed_deploy_script()], cwd=tmp_path, env=env, check=True)
    return json.loads(state.read_text())


def test_a_second_failed_deploy_of_one_commit_comments_on_its_open_issue(tmp_path: Path):
    _fail_deploy(tmp_path, "abcdef1234")
    issues = _fail_deploy(tmp_path, "abcdef1234")
    assert issues == [["Deploy of abcdef1 failed", issues[0][1]]]


def test_a_failed_deploy_of_another_commit_opens_its_own_issue(tmp_path: Path):
    _fail_deploy(tmp_path, "abcdef1234")
    issues = _fail_deploy(tmp_path, "1234567abc")
    assert [i[0] for i in issues] == ["Deploy of abcdef1 failed", "Deploy of 1234567 failed"]


def test_a_failed_search_still_opens_an_issue(tmp_path: Path):
    _fail_deploy(tmp_path, "abcdef1234")
    issues = _fail_deploy(tmp_path, "abcdef1234", search_fails=True)
    assert [i[0] for i in issues] == ["Deploy of abcdef1 failed"] * 2


def _step_run(name: str) -> str:
    """The run script of the deploy job's step NAME, each expression standing for a plain word."""
    import yaml

    jobs = yaml.safe_load((WORKFLOWS / "deploy.yml").read_text())["jobs"]
    step = next(s for job in jobs.values() for s in job.get("steps", []) if s.get("name") == name)
    return re.sub(r"\$\{\{.*?\}\}", "x", step["run"], flags=re.S)


def _run_step(
    tmp_path: Path,
    name: str,
    env: dict[str, str],
    reports: list[str],
    fails: int = 0,
    login: bool = True,
    says: str = "",
):
    """Runs the step NAME from a folder laid out as the checkout, with stand-ins on PATH: gcloud, whose reads of the
    VM's report fail the first time and then answer REPORTS in turn (the last one again and again), whose SSH login
    works when LOGIN, whose other commands over SSH print SAYS and drop the connection, and whose metadata change
    fails FAILS times; git, which fetches nothing and shows a startup script; a timeout that does not wait; and a
    clock that only sleep moves, so a deadline passes after the same reads on any machine. Returns the run and
    gcloud's calls; the step's outputs are in tmp_path/outputs."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    calls, reads, changes = tmp_path / "gcloud-calls", tmp_path / "reads", tmp_path / "changes"
    answers = "\n".join(f"    {n}) echo {report!r} ;;" for n, report in enumerate(reports, start=2))
    (bin_dir / "gcloud").write_text(
        f"""#!/bin/bash
echo "$*" >>{calls}
case "$*" in
  *get-guest-attributes*)
    n=$(($(cat {reads} 2>/dev/null || echo 0) + 1))
    echo "$n" >{reads}
    case $n in
    1) exit 1 ;;
{answers}
    *) echo {reports[-1]!r} ;;
    esac ;;
  *"compute ssh"*"--command true") [ {"true" if login else "false"} = true ] ;;
  *"compute ssh"*) printf %b {says!r}; exit 255 ;;
  *add-metadata*)
    n=$(($(cat {changes} 2>/dev/null || echo 0) + 1))
    echo "$n" >{changes}
    [ "$n" -gt {fails} ] ;;
esac
"""
    )
    (bin_dir / "git").write_text('#!/bin/bash\n[ "$1" = show ] && echo "the startup script of ${2%%:*}"\nexit 0\n')
    clock = tmp_path / "clock"
    clock.write_text("1000\n")
    (bin_dir / "sleep").write_text(f"#!/bin/sh\necho $(($(cat {clock}) + $1)) >{clock}\n")
    (bin_dir / "date").write_text(f'#!/bin/sh\n[ "$*" = +%s ] && exec cat {clock}\nexec /bin/date "$@"\n')
    (bin_dir / "timeout").write_text('#!/bin/sh\nshift\nexec "$@"\n')
    for stub in bin_dir.iterdir():
        stub.chmod(0o755)
    (tmp_path / "deploy").mkdir(exist_ok=True)
    for helper in ("vm_ssh.sh", "production_needs.py"):
        (tmp_path / "deploy" / helper).write_text((ROOT / "deploy" / helper).read_text())
    path = f"{bin_dir}:{os.environ['PATH']}"
    run_env = {
        **os.environ,
        "PATH": path,
        "ZONE": "z",
        "PROJECT": "p",
        "GITHUB_RUN_ID": "7",
        "GITHUB_SHA": B,
        "GITHUB_OUTPUT": str(tmp_path / "outputs"),
        "GITHUB_STEP_SUMMARY": str(tmp_path / "summary"),
        **env,
    }
    script = _step_run(name)
    run = subprocess.run(["bash", "-e", "-c", script], cwd=tmp_path, env=run_env, capture_output=True, text=True)
    return run, calls.read_text().splitlines() if calls.exists() else []


ROLLBACK = "put the VM back on the commit before"
METADATA = "name the commit the VM runs in its metadata"


def test_going_back_waits_through_a_failed_read_and_a_dropped_connection_for_the_vms_report(tmp_path: Path):
    """One failed read of the report made a rollback that worked look failed, and its metadata was never set."""
    back = f"failed {B}: the smoke task failed; rolled back to {A}"
    run, calls = _run_step(tmp_path, ROLLBACK, {"BACK": A, "FOR": "smoke"}, [f"ok {B}", "running", back])
    assert run.returncode == 0, run.stdout + run.stderr
    assert f"the VM runs {A[:7]} again" in run.stdout
    started = [call for call in calls if "systemd-run" in call]
    assert len(started) == 1, "started once, though its connection dropped"
    assert f"--setenv=MH_ROLLBACK_TO={A}" in started[0] and "--setenv=MH_ROLLBACK_FOR=smoke" in started[0]
    assert sum("get-guest-attributes" in call for call in calls) == 4, "a failed read, an old report, running, done"
    assert not (tmp_path / "rollback.txt").exists()


WAIT = "wait for the VM to boot the commit"


def test_a_restart_on_the_commit_the_vm_ran_waits_for_its_new_boot(tmp_path: Path):
    """The first change of machine type on production moved the VM and ended red. The report of the boot before
    read "ok" for the commit, so the wait passed at once, and the smoke task ran one second into the boot."""
    reports = [f"ok {B}", f"ok {B}", "running", "running", f"ok {B}"]
    run, calls = _run_step(tmp_path, WAIT, {"BOOTED": "true"}, reports)
    assert run.returncode == 0, run.stdout + run.stderr
    assert f"the VM runs {B}" in run.stdout
    assert (tmp_path / "outputs").read_text() == f"result=ok {B}\n"
    # A read that failed and the old report twice are no new boot. Then running, read once by each wait, and done.
    assert sum("get-guest-attributes" in call for call in calls) == 6


def test_a_restart_whose_boot_fails_is_read_from_the_new_boot(tmp_path: Path):
    run, _calls = _run_step(tmp_path, WAIT, {"BOOTED": "true"}, [f"ok {B}", "running", f"failed {B}"])
    assert run.returncode == 1
    assert f"the VM's boot failed (failed {B})" in run.stdout
    assert (tmp_path / "outputs").read_text() == f"result=failed {B}\n"


def test_a_report_that_never_changes_is_left_to_the_smoke_task(tmp_path: Path):
    """The boot ended before the first read, or never began. The report cannot tell which, so the step fails
    neither: it warns, and the smoke task runs."""
    run, _calls = _run_step(tmp_path, WAIT, {"BOOTED": "true", "VM_BOOT_BEGINS_SECONDS": "10"}, [f"ok {B}"])
    assert run.returncode == 0, run.stdout + run.stderr
    assert f"::warning::The VM's report still reads 'ok {B}' 5 minutes after the VM started again." in run.stdout
    assert (tmp_path / "outputs").read_text() == f"result=ok {B}\n"


@pytest.mark.parametrize(
    ("booted", "reports", "reads"),
    [
        # Another commit ran before, so its report is already another one.
        ("true", [f"ok {A}", "running", f"ok {B}"], 4),
        # A replaced VM has no report until its startup script writes one.
        ("true", ["running", f"ok {B}"], 3),
        # An update in place starts no boot.
        ("false", [f"ok {B}"], 2),
    ],
)
def test_a_deploy_of_another_commit_and_an_update_in_place_read_the_report_no_more_often(
    tmp_path: Path, booted: str, reports: list[str], reads: int
):
    run, calls = _run_step(tmp_path, WAIT, {"BOOTED": booted}, reports)
    assert run.returncode == 0, run.stdout + run.stderr
    assert sum("get-guest-attributes" in call for call in calls) == reads


def test_going_back_that_did_not_finish_says_the_vm_still_runs_the_commit_that_failed(tmp_path: Path):
    stuck = f"failed {B}: the smoke task failed, and going back to {A} failed, so the VM runs {B} again"
    run, _calls = _run_step(tmp_path, ROLLBACK, {"BACK": A, "FOR": "smoke"}, [stuck])
    assert run.returncode == 1
    said = (tmp_path / "rollback.txt").read_text()
    assert "did not finish" in said and f"still runs {B[:7]}, the commit that failed" in said


@pytest.mark.parametrize(("back", "why"), [("", "There is none to go back to"), (B, "There is nothing to go back to")])
def test_going_back_with_no_commit_to_go_back_to_changes_nothing_and_says_why(tmp_path: Path, back: str, why: str):
    run, calls = _run_step(tmp_path, ROLLBACK, {"BACK": back, "FOR": "smoke"}, [f"ok {B}"])
    assert run.returncode == 1 and calls == []
    said = (tmp_path / "rollback.txt").read_text()
    assert why in said and f"still runs {B[:7]}, the commit that failed" in said


@pytest.mark.parametrize(
    "report", [f"failed {B}: the smoke task failed; rolled back to {A}", f"failed {B}: rolled back to {A}", f"ok {A}"]
)
def test_a_vm_that_runs_another_commit_gets_it_and_its_startup_script_in_its_metadata(tmp_path: Path, report: str):
    """After the smoke task's rollback, the update's own, or an update that never started, a reboot must boot the
    commit the VM runs, not the one this deploy named."""
    run, calls = _run_step(tmp_path, METADATA, {}, [report], fails=1)
    assert run.returncode == 0, run.stdout + run.stderr
    changes = [call for call in calls if "add-metadata" in call]
    assert len(changes) == 2, "a change that failed is tried again"
    assert f"--metadata mh-ref={A}" in changes[-1]
    assert "--metadata-from-file startup-script=startup-runs.sh" in changes[-1]
    assert (tmp_path / "startup-runs.sh").read_text().strip() == f"the startup script of {A}"


def test_a_vm_that_runs_this_deploys_commit_or_none_for_certain_keeps_its_metadata(tmp_path: Path):
    for report in (f"ok {B}", f"failed {B}", f"failed {B}: rollback failed, a service is down", "running"):
        run, calls = _run_step(tmp_path, METADATA, {}, [report])
        assert run.returncode == 0 and not [call for call in calls if "add-metadata" in call], report
        (tmp_path / "reads").unlink()


SMOKE = "run a smoke task through the deployed system"


@pytest.mark.parametrize(
    ("says", "booted", "code", "result"),
    [
        ("[smoke] passed\n[smoke] exit 0\n", "false", 0, "passed"),
        ("[smoke] failed\n[smoke] exit 1\n", "false", 1, "failed"),
        ("[smoke] no smoke task: the kill switch is on\n[smoke] exit 10\n", "true", 0, "skipped"),
        ("[smoke] no smoke task: the scheduler is draining\n[smoke] exit 11\n", "false", 0, "skipped"),
        ("[smoke] no smoke task: the scheduler is draining\n[smoke] exit 11\n", "true", 1, "skipped"),
        ("[smoke] no smoke task: a person set the scheduler to drain\n[smoke] exit 12\n", "true", 0, "skipped"),
        ("[smoke] smoke task t-1 on m\n", "false", 1, "unknown"),
    ],
)
def test_the_smoke_step_says_whether_task_runs_were_checked(tmp_path, says, booted, code, result):
    """Only a smoke task that ran and failed puts the VM back. A skip is reported, and after a VM boot a deploy's drain
    that is still on keeps the edge and the console where they were. A person's drain is theirs to keep on."""
    run, _calls = _run_step(tmp_path, SMOKE, {"BOOTED": booted}, [f"ok {B}"], says=says)
    assert run.returncode == code, run.stdout + run.stderr
    assert f"result={result}" in (tmp_path / "outputs").read_text().splitlines()
    if result == "skipped" and code == 0:
        assert "were not checked" in (tmp_path / "summary").read_text()


def test_a_login_that_never_works_is_no_failed_smoke_task(tmp_path):
    run, calls = _run_step(tmp_path, SMOKE, {"BOOTED": "false"}, [f"ok {B}"], login=False)
    assert run.returncode == 1
    assert "result=unreachable" in (tmp_path / "outputs").read_text().splitlines()
    assert "could not log in to the VM" in (tmp_path / "smoke.txt").read_text()
    assert not [call for call in calls if "smoke.sh" in call], "nothing ran"
