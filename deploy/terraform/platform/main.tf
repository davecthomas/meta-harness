# The platform: what the meta-harness deployment stands on, and what changes rarely. CI applies it on
# every merge to main, before the release stack, which builds on its outputs. make platform applies it by
# hand, for a new project and for a change deploy/platform_guard.py refuses.
#
# Network: one VPC with two subnets, one for the VM and the edge and one for added servers, which hold only
# task sandboxes. No server has a public address; each reaches out through Cloud NAT. SSH comes only through
# Identity-Aware Proxy, and only the first subnet (the edge's Direct VPC egress) reaches the services' ports.
# Google Cloud refuses every connection in that no rule here allows. Identity: a service account each for the
# VM, the added servers, the edge, and CI's deploys. CI signs in through workload identity federation, limited
# to this repository's main branch, so GitHub holds no key. Secrets: the containers only; an operator adds the
# values (deploy/README.md), except the session key and the added servers' key, which are generated here. The
# console: the Firebase Hosting site console_site, so its address is https://<console_site>.web.app; the release
# stack points the site at the edge.
#
# Which project, region, bucket and site: deploy/environment.json, the deployment's one settings file,
# passed with -var-file; its state bucket is given to terraform init with -backend-config.

terraform {
  required_version = ">= 1.9"
  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 7.0"
    }
    google-beta = {
      source  = "hashicorp/google-beta"
      version = "~> 7.0"
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.6"
    }
  }
  # The bucket is deploy/environment.json's state_bucket, given at init: terraform init -backend-config=bucket=...
  # Terraform allows no variable here, and a bucket written in would tie every project to one state.
  backend "gcs" {
    prefix = "platform"
  }
}

provider "google" {
  project = var.project
  # API calls count against this project, not the credentials' default quota project.
  user_project_override = true
  billing_project       = var.project
  region                = var.region
}

provider "google-beta" {
  project               = var.project
  region                = var.region
  user_project_override = true
  billing_project       = var.project
}

# The settings file's project number must be this project's: CI signs in through the workload identity
# provider it names, and a number from another project would send deploys there.
data "google_project" "this" {
  lifecycle {
    postcondition {
      condition     = self.number == var.project_number
      error_message = "deploy/environment.json says project_number ${var.project_number}, but project ${var.project} is number ${self.number}. Fix the settings file."
    }
  }
}

locals {
  project_number = data.google_project.this.number
  vm_sa          = google_service_account.vm.email
  server_sa      = google_service_account.server.email
  edge_sa        = google_service_account.edge.email
  deploy_sa      = google_service_account.deploy.email
  log_bucket     = "projects/${var.project}/locations/global/buckets/_Default"
  services = [
    "compute.googleapis.com", "run.googleapis.com", "iap.googleapis.com", "secretmanager.googleapis.com",
    "artifactregistry.googleapis.com", "iam.googleapis.com", "iamcredentials.googleapis.com",
    "sts.googleapis.com", "cloudresourcemanager.googleapis.com", "logging.googleapis.com", "monitoring.googleapis.com",
    "firebase.googleapis.com", "firebasehosting.googleapis.com", "bigquery.googleapis.com",
  ]
}

resource "google_project_service" "this" {
  for_each           = toset(local.services)
  service            = each.value
  disable_on_destroy = false
}

# --- Network ---------------------------------------------------------------------------------------

resource "google_compute_network" "vpc" {
  name                    = "mh-vpc"
  auto_create_subnetworks = false
}

resource "google_compute_subnetwork" "subnet" {
  name                     = "mh-subnet"
  network                  = google_compute_network.vpc.id
  region                   = var.region
  ip_cidr_range            = var.subnet_range
  private_ip_google_access = true
}

# Added servers, which hold only task sandboxes, get a subnet of their own: mh-allow-edge lets every address of
# the one above reach the services' ports. Like the VM, they have no public address. The NAT below covers every
# subnet of the network, so they install packages and fetch the release through it, and Private Google Access
# takes their logs and metrics to Google.
resource "google_compute_subnetwork" "servers" {
  name                     = "mh-server-subnet"
  network                  = google_compute_network.vpc.id
  region                   = var.region
  ip_cidr_range            = var.server_subnet_range
  private_ip_google_access = true
}

resource "google_compute_router" "router" {
  name    = "mh-router"
  network = google_compute_network.vpc.id
  region  = var.region
}

