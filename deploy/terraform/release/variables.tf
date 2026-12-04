variable "state_bucket" {
  description = "deploy/environment.json's state_bucket, where the platform stack's outputs are read."
  type        = string
}

variable "commit" {
  description = "The meta-harness commit the VM runs. A new value replaces the VM."
  type        = string
  validation {
    condition     = can(regex("^[0-9a-f]{40}$", var.commit))
    error_message = "commit is a full 40-character SHA, so the VM and the edge image are the same code."
  }
}

variable "edge_image" {
  description = "The edge image CI built from that commit, in Artifact Registry."
  type        = string
}

variable "machine_type" {
  # 48 vCPU and 192 GB: MH_MAX_SANDBOXES (14, deploy/vm/boot.sh) runs and a deploy's smoke task, each a
  # sandbox at its profile's cap of 6 GB and the run's own Postgres at 2 GB (sandbox.DATABASE_MEMORY), 120 GB
  # at most, and 16 GB for Postgres, Temporal, Redis, the HTTP Gateway, the egress proxy and the services.
  # A run's vCPU are a cap, not a reservation, and an agent spends most of a run waiting on its model, so the
  # runs share 48 vCPU and slow down, not fail, when several test at once. Raised from e2-standard-32 for the
  # task slots kept for system health (docs/specs/system-health.md, 2026-12-04). tests/test_deploy.py checks
  # this sum. A change here stops the VM, changes it and starts it again (allow_stopping_for_update), which
  # stops the runs on it: the deploy drains them first.
  type    = string
  default = "n2-standard-48"
}
