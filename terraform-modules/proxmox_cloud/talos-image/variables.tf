variable "talos_version" {
  description = "Talos Linux version, for example v1.14.8"
  type        = string
}

variable "system_extensions" {
  description = "Official Talos system extensions baked into the image"
  type        = list(string)
  default     = ["siderolabs/qemu-guest-agent"]
}

variable "image_storage" {
  description = "Proxmox storage with the 'import' content type that holds the Talos disk image"
  type        = string
}

variable "image_storage_shared" {
  description = "True when image_storage is shared by all hosts (NFS, Ceph): the image is downloaded once"
  type        = bool
  default     = false
}

variable "hosts" {
  description = "Proxmox hosts that run cluster VMs"
  type        = list(string)
}