resource "google_compute_router_nat" "nat" {
  name                               = "mh-nat"
  router                             = google_compute_router.router.name
  region                             = var.region
  nat_ip_allocate_option             = "AUTO_ONLY"
  source_subnetwork_ip_ranges_to_nat = "ALL_SUBNETWORKS_ALL_IP_RANGES"

  # The defaults (64 ports for each destination, each held 120 seconds after it closes) are too few for one VM
  # calling Jira, GitHub and the model providers: new connections to a busy address time out.
  enable_dynamic_port_allocation      = true
  enable_endpoint_independent_mapping = false
  min_ports_per_vm                    = 1024
  max_ports_per_vm                    = 16384
  tcp_time_wait_timeout_sec           = 30
}

resource "google_compute_firewall" "iap_ssh" {
  name          = "mh-allow-iap-ssh"
  network       = google_compute_network.vpc.name
  direction     = "INGRESS"
  source_ranges = ["35.235.240.0/20"]
  target_tags   = ["mh-vm", "mh-server"]
  allow {
    protocol = "tcp"
    ports    = ["22"]
  }
}

resource "google_compute_firewall" "edge" {
  name          = "mh-allow-edge"
  network       = google_compute_network.vpc.name
  direction     = "INGRESS"
  source_ranges = [var.subnet_range]
  target_tags   = ["mh-vm"]
  allow {
    protocol = "tcp"
    ports    = ["8301-8304"]
  }
}

# An added server reaches the VM on the HTTP Gateway's port alone, for its sandboxes' model calls. No rule lets it
# reach another port of the VM or another added server.
resource "google_compute_firewall" "server_to_gateway" {
  name        = "mh-allow-server-to-gateway"
  network     = google_compute_network.vpc.name
  direction   = "INGRESS"
  source_tags = ["mh-server"]
  target_tags = ["mh-vm"]
  allow {
    protocol = "tcp"
    ports    = ["8080"]
  }
}

# The VM reaches an added server on its sandbox agent's port, 8306, and on its egress proxy's control listener,
# 8091 to 8099: a range, since a replaced proxy runs beside the new one until its connections end.
resource "google_compute_firewall" "vm_to_server" {
  name        = "mh-allow-vm-to-server"
  network     = google_compute_network.vpc.name
  direction   = "INGRESS"
  source_tags = ["mh-vm"]
  target_tags = ["mh-server"]
  allow {
    protocol = "tcp"
    ports    = ["8306", "8091-8099"]
  }
}

# The VM's address, which the edge is told. It stays while the VM is replaced.
resource "google_compute_address" "vm" {
  name         = "mh-vm-ip"
  region       = var.region
  subnetwork   = google_compute_subnetwork.subnet.id
  address_type = "INTERNAL"
  address      = var.vm_ip
}

# --- The VM's state ---------------------------------------------------------------------------------

# Postgres data, Temporal's history and run workspaces. A deploy replaces the VM and its boot disk; this
# disk is attached to the new one.
resource "google_compute_disk" "data" {
  name = "mh-data"
  zone = var.zone
  type = "pd-balanced"
  size = var.data_disk_gb
  lifecycle {
    prevent_destroy = true
  }
}

# A snapshot of that disk every day, kept two weeks. The disk is the only copy of the tasks, goals, events,
# spend and workflow history, so a corrupted file system or a bad migration costs a day at most.
# deploy/README.md says how to restore from one. The snapshots outlive the disk.
resource "google_compute_resource_policy" "data_snapshots" {
  name   = "mh-data-daily"
  region = var.region
  snapshot_schedule_policy {
    schedule {
      daily_schedule {
        days_in_cycle = 1
        # UTC. Early morning in the Americas, when the fewest tasks run.
        start_time = "09:00"
      }
    }
    retention_policy {
      max_retention_days    = 14
      on_source_disk_delete = "KEEP_AUTO_SNAPSHOTS"
    }
    snapshot_properties {
      storage_locations = [var.region]
      labels            = { app = "meta-harness" }
    }
  }
}

resource "google_compute_disk_resource_policy_attachment" "data_snapshots" {
  name = google_compute_resource_policy.data_snapshots.name
  disk = google_compute_disk.data.name
  zone = var.zone
}

