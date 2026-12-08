variable "project" {
  description = "Project to raise the CPU quota for."
  type        = string
}

variable "region" {
  description = "Region of the GKE cluster."
  type        = string
}

variable "machine_type" {
  description = "GKE node machine type, e.g. e2-standard-4."
  type        = string
}

variable "max_node_count" {
  description = "Maximum nodes the cluster autoscaler may create."
  type        = number
}

variable "contact_email" {
  description = "Email Google contacts about the quota request."
  type        = string
}
