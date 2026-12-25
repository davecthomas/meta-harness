# A release: the commit the meta-harness runs. CI applies this stack after every merge to main
# (.github/workflows/deploy.yml) with the merged commit and the edge image it built from it.
#
# A deploy updates the running VM in place: the apply changes only its metadata (the commit, the startup
# script, the console's addresses), and the deploy workflow then runs the startup script on it over IAP SSH, which checks the
# commit out and restarts the services one at a time (deploy/vm/boot.sh, update mode). Running tasks
# keep going. Terraform replaces the VM only when its definition changes (machine type, boot image,
# disks); the new VM boots the commit, and the data disk, from the platform stack, carries Postgres,
# Temporal's history and run workspaces across. The edge gets a new Cloud Run revision from the image,
# which takes traffic once it is healthy.
#
# Servers that hold only task sandboxes are here too, one for each entry of the variable servers, and none by
# default. The deploy gives this stack the ones an admin asked for, else the ones there are, so a merge never adds,
# changes or removes one. They are updated in place as the VM is, after it.
#
# The console's address is Muxxy's Firebase Hosting site, https://<console_next_site>.web.app, which forwards
# every request to the edge; every earlier address sends a visitor on to it. The edge signs operators in with Google itself, so the
# service is open to the internet at the Cloud Run level, and every /v1 request needs its session.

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
  }
  # The bucket is deploy/environment.json's state_bucket, given at init (-backend-config), as for the platform.
  backend "gcs" {
    prefix = "release"
  }
}

data "terraform_remote_state" "platform" {
  backend = "gcs"
  config = {
    bucket = var.state_bucket
    prefix = "platform"
  }
}

locals {
  platform = data.terraform_remote_state.platform.outputs
  project  = local.platform.project
  region   = local.platform.region
  vm_ip    = local.platform.vm_ip
  edge     = "mh-edge"
  # The settings the edge gets only while there are added servers, so without one its revision is the same.
  added_servers = length(var.servers) == 0 ? {} : { MH_ADDED_SERVERS = join(",", sort(keys(var.servers))) }
  # Since 2026-11-24 the console's home is Muxxy's site, the platform stack's console_next_site. The sites stay
  # as the platform stack made them (a deploy never deletes one); only what each serves changed.
  home_url = "https://${local.platform.console_next_site}.web.app"
  # Every address the console is served at, its home first, for the edge and the VM's services (MH_CONSOLE_ORIGIN).
  # try(): a release applied against a platform state from before the console's new addresses.
  console_origins = join(",", try(local.platform.console_origins, [local.platform.console_origin]))
}

provider "google" {
  project = local.project
  # API calls count against this project, not the credentials' default quota project.
  user_project_override = true
  billing_project       = local.project
  region                = local.region
}

provider "google-beta" {
  project               = local.project
  region                = local.region
  user_project_override = true
  billing_project       = local.project
}

# --- The VM ----------------------------------------------------------------------------------------

resource "google_compute_instance" "vm" {
  name         = "mh-vm"
  zone         = local.platform.zone
  machine_type = var.machine_type
  tags         = ["mh-vm"]
  # A new machine type stops the VM, changes it and starts it again, which boots the commit like a new VM.
  # Without this, Terraform refuses the change on a running VM and the deploy fails.
  allow_stopping_for_update = true

  boot_disk {
    initialize_params {
      image = "debian-cloud/debian-12"
      size  = 50
      type  = "pd-balanced"
    }
  }

  attached_disk {
    source      = local.platform.data_disk
    device_name = "data"
  }

  network_interface {
    subnetwork = local.platform.subnet
    network_ip = local.vm_ip
  }

  service_account {
    email  = local.platform.vm_service_account
    scopes = ["cloud-platform"]
  }

  shielded_instance_config {
    enable_secure_boot = true
  }

  metadata = {
    mh-ref                  = var.commit
    enable-guest-attributes = "TRUE"
    # The console's addresses, as the edge has them: the services link a task's or a goal's page in what they write
    # in a tracker (src/meta_harness/console_links.py), and boot.sh writes them as MH_CONSOLE_ORIGIN.
    mh-console-origin = local.console_origins
    # The deploy workflow reaches the VM over IAP SSH as its service account, through OS Login.
    enable-oslogin = "TRUE"
    startup-script = file("${path.module}/../../vm/startup.sh")
  }
}

