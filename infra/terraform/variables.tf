variable "image" {
  description = "The container image the pod runs, with a tag, e.g. docker.io/yourname/hero-train:v1. Build and push it first with `docker buildx bake train --push` (docker-bake.hcl). It must be public: RunPod pulls it without a login. Use a new tag when the image changes, or the pod keeps the one it already has."
  type        = string
}

variable "running" {
  description = "true: the pod is on (and billed). false: it is stopped; its storage is kept (and billed at a few cents a day)."
  type        = bool
  default     = true
}

variable "gpu_type" {
  description = "The graphics card, as RunPod names it: \"NVIDIA L40S\", \"NVIDIA A40\", \"NVIDIA RTX A6000\", \"NVIDIA GeForce RTX 4090\" and so on."
  type        = string
  default     = "NVIDIA L40S"
}

variable "gpu_count" {
  description = "The number of GPUs."
  type        = number
  default     = 4
}

variable "cloud" {
  description = "SECURE (RunPod's data centers) or COMMUNITY (other people's machines: cheaper, less dependable)."
  type        = string
  default     = "SECURE"
}

variable "min_vcpus" {
  description = "Only use a machine with at least this many processor threads for the card. Matches are played on the processor, so more is faster. If nothing is available, lower it."
  type        = number
  default     = 16
}

variable "data_center" {
  description = "Empty: let RunPod place the pod anywhere and keep the run on that machine's own disk (lost if the pod is removed or the machine fails). A data center id such as US-KS-2: keep the run on a network volume there, which outlives the pod."
  type        = string
  default     = ""
}

variable "volume_gb" {
  description = "Size of the storage the run is kept on."
  type        = number
  default     = 60
}

variable "disk_gb" {
  description = "Size of the pod's own disk, which holds the image."
  type        = number
  default     = 30
}

variable "script" {
  description = "The training script a new pod runs until it is told otherwise through the bucket, as a path inside the project."
  type        = string
  default     = "src/training/learn.py"
}

variable "settings" {
  description = "Settings a new pod starts from when the bucket has none for the run, as a path inside the image. The image carries none of its own, so leave this empty and give each run its settings through the bucket (control.py start RUN --settings FILE --build FILE)."
  type        = string
  default     = ""
}

variable "run_name" {
  description = "The run a new pod plays until it is told otherwise through the bucket. Runs are kept in /workspace/runs/<name> on the pod and under the same name in the bucket."
  type        = string
  default     = "deep"
}

variable "stop_when_done" {
  description = "Stop the pod when a run ends by itself, so it stops costing money. (A run that fails in its first ten minutes leaves the pod on, so its settings can be put right; a pod with nothing running stops itself after an hour.)"
  type        = bool
  default     = true
}

variable "sync_bucket" {
  description = "Optional: also keep a copy of the run in a bucket, e.g. s3://my-bucket/runs. Any S3-compatible store works, including Google Cloud Storage with HMAC keys."
  type        = string
  default     = ""
}

variable "content_bucket" {
  description = "Where the game's content is fetched from (the packs a build names with `packs: main`), e.g. s3://my-content. It is reached at sync_endpoint with the same keys. Send content to it with: control.py content push"
  type        = string
  default     = ""
}

variable "sync_endpoint" {
  description = "The bucket's address, for anything that is not Amazon. Google Cloud Storage: https://storage.googleapis.com"
  type        = string
  default     = ""
}

variable "sync_access_key" {
  description = "The bucket's access key."
  type        = string
  default     = ""
  sensitive   = true
}

variable "sync_secret_key" {
  description = "The bucket's secret key."
  type        = string
  default     = ""
  sensitive   = true
}

variable "ssh_public_key" {
  description = "Empty: the pod trusts the SSH keys in your RunPod account's settings (add one there for each computer; a pod picks them up when it starts). Or a path to one public key on this computer, which the pod then trusts instead of the account's."
  type        = string
  default     = ""
}