# --- Identity --------------------------------------------------------------------------------------

resource "google_service_account" "vm" {
  account_id   = "mh-vm-sa"
  display_name = "meta-harness mh-vm-sa"
}

# Added servers run model-written code, so their account may only write logs and metrics: it reads no secret.
resource "google_service_account" "server" {
  account_id   = "mh-server-sa"
  display_name = "meta-harness mh-server-sa"
}

resource "google_service_account" "edge" {
  account_id   = "mh-edge-sa"
  display_name = "meta-harness mh-edge-sa"
}

resource "google_service_account" "deploy" {
  account_id   = "mh-deploy-sa"
  display_name = "meta-harness deploys"
}

resource "google_project_iam_member" "vm" {
  for_each = toset(["roles/logging.logWriter", "roles/monitoring.metricWriter"])
  project  = var.project
  role     = each.value
  member   = "serviceAccount:${local.vm_sa}"
}

resource "google_project_iam_member" "server" {
  for_each = toset(["roles/logging.logWriter", "roles/monitoring.metricWriter"])
  project  = var.project
  role     = each.value
  member   = "serviceAccount:${local.server_sa}"
}

# The VM reads every secret of the deployment but the console's session key, which only the edge signs sessions
# with: code that got onto the VM could otherwise forge any console user's session (VL-14400). A secret's
# versions are named under it, so both the secret and its versions are left out.
#
# A deploy reads the VM's secrets minutes after it applies this stack, and a grant can take that long to reach
# every Google server. So a change to this grant makes the new one before it deletes the old one: every version
# of the project's policy then has a grant the VM can read its secrets by.
moved {
  from = google_project_iam_member.vm["roles/secretmanager.secretAccessor"]
  to   = google_project_iam_member.vm_secrets
}

resource "google_project_iam_member" "vm_secrets" {
  project = var.project
  role    = "roles/secretmanager.secretAccessor"
  member  = "serviceAccount:${local.vm_sa}"

  lifecycle {
    create_before_destroy = true
  }

  condition {
    title       = "all-but-the-session-key"
    description = "Every secret of the deployment except MH_SESSION_KEY, which only the edge reads"
    expression  = "!(resource.name == \"projects/${local.project_number}/secrets/MH_SESSION_KEY\" || resource.name.startsWith(\"projects/${local.project_number}/secrets/MH_SESSION_KEY/\"))"
  }
}

# Each user's own model provider keys (docs/technical-design.md, "Users"): the planner writes a user's key as a secret,
# and the HTTP Gateway reads it when a run of that user's needs it. Both run on the VM. The grant is held to
# the secrets whose names start with the gateway's prefix, so it reaches no other secret of the deployment.
resource "google_project_iam_member" "vm_user_keys" {
  project = var.project
  role    = "roles/secretmanager.admin"
  member  = "serviceAccount:${local.vm_sa}"

  condition {
    title       = "user-model-keys"
    description = "Only the secrets that hold users' model provider keys"
    expression  = "resource.name.startsWith(\"projects/${local.project_number}/secrets/aiapi-\")"
  }
}

# CI's deploys: workload identity federation from GitHub Actions, for this repository's main branch only.
resource "google_iam_workload_identity_pool" "github" {
  workload_identity_pool_id = "github"
  display_name              = "GitHub Actions"
}

resource "google_iam_workload_identity_pool_provider" "github" {
  workload_identity_pool_id          = google_iam_workload_identity_pool.github.workload_identity_pool_id
  workload_identity_pool_provider_id = "github"
  attribute_mapping = {
    "google.subject"       = "assertion.sub"
    "attribute.repository" = "assertion.repository"
    "attribute.ref"        = "assertion.ref"
  }
  attribute_condition = "assertion.repository=='${var.github_repo}' && assertion.ref=='refs/heads/main'"
  oidc {
    issuer_uri = "https://token.actions.githubusercontent.com"
  }
}

resource "google_service_account_iam_member" "deploy_from_github" {
  service_account_id = google_service_account.deploy.name
  role               = "roles/iam.workloadIdentityUser"
  member             = "principalSet://iam.googleapis.com/${google_iam_workload_identity_pool.github.name}/attribute.repository/${var.github_repo}"
}

