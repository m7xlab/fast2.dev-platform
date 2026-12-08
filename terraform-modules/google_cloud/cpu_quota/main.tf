# Asks Google for enough CPU quota to let the GKE cluster scale to its maximum.
# New projects start at 12 CPUs. Google approves or refuses the request; it never blocks the apply.

locals {
  vcpus_per_node = tonumber(regex("-(\\d+)$", var.machine_type)[0])
  cpus           = var.max_node_count * local.vcpus_per_node
}

resource "google_cloud_quotas_quota_preference" "cpus_all_regions" {
  parent        = "projects/${var.project}"
  name          = "compute_googleapis_com-cpus-all-regions"
  service       = "compute.googleapis.com"
  quota_id      = "CPUS-ALL-REGIONS-per-project"
  contact_email = var.contact_email
  justification = "fast2.dev data platform: GKE cluster autoscaling up to ${var.max_node_count} x ${var.machine_type}"
  quota_config {
    preferred_value = local.cpus
  }
}

data "google_cloud_quotas_quota_info" "cpus_region" {
  parent   = "projects/${var.project}"
  service  = "compute.googleapis.com"
  quota_id = "CPUS-per-project-region"
}

locals {
  region_cpus_now = try(tonumber(one([
    for d in data.google_cloud_quotas_quota_info.cpus_region.dimensions_infos :
    d.details[0].value if lookup(d.dimensions, "region", "") == var.region
  ])), null)
}

resource "google_cloud_quotas_quota_preference" "cpus_region" {
  count         = local.region_cpus_now == null ? 0 : 1
  parent        = "projects/${var.project}"
  name          = "compute_googleapis_com-cpus-${var.region}"
  service       = "compute.googleapis.com"
  quota_id      = "CPUS-per-project-region"
  dimensions    = { region = var.region }
  contact_email = var.contact_email
  justification = "fast2.dev data platform: GKE cluster autoscaling up to ${var.max_node_count} x ${var.machine_type}"
  quota_config {
    preferred_value = max(local.cpus, local.region_cpus_now)
  }
}

moved {
  from = google_cloud_quotas_quota_preference.cpus_region
  to   = google_cloud_quotas_quota_preference.cpus_region[0]
}
