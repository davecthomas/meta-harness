# Deploying the meta-harness

Every merge to main deploys itself: `.github/workflows/deploy.yml` waits for
main's checks, applies the platform Terraform stack when it changed, builds
the edge image, and applies the release Terraform stack. A merge deploys
nothing when only `docs/`, `README.md` and `AGENTS.md` changed since the
commit production runs (`deploy/production_needs.py`). When that is in doubt,
it deploys. To deploy anyway, as after changing a GitHub secret, use Run
workflow or `make deploy`.

Two stacks, both under `deploy/terraform`, with state in the settings file's
`state_bucket`:

| Stack | Holds | Applied by |
|---|---|---|
| `platform` | network, its two subnets (the VM's and the added servers'), NAT, firewall, the VM's address and data disk, service accounts and their roles, the GitHub sign-in, the secrets' containers and the two generated keys (the console's session key and the added servers' key), Artifact Registry, the Firebase Hosting site | CI on every merge, when its plan shows a change and `deploy/platform_guard.py` allows it; by hand, `make platform`, for a new project or a plan the guard refuses |
| `release` | the VM at a commit, the servers that hold only task sandboxes, the edge on Cloud Run from that commit's image, and the Hosting site's rewrite to it | CI on every merge; by hand, `make deploy` |

A deploy updates the running VM in place. It replaces the VM only when the
stack's definition of it changed: the boot disk is then new, and the data disk
(`mh-data`: Postgres, Temporal's history, run workspaces) moves to the new VM.
`make deploy-status` shows the commit the VM last booted and the console's URL.

## The settings file

`deploy/environment.json` is the deployment's one settings file: `project`,
`project_number`, `region`, `zone`, `state_bucket`, `console_site` (the
deployment's first Firebase Hosting site, which now redirects to the console's
home address, `https://<console_next_site>.web.app`, a platform variable),
`google_client_id` and `github_repo`. Both stacks, the deploy workflow, the
Makefile and `deploy/shutdown.sh` read it, and nothing else names a project:
`tests/test_deploy.py` fails when one does. Moving the deployment to another
project is a change to this file, then "Setting up a project once" below.

The repo is public, so the file is not in it: git ignores
`deploy/environment.json`, and `deploy/environment.example.json` shows its
shape. Each machine that deploys keeps its own copy. CI reads it from the
repo secret `MH_ENVIRONMENT` (`gh secret set MH_ENVIRONMENT <
deploy/environment.json`; set it again after changing the file), and masks
the project, its number, the bucket, the site and the client id in the
public Actions logs. The make targets that act on the deployment stop, saying
how to make the file, when it is missing. The
state bucket and the Hosting site are unique across Google Cloud, so a new
project needs new ones.

The platform stack takes the file with `-var-file`, and none of those
variables has a default. Both stacks take the state bucket at `terraform init
-backend-config=bucket=...`, and the plan fails when `project_number` is not
the project's.

## Setting up a project once

1. `deploy/environment.json` names the project. `make platform`, signed in
   to gcloud as a project owner, creates the state bucket when missing, then
   applies the platform stack and asks before it changes anything.
2. Secret values, which Terraform never sees:
   `gcloud secrets versions add <NAME> --data-file=- --project <project>`
   for each secret in `platform/variables.tf`. `MH_REPOS_CONFIG` is the repo
   registry JSON; `MH_GITHUB_APPS` is `owner=app_id` pairs, and each owner's
   private key is `MH_GITHUB_APP_KEY_<owner>`.
3. The console's Google sign-in, once, in the Google Cloud console (Google
   Auth Platform): its branding, its audience (Internal, in an organization,
   lets the organization's accounts sign in; External needs each operator as
   a test user while the app is in testing), and a web client whose
   authorized JavaScript origins are `https://<console_site>.web.app` and
   `https://<console_home_site>.web.app` and `https://<console_next_site>.web.app` (the console's addresses,
   `platform/variables.tf`). Its id
   goes in `deploy/environment.json` as `google_client_id`; the release stack
   refuses to deploy while that is empty.
4. Set `MH_OPERATORS` to the console's Google accounts as a JSON list.
   Set `MH_ADMINS` to the accounts from that list who administer Muxxy and
   receive System health alerts. Both repo secrets need at least one address.
   Use the same lists in `deploy/.env` (below).
5. Quota for the VM's machine type (`release/variables.tf`) in the region.
6. Merge to main, or `make deploy`.

## Reading the VM