# What a deploy may do. It applies the release stack: update or replace the VM, deploy the edge, push its
# image. The two after those let it update the running VM over IAP SSH, with sudo, through OS Login.
# It also applies this stack, so a merged change to the network, an identity, a role or a secret's
# container takes effect with no person running Terraform. That needs the roles on the second and third
# lines, and with them the deploy account can grant itself anything in the project: what stands between
# a pull request and those roles is that only main's merged commits sign in as this account, and
# deploy/platform_guard.py, which refuses a plan that destroys what the deployment cannot lose.
resource "google_project_iam_member" "deploy" {
  for_each = toset([
    "roles/compute.instanceAdmin.v1", "roles/run.admin", "roles/firebasehosting.admin",
    "roles/iap.tunnelResourceAccessor", "roles/compute.osAdminLogin",
    "roles/compute.networkAdmin", "roles/compute.securityAdmin", "roles/iam.serviceAccountAdmin",
    "roles/iam.workloadIdentityPoolAdmin", "roles/resourcemanager.projectIamAdmin", "roles/secretmanager.admin",
    "roles/artifactregistry.admin", "roles/serviceusage.serviceUsageAdmin", "roles/firebase.admin",
    # The billing_export dataset and who may read it.
    "roles/bigquery.dataOwner",
    # A later deploy sets up independent alerts when System health stops reporting.
    "roles/monitoring.alertPolicyEditor", "roles/monitoring.notificationChannelEditor",
  ])
  project = var.project
  role    = each.value
  member  = "serviceAccount:${local.deploy_sa}"
}

# Cloud Logging checks the bucket when a deploy creates a view and the view when it reads or updates one.
# The bucket grant also allows changes to its configuration. It grants no access to log entries.
# This grant must reach the deploy account before the next change creates the edge's views.
resource "google_project_iam_member" "deploy_edge_log_views" {
  project = var.project
  role    = "roles/logging.configWriter"
  member  = "serviceAccount:${local.deploy_sa}"

  condition {
    title      = "edge-log-views"
    expression = <<-EOT
      resource.name == "${local.log_bucket}" ||
      resource.name == "${local.log_bucket}/views/mh-edge-measurements" ||
      resource.name == "${local.log_bucket}/views/mh-edge-requests"
    EOT
  }
}

# A deploy makes each machine and the edge run as an account of its own, and signs in to a machine over SSH. Google
# Cloud lets it do either only when it may act as that account.
resource "google_service_account_iam_member" "deploy_acts_as" {
  for_each = {
    vm     = google_service_account.vm.name
    server = google_service_account.server.name
    edge   = google_service_account.edge.name
  }
  service_account_id = each.value
  role               = "roles/iam.serviceAccountUser"
  member             = "serviceAccount:${local.deploy_sa}"
}

resource "google_artifact_registry_repository_iam_member" "deploy_pushes" {
  location   = google_artifact_registry_repository.images.location
  repository = google_artifact_registry_repository.images.name
  role       = "roles/artifactregistry.writer"
  member     = "serviceAccount:${local.deploy_sa}"
}

# Both stacks' state, and the bucket's own grants, which this stack holds.
resource "google_storage_bucket_iam_member" "deploy_state" {
  for_each = toset(["roles/storage.objectAdmin", "roles/storage.legacyBucketReader", "roles/storage.admin"])
  bucket   = var.state_bucket
  role     = each.value
  member   = "serviceAccount:${local.deploy_sa}"
}

# --- Images and secrets ------------------------------------------------------------------------------

resource "google_artifact_registry_repository" "images" {
  repository_id = "mh"
  location      = var.region
  format        = "DOCKER"
}

# The containers. Values are added out of band: an operator runs `gcloud secrets versions add`, and the VM
# reads the latest version at boot. Terraform never sees a value.
resource "google_secret_manager_secret" "this" {
  for_each  = toset(var.secrets)
  secret_id = each.value
  replication {
    auto {}
  }
}

# TYPESAFE_API_KEY was created by hand on 2026-11-29, with its value, before this stack named it: the stack takes
# it over here rather than failing to create it. A later pull request removes this block once it has applied.
import {
  to = google_secret_manager_secret.this["TYPESAFE_API_KEY"]
  id = "projects/${var.project}/secrets/TYPESAFE_API_KEY"
}

