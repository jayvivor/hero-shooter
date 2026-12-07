output "pod_id" {
  description = "The pod. Its page in the RunPod console has the log and, under Connect, the SSH command."
  value       = runpod_pod.trainer.id
}

output "status" {
  value = runpod_pod.trainer.status
}

output "data_center" {
  description = "Where RunPod put it."
  value       = runpod_pod.trainer.data_center_id
}

output "cost_per_hour" {
  value = runpod_pod.trainer.cost
}

# The pod's SSH address and port, as RunPod reports them now. They exist only
# while the pod is running, and change each time it starts; if these outputs
# are empty or stale, run: terraform apply -refresh-only
data "runpod_pod" "trainer" {
  id = runpod_pod.trainer.id
}

locals {
  ssh_host = try(data.runpod_pod.trainer.ssh.direct.host, null)
  ssh_port = try(data.runpod_pod.trainer.ssh.direct.port, null)
  ssh_user = coalesce(try(data.runpod_pod.trainer.ssh.direct.username, null), "root")
}

output "ssh" {
  description = "Log in to the pod."
  value       = local.ssh_host == null ? "not running yet; run terraform apply -refresh-only once it is" : "ssh -p ${local.ssh_port} ${local.ssh_user}@${local.ssh_host}"
}

output "copy_results" {
  description = "Copy the run to this computer."
  value       = local.ssh_host == null ? "not running yet; run terraform apply -refresh-only once it is" : "scp -r -P ${local.ssh_port} ${local.ssh_user}@${local.ssh_host}:/workspace/runs/${var.run_name} ${var.project_dir}/data/training/learn/runs/"
}
