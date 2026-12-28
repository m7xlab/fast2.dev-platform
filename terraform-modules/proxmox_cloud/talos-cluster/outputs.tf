output "kubeconfig_path" {
  description = "Path of the cluster kubeconfig"
  value       = local_sensitive_file.kubeconfig.filename
}

output "talosconfig_path" {
  description = "Path of the talosctl client configuration"
  value       = local_sensitive_file.talosconfig.filename
}

output "endpoint" {
  description = "Kubernetes API endpoint"
  value       = local.endpoint
}