The VM has no public address. `gcloud compute ssh mh-vm --zone <zone>
--project <project> --tunnel-through-iap` reaches it; the boot log is
`/var/log/mh-boot.log`. An added server is reached the same way, by its name.

## System health alerts

Before merging the platform change, confirm that `MH_ADMINS` names the
sysadmins who should get email. An empty list stops the plan. Cloud
Monitoring sends directly to those addresses, even when Muxxy is down.
Changing the list also changes who can administer Muxxy.

The platform grants the VM read access to two views of the global `_Default`
bucket. Both cover every revision of `mh-edge` in the deployment's region.
`mh-edge-measurements` shows only stdout entries with the `mh_measurement=edge_request`
label. `mh-edge-requests` shows Cloud Run's request logs. Those can include
private URLs. Keep raw entries out of reports and tickets.

Every two minutes the planner sends a signed probe to `/health`. The edge
uses its existing Logs Viewer role to check the `_Default` sink. It returns
only whether the sink keeps both feeds. A missing check, sampling or an
exclusion breaks coverage. The VM needs no project-wide access to logs
or sink settings.

Each minute the planner writes `custom.googleapis.com/muxxy/health` with
its VM account. The `indicator` label names `pass_age_seconds`,
`reader_age_seconds` or `delivery_ok`. A negative age means unknown.
`delivery_ok` is 1 while the planner hears the event service, which sends a
line every 5 seconds. It is 0 once the planner has heard nothing for 30
seconds. The planner writes all three without the event service. Monitoring
sees no individual problems or trial decisions.

`pass_age_seconds` is 0 while the health pass has nothing to do. It counts up
while a turn does not end, and from the last good turn once two in a row fail.

Monitoring watches for missing reports after the first pass sample. If
the planner never reports, the watch starts six to seven hours after the
first platform plan. This gives the first release time to deploy.
Later releases do not reset that deadline.

### Test delivery before switching System health

Use an isolated deployment with the same platform stack and explicit test
sysadmins. Get approval for the interruptions. Leave production running.

1. Check that all three indicators arrive each minute. Check that the first
   startup produces no incident. Confirm the intended recipients in
   Monitoring without copying addresses into the test record.
2. Hold the health pass for two minutes while the reporter runs. Check the
   stalled pass email. Release the pass and confirm recovery.
3. Stop event delivery while the planner runs. Check that `delivery_ok`
   drops to zero and the sysadmins receive the event delivery email.
4. Keep the event service down and stop the planner. After five minutes
   without reports, check for a separate email from Cloud Monitoring.
   Allow time for evaluation and email delivery.
5. Restore both services. Confirm the reports resume, `delivery_ok` returns
   to 1 and the incidents close. Record the times and incident IDs. Block the
   switch if any check fails or a recipient misses an alert.

## Servers that hold only task sandboxes

`mh-vm` is the main server. It runs every service, the database and some task
sandboxes. A deployment can have more servers, `mh-server-1`, `mh-server-2` and
so on, which hold only task sandboxes. With none, a deploy does what it did
before there were any.

- **Added and removed:** only when an admin asks. The ask names every added
  server there should be, with its machine type (`ask_servers` in
  `src/meta_harness/costs/restart.py`). The next deploy makes the ones that are
  missing and removes the ones the ask leaves out. A server that is leaving
  gets no new task sandboxes, and a deploy removes it only once it holds none.
  A deploy with no ask keeps the servers Google Cloud lists, each at its
  machine type. If Google Cloud does not list them in three tries, the deploy
  stops before it changes anything.
- **First boot:** a new server boots by itself (`deploy/vm/startup.sh`, then
  `deploy/vm/boot-server.sh`). It builds the images, starts its egress proxy,
  checks its network limits and then starts the agent that starts its task
  sandboxes. It has no data disk, no database and no provider key. Its one
  secret is the key the main server calls that agent with. The main server
  works the key out from `MH_SERVERS_KEY`, and the deploy that makes the server
  puts it in the server's metadata. No log or plan shows it. The deploy waits up
  to 30 minutes for the boot, once the edge and the console have moved.
- **Updated:** after the main server, in every deploy, all at once. Task
  sandboxes keep running through an update.
- **A failed update:** the server goes back to the commit it ran. It gets no new
  task sandboxes until a deploy brings it to the main server's commit. The rest
  of the deploy goes on, then fails at its end, and its issue names the server.
- **Left as it was:** a deploy does not touch a server it could update only by
  making it again. The issue names it. Press Remove beside it on the console's
  Scale and cost page, and it goes once its tasks finish. Nor does a deploy touch
  one that Google Cloud has and Terraform's state does not. Delete that one in
  Google Cloud, then run the deploy again. A task on it starts again on another
  server.
