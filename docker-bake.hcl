# Building the images, with `docker buildx bake`.
#
#   docker buildx bake train                  build the training image for this computer to run
#   docker buildx bake train --push           build it and push it to the registry named in IMAGE
#   docker buildx bake server                 the game server's image
#
# Set where it goes first. PowerShell:
#
#   $env:IMAGE = "docker.io/YOU/hero-train:v8"
#   $env:COMMIT = git rev-parse HEAD          (optional: recorded in the image and shown in the pod's status)
#   docker login
#   docker buildx bake train --push
#
# bash:  IMAGE=docker.io/YOU/hero-train:v8 COMMIT=$(git rev-parse HEAD) docker buildx bake train --push
#
# Then give the same tag to Terraform (infra/terraform: -var image=...), which
# makes the pod. The training image only needs rebuilding when the Rust kernel,
# the senses helper or the Python packages change; settings and Python code
# reach a running pod through the bucket (src/scripts/training/control.py).

variable "IMAGE" {
  default = "hero-train:dev"
}

variable "SERVER_IMAGE" {
  default = "hero-server:dev"
}

variable "COMMIT" {
  default = ""
}

# To pin PyTorch: TORCH=torch==2.9.0
variable "TORCH" {
  default = "torch"
}

group "default" {
  targets = ["train"]
}

target "train" {
  context    = "."
  dockerfile = "train.Dockerfile"
  tags       = [IMAGE]
  platforms  = ["linux/amd64"]
  args = {
    COMMIT = COMMIT
    TORCH  = TORCH
  }
}

target "server" {
  context    = "."
  dockerfile = "server.Dockerfile"
  tags       = [SERVER_IMAGE]
  platforms  = ["linux/amd64"]
}
