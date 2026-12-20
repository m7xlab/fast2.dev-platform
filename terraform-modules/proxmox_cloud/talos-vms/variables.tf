variable "cluster_name" {
  description = "Cluster name, used as a VM tag and name prefix"
  type        = string
}

variable "nodes" {
  description = "Cluster nodes by name"
  type = map(object({
    role       = string # controlplane or worker
    host       = string # Proxmox host
    vm_id      = number
    ip         = string # without prefix length
    cores      = number
    memory_mib = number
    disk_gb    = number
  }))

  validation {
    condition     = alltrue([for n in values(var.nodes) : contains(["controlplane", "worker"], n.role)])
    error_message = "Node role must be controlplane or worker."
  }
}

variable "image_file_ids" {
  description = "Talos disk image file ID per Proxmox host"
  type        = map(string)
}

variable "vm_storage" {
  description = "Proxmox storage for VM system disks and cloud-init drives"
  type        = string
}

variable "bridge" {
  description = "Proxmox network bridge"
  type        = string
  default     = "vmbr0"
}

variable "vlan_id" {
  description = "VLAN tag, or null for none"
  type        = number
  default     = null
}

variable "network_prefix" {
  description = "Prefix length of the node network, for example 22"
  type        = number
}

variable "gateway" {
  description = "Default gateway of the node network"
  type        = string
}

variable "dns_servers" {
  description = "DNS servers for the nodes"
  type        = list(string)
}