- **A failed smoke task:** each added server goes back with the main server.
- **Paused:** `make gcp-pause` stops the added servers after the main one, and
  `make gcp-resume` starts them again.

The `machine_type` of a deploy run by hand is the main server's. Another one than
it runs lets the running tasks finish, then stops Muxxy while the server changes
size.

## The Jira sign-in

The Jira tracker signs in as one Jira account, from two secrets the platform
stack creates empty: `MH_JIRA_EMAIL`, the account's email, and
`MH_JIRA_TOKEN`, an API token of that account (made at
id.atlassian.com, Security, API tokens). Give each a value, then deploy, and
the VM's next boot or update puts them in the planner's environment:

    printf '%s' 'bot@example.com' | gcloud secrets versions add MH_JIRA_EMAIL --data-file=- --project <project>
    pbpaste | tr -d '\n' | gcloud secrets versions add MH_JIRA_TOKEN --data-file=- --project <project>

The second reads the token from the clipboard, so it is never typed or
shown. With no value in either, the deployment has no Jira sign-in, and
Configuration, Issue trackers says which is missing.

## Cloud costs

The Costs page's Google Cloud costs come from the billing account's
usage cost export in BigQuery (`src/meta_harness/costs/cloud_source.py`).
The export holds every project on the billing account; the cost service keeps
the rows of the deployment's own project and runs its queries in that
project. The VM's service account (`mh-vm-sa@<project>.iam.gserviceaccount.com`)
may run queries there and read the project's `billing_export` dataset; the
platform stack grants both. The export needs the BigQuery API, which the
stack turns on, and no other.

A billing account sends each type of export to one dataset only, so what the
billing team does depends on where the account's usage cost export goes now:

| Where the export goes | What the billing team does | What the deployment sets |
|---|---|---|
| Nowhere yet | In Billing, Billing export, turns on Standard usage cost (or Detailed usage cost) to the dataset `billing_export` in the deployment's project. Google creates the table within a day. The dataset then holds every project's costs on the account. | Nothing: this is the default. |
| Another dataset (the company's own export) | Leaves the export where it is. Creates a view in its own project that keeps the deployment's rows, `SELECT * FROM <export table> WHERE project.id = '<project>'`, authorizes the view on the export's dataset (Sharing, Authorize views), and grants the VM's service account BigQuery Data Viewer on the view. | The secret `MH_BILLING_EXPORT_TABLE`, as `<their project>.<dataset>.<view>`. |
| Another dataset, readable as it is | Grants the VM's service account BigQuery Data Viewer on the export's dataset. The VM can then read every project's costs on the account; the page still shows only the deployment's. | The secret `MH_BILLING_EXPORT_TABLE`, as `<their project>.<dataset>`, or the export's table in it. |

A view keeps the export's columns the query reads: `usage_start_time`,
`service.description`, `cost`, `credits` and `project.id`. Give the secret its
value, then deploy:

    printf '%s' 'billing-project.shared_costs.muxxy_costs' | gcloud secrets versions add MH_BILLING_EXPORT_TABLE --data-file=- --project <project>

With no value in it, the VM reads `<project>.billing_export`. A value that is
not `<project>.<dataset>` or `<project>.<dataset>.<table or view>` stops the
planner at startup, naming the setting, as does a deployment that names an
export but not its own project (`MH_PROJECT`, which the VM sets).

## What stays out of the repo

The repo is public, so nothing that identifies a person or an account is in
it. Who may sign in to the console (`operators` in the platform stack) has no
default: CI reads it from the repo secret `MH_OPERATORS`, a JSON list
(`gh secret set MH_OPERATORS --body '["you@example.com"]'`), and who of
them is an admin (`admins`) from `MH_ADMINS` the same way; `make
platform` and `deploy/shutdown.sh` read `deploy/.env`, which git ignores
(copy `deploy/.env.example`). Terraform marks the list sensitive, so plans and
logs show `(sensitive value)`. The billing account is read from Google Cloud
when a command needs it, never written down. Database backups (`*.sql.gz`)
are ignored by git too.

## Pausing or leaving the project

One command each, from the repo root on a machine signed in to gcloud (a
project owner) and gh (a repo admin):

| Command | Does | Undo |
|---|---|---|
| `make gcp-teardown` | backs up the database, stops the meta-harness, deletes the project | `gcloud projects undelete <project>` within 30 days |
| `make gcp-disable` | backs up the database, stops the meta-harness once the sandboxes alive finish, turns billing off | relink billing (it prints how), then `make gcp-resume` |
| `make gcp-pause` | turns the deploy workflow off, drains, waits up to an hour for the sandboxes alive, stops every server | `make gcp-resume` |
| `make gcp-resume` | starts every server, ends the drain, turns the deploy workflow on | |
| `make gcp-backup` | dumps the database to `~/meta-harness-backups` | |
| `make gcp-status` | every server, the deploy workflow, billing, the sandboxes alive | |

`gcp-teardown` and `gcp-disable` ask once, before changing anything, for the
project id typed out. Every step is safe to run again.
`deploy/shutdown.sh` holds them.

## The egress proxy

A deploy replaces the egress proxy when its code (`samples/temporal-run-task/egress-proxy`), its unit or
`samples/temporal-run-task/Makefile` changed, so a changed `EGRESS_ALLOW` or image applies at once. A deploy that
changes none of them leaves it running. `start_egress` keeps a proxy whose image ID, `EGRESS_ALLOW` and
`CONTROL_ALLOW` match and replaces one that differs. After the update, the deploy compares the running proxy with
the expected settings. A difference fails the deploy, names the setting and rolls back. The proxy is replaced
after the worker restarts. The new proxy starts beside the old one and takes its name on every run's network, so
no run waits or loses a connection. The old one takes no new connection and keeps its open ones until they end.
The next deploy's `stack.sh egress-retire` removes it, once it has none or six hours have passed: the worker
this deploy restarted may still read through it. A rollback leaves a running proxy as the update left it.

## The HTTP Gateway's image

The VM runs the HTTP Gateway's image that `deploy/vm/gateway.ref` names, by
version and digest, such as
`ghcr.io/davecthomas/ai-api-unified-http:2.3.0@sha256:<digest>`. The gateway's
CI builds and publishes one image for each release, and never replaces it. The
gateway starts with the provider keys, and none of this repo's checks covers
its code, so the VM never runs a newer image on its own. The boot script stops,
and an update rolls back, when the file does not name an image that way.

The image runs in a container on the VM's network, as `mh-svc`, with no
capabilities (`deploy/vm/units/mh-gateway@.service`). Muxxy's launcher,
`deploy/vm/gateway_serve.py`, starts it, so two slots can share port 8080
during an update, as before.

To take a newer gateway:

1. Each day, the `gateway image` workflow looks for a newer release. When it
   finds one, it starts it as the VM would and checks that it serves every
   gateway route Muxxy calls (`deploy/gateway_image.sh smoke`). It then pushes
   a branch that names the image and opens an issue.
2. Read what changed, from the link in the issue. A new major version may
   change a route Muxxy calls.
3. Open the pull request from the issue's link. Its checks run the same smoke
   check. The file is under `deploy/`, so an operator merges it, and the merge
   deploys the new gateway.

To take a release by hand, run the workflow from the Actions tab, or put the
line the gateway's publish run prints in `deploy/vm/gateway.ref` in a pull
request.

## Backups of the data disk

The `mh-data` disk holds Postgres, Temporal's history and the run workspaces.
The platform stack snapshots it every day at 09:00 UTC and keeps each snapshot
14 days (`mh-data-daily`). The snapshots outlive the disk. A deploy never
deletes or replaces the schedule or its attachment (`deploy/platform_guard.py`),
so a change to the schedule itself, which Google Cloud makes by replacing it,
is applied by hand with `make platform`.

To restore, with `PROJECT` and `ZONE` from `deploy/environment.json`:

1. List the snapshots and pick one:
   `gcloud compute snapshots list --project "$PROJECT" --filter "sourceDisk~mh-data" --sort-by ~creationTimestamp`
2. Stop the VM, so nothing writes to the disk:
   `gcloud compute instances stop mh-vm --zone "$ZONE" --project "$PROJECT"`
3. Make a disk from the snapshot under a new name, and look at it before
   anything is replaced:
   `gcloud compute disks create mh-data-restored --source-snapshot <snapshot> --type pd-balanced --zone "$ZONE" --project "$PROJECT"`
4. Swap the disks on the VM: detach `mh-data`, attach `mh-data-restored` under
   the device name `data`, and start the VM. Keep the old disk until the
   restored one has run a task end to end.
5. Terraform still names the disk `mh-data`. Once the old disk is no longer
   needed, rename by hand (delete the old disk, create `mh-data` from the same
   snapshot, attach it), so the platform stack's state matches again.

`make gcp-backup` still dumps the database to a laptop, for a copy outside the
project.