# --- The added servers -----------------------------------------------------------------------------

# A server that holds only task sandboxes. It keeps nothing that must outlive it: its runs' files go back to the VM
# when each run ends. So it has one disk, and the deploy that removes it deletes both.
resource "google_compute_instance" "server" {
  for_each     = var.servers
  name         = each.key
  zone         = local.platform.zone
  machine_type = each.value
  # The platform stack's firewall rules for these servers go by this tag. The deploy lists them by name.
  tags = ["mh-server"]
  # No allow_stopping_for_update: another machine type would stop the task sandboxes on it, so Terraform refuses one,
  # and a server of another type is a new server.

  boot_disk {
    initialize_params {
      image = "debian-cloud/debian-12"
      # The system, the images, and the files of the runs on it.
      size = 150
      type = "pd-balanced"
    }
  }

  network_interface {
    # No access_config: no public address. The internet is reached through the platform stack's NAT.
    subnetwork = local.platform.server_subnet
  }

  service_account {
    # It may write logs and metrics, and read nothing: a server runs model-written code.
    email  = local.platform.server_service_account
    scopes = ["cloud-platform"]
  }

  shielded_instance_config {
    enable_secure_boot = true
  }

  metadata = {
    mh-ref = var.commit
    # What startup.sh reads to run boot-server.sh in place of boot.sh.
    mh-role = "server"
    # The one key its sandbox agent takes calls with (src/meta_harness/clients.py server_key). The deploy that makes
    # the server gives it, and no later one reads it (ignore_changes below).
    mh-server-key = lookup(var.server_keys, each.key, "")
    # The VM's address inside the network: the only place its task sandboxes find the HTTP Gateway.
    mh-main-address         = local.vm_ip
    enable-guest-attributes = "TRUE"
    enable-oslogin          = "TRUE"
    startup-script          = file("${path.module}/../../vm/startup.sh")
  }

  lifecycle {
    ignore_changes = [metadata["mh-server-key"]]
  }
}

# --- The edge --------------------------------------------------------------------------------------

resource "google_cloud_run_v2_service" "edge" {
  name     = local.edge
  location = local.region
  ingress  = "INGRESS_TRAFFIC_ALL"
  # Firebase Hosting forwards requests without credentials, so neither IAP nor Cloud Run's own sign-in
  # can sit in front; the edge's Google sign-in does.
  iap_enabled         = false
  deletion_protection = false

  lifecycle {
    precondition {
      condition     = local.platform.google_client_id != ""
      error_message = "The console's Google sign-in has no OAuth client: create one in the project (deploy/README.md, Setting up a project once), put its id in deploy/environment.json as google_client_id, and apply the platform stack."
    }
  }

  template {
    service_account = local.platform.edge_service_account
    timeout         = "3600s"
    scaling {
      min_instance_count = 0
      max_instance_count = 2
    }
    vpc_access {
      egress = "PRIVATE_RANGES_ONLY"
      network_interfaces {
        # Cloud Run keeps the names, not the full paths; full paths would differ at every plan.
        network    = basename(local.platform.network)
        subnetwork = basename(local.platform.subnet)
      }
    }
    containers {
      image = var.edge_image
      # As Cloud Run stores them, so a plan shows no difference: CPU in millicores, idle between requests.
      resources {
        limits   = { memory = "1Gi", cpu = "1000m" }
        cpu_idle = true
      }
      dynamic "env" {
        for_each = merge({
          MH_PLANNER_URL      = "http://${local.vm_ip}:8303"
          MH_TASKS_URL        = "http://${local.vm_ip}:8302"
          MH_EVENTS_URL       = "http://${local.vm_ip}:8301"
          MH_SCHEDULER_URL    = "http://${local.vm_ip}:8304"
          MH_CHATROOM_URL     = "http://${local.vm_ip}:8305"
          MH_GOOGLE_CLIENT_ID = local.platform.google_client_id
          MH_CONSOLE_ORIGIN   = local.console_origins
          # The edge's own address, which the live event stream uses (Firebase Hosting ends requests at 60s).
          MH_STREAM_ORIGIN     = "https://${local.edge}-${local.platform.project_number}.${local.region}.run.app"
          MH_CONSOLE_OPERATORS = join(",", local.platform.operators)
          # try(): a release applied against a platform state from before the output reads no admins.
          MH_CONSOLE_ADMINS = join(",", try(local.platform.admins, []))
          # The only accounts that may be the sysadmin, whatever a user's role says: the deployment's admins.
          MH_SYSADMINS = join(",", try(local.platform.admins, []))
          MH_COMMIT    = var.commit
          MH_PROJECT   = local.project
          MH_REGION    = local.region
          MH_ZONE      = local.platform.zone
        }, local.added_servers)
        content {
          name  = env.key
          value = env.value
        }
      }
      dynamic "env" {
        for_each = { MH_SERVICE_KEY = "MH_SERVICE_KEY", MH_SESSION_KEY = local.platform.session_key_secret }
        content {
          name = env.key
          value_source {
            secret_key_ref {
              secret  = env.value
              version = "latest"
            }
          }
        }
      }
    }
  }
}

