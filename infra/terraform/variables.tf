variable "image" {
  description = "Where the container image is pushed and pulled from, with a tag, e.g. docker.io/yourname/hero-train:v1. It must be public: RunPod pulls it without a login. Use a new tag whenever the code or settings change, or the pod keeps the image it already has."
  type        = string
}

variable "build_image" {
  description = "Build the image on this computer and push it before the pod is made. Needs Docker running and `docker login` done for the registry."
  type        = bool
  default     = true
}

variable "project_dir" {
  description = "Your local copy of the project (the folder holding train.Dockerfile), which the image is built from."
  type        = string
  default     = "../.."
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
  description = "The training script to run, as a path inside the project."
  type        = string
  default     = "src/training/learn.py"
}

variable "settings" {
  description = "Its settings file, as a path inside the project."
  type        = string
  default     = "config/training/learn.yaml"
}

variable "run_name" {
  description = "A name for this run. It is kept in /workspace/runs/<run_name> on the pod; a pod started with the same name and storage carries the run on."
  type        = string
  default     = "deep"
}

variable "stop_when_done" {
  description = "Stop the pod when the training script ends, whether it finished or failed, so it stops costing money."
  type        = bool
  default     = true
}

variable "sync_bucket" {
  description = "Optional: also keep a copy of the run in a bucket, e.g. s3://my-bucket/runs. Any S3-compatible store works, including Google Cloud Storage with HMAC keys."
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
  description = "The public key to log in to the pod with, as a path on this computer. The pod trusts this key whatever keys your RunPod account has."
  type        = string
  default     = "~/.ssh/id_ed25519.pub"
}