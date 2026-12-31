# The deployment's settings come from deploy/environment.json, passed with -var-file: the project, its region
# and zone, the state bucket, the console's site, the OAuth client and the repo that may deploy. None of them
# has a default here, so a forgotten setting fails the plan instead of pointing at some other project.

variable "project" {
  type = string
}

variable "project_number" {
  description = "The project's number. CI's sign-in names the workload identity provider by it, so the plan checks it against the project."
  type        = string
}

variable "region" {
  type = string
}

variable "zone" {
  type = string
}

variable "subnet_range" {
  type    = string
  default = "10.10.0.0/24"
}

variable "server_subnet_range" {
  description = "The added servers' addresses. Outside subnet_range, whose every address reaches the services' ports."
  type        = string
  default     = "10.10.1.0/24"
}

variable "vm_ip" {
  description = "The VM's fixed internal address, which the edge is told."
  type        = string
  default     = "10.10.0.10"
}

variable "data_disk_gb" {
  description = "Postgres data, Temporal's history and run workspaces."
  type        = number
  default     = 100
}

variable "github_repo" {
  description = "The repository whose main branch may deploy."
  type        = string
}

variable "state_bucket" {
  description = "The bucket holding both stacks' Terraform state (make platform creates it)."
  type        = string
}

variable "operators" {
  description = "Who may open the console: the Google accounts the edge lets sign in. Kept out of the public repo: CI sets it from the MH_OPERATORS secret, and `make platform` from deploy/.env (see deploy/.env.example)."
  type        = list(string)
  sensitive   = true
}

variable "admins" {
  description = "Operators who may administer Muxxy and receive System health alerts. Keep their addresses out of public plans."
  type        = list(string)
  sensitive   = true
  nullable    = false

  validation {
    condition = length(var.admins) > 0 && alltrue([
      for address in var.admins :
      can(regex("^[^@,\\s]+@[^@,\\s]+\\.[^@,\\s]+$", address)) && contains(var.operators, address)
    ])
    error_message = "Set MH_ADMINS to a nonempty list of sysadmin email addresses from MH_OPERATORS. Cloud Monitoring needs someone to notify."
  }
}

variable "secrets" {
  description = "The Secret Manager secrets the VM and the edge read. Values are added out of band."
  type        = list(string)
  default = [
    "MH_POSTGRES_PASSWORD", "MH_SERVICE_KEY", "MH_GATEWAY_API_KEY",
    "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GOOGLE_GEMINI_API_KEY",
    "MH_REPOS_CONFIG", "MH_GITHUB_APPS", "MH_GITHUB_APP_KEY_davecthomas",
    # The Jira account the Jira tracker signs in as: its email, and an API token of that account. Optional: a
    # deployment with no value in them has no Jira sign-in, and the console says so.
    "MH_JIRA_EMAIL", "MH_JIRA_TOKEN",
    # An operator's own GitHub connection (docs/technical-design.md, "Picking repos"): the OAuth app operators sign in to
    # GitHub through, as its client id and secret, and the key their stored tokens are encrypted with. Optional:
    # a deployment with no value in them has no such connection, the console says so, and goals use the GitHub
    # App as before. All three or none.
    "MH_GITHUB_OAUTH_CLIENT_ID", "MH_GITHUB_OAUTH_CLIENT_SECRET", "MH_GITHUB_TOKEN_KEY",
    # TypeSafe's key, for Jev, the router's second classifier when OpenAI's cannot answer
    # (docs/technical-design.md). A deployment key: the classifier routes every user's tasks.
    "TYPESAFE_API_KEY",
    # Where the cost service reads the Google Cloud bill, when it is not this project's billing_export dataset:
    # a dataset, table or view, such as one a billing team shares (deploy/README.md, Cloud costs). Optional.
    "MH_BILLING_EXPORT_TABLE",
  ]
}

variable "console_site" {
  description = "The Firebase Hosting site, and so the console's address: https://<console_site>.web.app. Unique across Firebase."
  type        = string
}

variable "console_home_site" {
  description = "The Firebase Hosting site of the console's earlier address, https://<console_home_site>.web.app (docs/technical-design.md, Edge and sign-in): its home until 2026-11-24, and since then a redirect to Muxxy's. Unique across Firebase: the plan fails, naming it, when it is taken."
  type        = string
  default     = "octofusion-ai"
  validation {
    condition     = can(regex("^[a-z0-9][a-z0-9-]{3,28}[a-z0-9]$", var.console_home_site))
    error_message = "console_home_site must be 5 to 30 lowercase letters, digits and hyphens, starting and ending with a letter or digit: a Firebase Hosting site name."
  }
}

variable "console_next_site" {
  description = "The Firebase Hosting site of the console's name, Muxxy: the console's home since 2026-11-24, https://<console_next_site>.web.app. Every other console site sends a visitor on to it. Unique across Firebase: the plan fails, naming it, when it is taken."
  type        = string
  default     = "muxxy"
  validation {
    condition     = can(regex("^[a-z0-9][a-z0-9-]{3,28}[a-z0-9]$", var.console_next_site))
    error_message = "console_next_site must be 5 to 30 lowercase letters, digits and hyphens, starting and ending with a letter or digit: a Firebase Hosting site name."
  }
}

variable "console_redirect_sites" {
  description = "Firebase Hosting sites that only send a visitor on to the console's home address, path kept."
  type        = list(string)
  default     = ["octofusion"]
  validation {
    condition     = alltrue([for s in var.console_redirect_sites : can(regex("^[a-z0-9][a-z0-9-]{3,28}[a-z0-9]$", s))])
    error_message = "each of console_redirect_sites must be 5 to 30 lowercase letters, digits and hyphens: a Firebase Hosting site name."
  }
}

variable "google_client_id" {
  description = "The OAuth client the console's Google sign-in uses (a client id is public). Made by hand in the project (deploy/README.md); empty until then, and the release stack refuses to deploy without it."
  type        = string
}
