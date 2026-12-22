variable "cluster_name" {
  description = "Kubernetes cluster name; also the Proxmox CCM/CSI region"
  type        = string
}

variable "nodes" {
  description = "Cluster nodes by name (output of talos-vms)"
  type = map(object({
    role  = string
    host  = string
    ip    = string
    vm_id = number
  }))
}

variable "vip" {
  description = "Kubernetes API virtual IP, shared by the control-plane nodes"
  type        = string
}

variable "interface" {
  description = "Node network interface that carries the VIP and L2 announcements"
  type        = string
  default     = "ens18"
}

variable "talos_version" {
  description = "Talos Linux version, for example v1.14.8"
  type        = string
}

variable "kubernetes_version" {
  description = "Kubernetes version, for example 1.37.4"
  type        = string
}

variable "installer_image" {
  description = "Talos installer image (Image Factory) for upgrades"
  type        = string
}

variable "proxmox_api_url" {
  description = "Proxmox API URL, for example https://pve.example.com:8006/api2/json"
  type        = string
}

variable "proxmox_token_id" {
  description = "Proxmox API token ID used by the cloud controller manager and CSI driver"
  type        = string
}

variable "proxmox_token_secret" {
  description = "Proxmox API token secret"
  type        = string
  sensitive   = true
}

variable "proxmox_insecure" {
  description = "Skip TLS verification of the Proxmox API (self-signed Proxmox certificate)"
  type        = bool
  default     = false
}

variable "csi_storage" {
  description = "Proxmox storage for Kubernetes persistent volumes"
  type        = string
}

variable "lb_pool_start" {
  description = "First IP of the LoadBalancer pool"
  type        = string
}

variable "lb_pool_stop" {
  description = "Last IP of the LoadBalancer pool"
  type        = string
}

variable "versions" {
  description = "Add-on versions"
  type = object({
    cilium                        = string
    cilium_cli                    = string
    proxmox_ccm                   = string
    proxmox_csi                   = string
    kubelet_serving_cert_approver = string
    metrics_server                = string
    etcd_backup_image             = string
  })
}

variable "output_path" {
  description = "Directory where kubeconfig and talosconfig are written"
  type        = string
}
