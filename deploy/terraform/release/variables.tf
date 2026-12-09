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
  # The VM's size, and the only edit a resize needs: at boot the VM works out how many runs it holds from its own
  # memory (src/meta_harness/capacity.py) and the scheduler admits no more. A run's vCPU are a cap, not a
  # reservation, and an agent spends most of a run waiting on its model, so runs share the vCPU and slow down,
  # not fail, when several test at once. Lowered from n2-standard-48 on 2026-12-08: in the week before, no run
  # went in 143 of 168 hours and the most at once was 8. A change here stops the VM, changes it and starts it
  # again (allow_stopping_for_update). The deploy first waits up to the longest profile's minutes plus ten for
  # running tasks to end, then stops the rest.
  type    = string
  default = "e2-highmem-16"
}
