# One rented RunPod pod with a graphics card that trains.
#
#   export RUNPOD_API_KEY=...            (RunPod console > Settings > API Keys)
#   terraform init
#   terraform apply -var image=docker.io/YOU/hero-train:v1
#   terraform apply -var image=... -var running=false     stop it, keep its storage
#   terraform destroy -var image=...                      remove everything, including the run on the pod
#
# This makes the pod and its storage and nothing else. The image is built and
# pushed separately (docker buildx bake train --push; see docker-bake.hcl), and
# it must be public: RunPod pulls it without a login. Docker Hub makes a pushed
# image public by default; on ghcr.io a new package starts private and has to
# be switched to public once, in the package's settings on GitHub.
#
# Which run the pod plays, with what settings and code, is not decided here
# either. `script`, `settings` and `run_name` are only what a new pod does
# until it is told otherwise through the bucket, by
# src/scripts/training/control.py. What happens inside the pod is in
# src/scripts/training/entrypoint.py.

terraform {
  required_version = ">= 1.6"
  required_providers {
    runpod = {
      source  = "runpod/runpod"
      version = "~> 2.0"
    }
  }
}

provider "runpod" {} # reads RUNPOD_API_KEY

locals {
  on_network_volume = var.data_center != ""

  env = merge(
    {
      SCRIPT         = var.script
      SETTINGS       = var.settings
      RUN_FOLDER     = "/workspace/runs/${var.run_name}"
      STOP_WHEN_DONE = tostring(var.stop_when_done)
    },
    # Left out, RunPod sets PUBLIC_KEY itself, to every SSH key in the account's settings.
    var.ssh_public_key == "" ? {} : {
      PUBLIC_KEY = trimspace(file(pathexpand(var.ssh_public_key)))
    },
    var.sync_bucket == "" ? {} : {
      SYNC_BUCKET           = var.sync_bucket
      SYNC_ENDPOINT         = var.sync_endpoint
      AWS_ACCESS_KEY_ID     = var.sync_access_key
      AWS_SECRET_ACCESS_KEY = var.sync_secret_key
    },
    var.content_bucket == "" ? {} : {
      CONTENT_BUCKET = var.content_bucket
    },
  )
}

# -------------------------------------------------------- where the run is kept

resource "runpod_network_volume" "runs" {
  count       = local.on_network_volume ? 1 : 0
  name        = "hero-shooter-runs"
  size        = var.volume_gb
  data_center = var.data_center
}

# -------------------------------------------------------------------- the pod

resource "runpod_pod" "trainer" {
  name  = "hero-shooter-trainer"
  image = var.image

  gpu_type_id            = var.gpu_type
  gpu_count              = var.gpu_count
  cloud                  = var.cloud
  min_vcpu_count_per_gpu = var.min_vcpus
  data_center_ids        = local.on_network_volume ? [var.data_center] : null

  disk = var.disk_gb

  network_volumes   = local.on_network_volume ? [{ path = "/workspace", volume_id = runpod_network_volume.runs[0].id }] : null
  persistent_volume = local.on_network_volume ? null : { path = "/workspace", size = var.volume_gb }

  # SSH, to watch the run and copy it off. Needs an SSH key on your RunPod account.
  start_ssh = true
  ports     = ["22/tcp"]

  env           = local.env
  desired_state = var.running ? "RUNNING" : "EXITED"
}