# Firebase Hosting calls the edge without credentials.
resource "google_cloud_run_v2_service_iam_member" "public" {
  name     = google_cloud_run_v2_service.edge.name
  location = local.region
  role     = "roles/run.invoker"
  member   = "allUsers"
}

# The console's first address sends every visitor on to its home address, path and query kept, so old links
# and bookmarks keep working (docs/technical-design.md, Edge and sign-in).
resource "google_firebase_hosting_version" "console" {
  provider = google-beta
  site_id  = local.platform.console_site
  config {
    # The bare address first: "/:path*" needs a path to capture, and answered "/" with a 404.
    redirects {
      glob        = "/"
      status_code = 301
      location    = "${local.home_url}/"
    }
    redirects {
      glob        = "/:path*"
      status_code = 301
      location    = "${local.home_url}/:path"
    }
  }
}

resource "google_firebase_hosting_release" "console" {
  provider     = google-beta
  site_id      = local.platform.console_site
  version_name = google_firebase_hosting_version.console.name
  message      = "every path to ${local.home_url}"
}

# The Octofusion address, the console's home until 2026-11-24, sends a visitor on to Muxxy's, path and
# query kept, so its links and bookmarks keep working.
resource "google_firebase_hosting_version" "home" {
  provider = google-beta
  site_id  = local.platform.console_home_site
  config {
    # The bare address first: "/:path*" needs a path to capture, and answered "/" with a 404.
    redirects {
      glob        = "/"
      status_code = 301
      location    = "${local.home_url}/"
    }
    redirects {
      glob        = "/:path*"
      status_code = 301
      location    = "${local.home_url}/:path"
    }
  }
}

resource "google_firebase_hosting_release" "home" {
  provider     = google-beta
  site_id      = local.platform.console_home_site
  version_name = google_firebase_hosting_version.home.name
  message      = "every path to ${local.home_url}"
}

# The console's home: Muxxy's address, where every path goes to the edge.
resource "google_firebase_hosting_version" "next" {
  # One, kept as a count so the deployed version keeps its address.
  count    = 1
  provider = google-beta
  site_id  = local.platform.console_next_site
  config {
    rewrites {
      glob = "**"
      run {
        service_id = google_cloud_run_v2_service.edge.name
        region     = local.region
      }
    }
  }
}

resource "google_firebase_hosting_release" "next" {
  count        = length(google_firebase_hosting_version.next)
  provider     = google-beta
  site_id      = local.platform.console_next_site
  version_name = google_firebase_hosting_version.next[0].name
  message      = "every path to the Cloud Run service ${local.edge}"
}

# The other addresses send a visitor on to the home address, path and query kept.
resource "google_firebase_hosting_version" "redirect" {
  for_each = toset(local.platform.console_redirect_sites)
  provider = google-beta
  site_id  = each.value
  config {
    # The bare address first: "/:path*" needs a path to capture, and answered "/" with a 404.
    redirects {
      glob        = "/"
      status_code = 301
      location    = "${local.home_url}/"
    }
    redirects {
      glob        = "/:path*"
      status_code = 301
      location    = "${local.home_url}/:path"
    }
  }
}

resource "google_firebase_hosting_release" "redirect" {
  for_each     = google_firebase_hosting_version.redirect
  provider     = google-beta
  site_id      = each.key
  version_name = each.value.name
  message      = "every path to ${local.home_url}"
}
