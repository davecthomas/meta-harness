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
  # The first VM's size. Each deploy passes the size to use: the one an admin asked for on the Scale and cost
  # page (src/meta_harness/costs/restart.py) or gave Run workflow, else the one the VM runs, so a merge never
  # changes it. At boot the VM works out how many runs it holds from its own memory
  # (src/meta_harness/capacity.py) and the scheduler admits no more. A run's vCPU are a cap, and an agent spends
  # most of a run waiting on its model, so runs share the vCPU and slow down when several test at once. A new
  # size stops the VM, changes it and starts it again (allow_stopping_for_update). The deploy first waits up to
  # the longest profile's minutes plus ten for running tasks to end, then stops the rest.
  type    = string
  default = "e2-highmem-16"
}
