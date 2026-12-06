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

output "copy_results" {
  description = "Copy the run to this computer, using the address and port from the pod's Connect panel (SSH over exposed TCP)."
  value       = "scp -r -P PORT root@ADDRESS:/workspace/runs/${var.run_name} ${var.project_dir}/data/training/learn/runs/"
}