# Where the billing account's usage cost export may write the Google Cloud bill. Turning the export on is the
# billing account's setting (Billing, Billing export), and an account sends it to one dataset only: one that
# already exports elsewhere shares a view instead (deploy/README.md, Cloud costs). With the export here, Google
# creates the table gcp_billing_export_v1_<billing account> in this dataset. The VM's cost service reads it
# (src/meta_harness/costs/cloud_source.py): it lists the dataset's tables, and it runs its queries in this
# project wherever the table or view is.
resource "google_bigquery_dataset" "billing_export" {
  dataset_id  = "billing_export"
  location    = "US"
  description = "Google Cloud billing export, read by the meta-harness cost service"
  depends_on  = [google_project_service.this]
}

resource "google_bigquery_dataset_iam_member" "vm_reads_billing" {
  dataset_id = google_bigquery_dataset.billing_export.dataset_id
  role       = "roles/bigquery.dataViewer"
  member     = "serviceAccount:${local.vm_sa}"
}

resource "google_project_iam_member" "vm_runs_queries" {
  project = var.project
  role    = "roles/bigquery.jobUser"
  member  = "serviceAccount:${local.vm_sa}"
}

# The edge reads the VM's and its own logs for the console's Logs page (GET /v1/admin/logs).
resource "google_project_iam_member" "edge_reads_logs" {
  project = var.project
  role    = "roles/logging.viewer"
  member  = "serviceAccount:${local.edge_sa}"
}

# The edge reads the service key to call the control plane, and the session key to sign sessions.
resource "google_secret_manager_secret_iam_member" "edge_service_key" {
  secret_id = google_secret_manager_secret.this["MH_SERVICE_KEY"].id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${local.edge_sa}"
}

# The key the edge signs console sessions with. Generated here, so it is in this stack's state, which
# only the state bucket's readers can read. A new key (terraform apply -replace=random_password.session_key)
# signs everyone out.
resource "random_password" "session_key" {
  length  = 48
  special = false
}

resource "google_secret_manager_secret" "session_key" {
  secret_id = "MH_SESSION_KEY"
  replication {
    auto {}
  }
}

resource "google_secret_manager_secret_version" "session_key" {
  secret      = google_secret_manager_secret.session_key.id
  secret_data = random_password.session_key.result
}

resource "google_secret_manager_secret_iam_member" "edge_session_key" {
  secret_id = google_secret_manager_secret.session_key.id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${local.edge_sa}"
}

# The key each added server's own key is made from: the VM signs in to a server's sandbox agent with the server's
# key, worked out from this one and the server's name. The VM reads it through vm_secrets, and the deploy account
# can, as it manages every secret. An added server reads no secret: it is given its own key alone, so one server's
# key opens no other server. Generated here, as the session key is.
resource "random_password" "servers_key" {
  length  = 48
  special = false
}

resource "google_secret_manager_secret" "servers_key" {
  secret_id = "MH_SERVERS_KEY"
  replication {
    auto {}
  }
}

resource "google_secret_manager_secret_version" "servers_key" {
  secret      = google_secret_manager_secret.servers_key.id
  secret_data = random_password.servers_key.result
}

# --- The console's address ---------------------------------------------------------------------------

# Firebase on the project, for Hosting only: the site's address is https://<site_id>.web.app.
resource "google_firebase_project" "this" {
  provider   = google-beta
  project    = var.project
  depends_on = [google_project_service.this]
}

resource "google_firebase_hosting_site" "console" {
  provider   = google-beta
  project    = var.project
  site_id    = var.console_site
  depends_on = [google_firebase_project.this]
}

# The console's addresses (docs/technical-design.md, Edge and sign-in): the home site, which serves the
# console beside console_site until that one redirects to it, and the sites that only redirect to it. Made
# here so their names are held; the release stack says what each serves.
resource "google_firebase_hosting_site" "home" {
  provider   = google-beta
  project    = var.project
  site_id    = var.console_home_site
  depends_on = [google_firebase_project.this]
}

# The console's next name's site, made now so the name is held.
resource "google_firebase_hosting_site" "next" {
  provider   = google-beta
  project    = var.project
  site_id    = var.console_next_site
  depends_on = [google_firebase_project.this]
}

resource "google_firebase_hosting_site" "redirect" {
  for_each   = toset(var.console_redirect_sites)
  provider   = google-beta
  project    = var.project
  site_id    = each.value
  depends_on = [google_firebase_project.this]
}
