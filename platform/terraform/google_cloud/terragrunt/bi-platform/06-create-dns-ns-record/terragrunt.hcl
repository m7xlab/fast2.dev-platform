terraform {
  source = "${include.root.locals.module_base}google_cloud/cloud-dns-recordset${include.root.locals.module_ref}"
}

include "root" {
  path = find_in_parent_folders("root.hcl")
  expose = true
}

# Only create dependencies if we're creating DNS records for fast2.dev domain
locals {
  # Check if the domain is fast2.dev by looking at the domain_name from the root locals
  is_fast2dev_domain = length(regexall(".*\\.fast\\.bi\\.?$", include.root.locals.domain_name)) > 0
}

dependencies {
  paths = local.is_fast2dev_domain ? ["../01-create-project", "../02-enable-apis","../05-create-dns-zone"] : []
}

dependency "zone" {
  config_path = "../05-create-dns-zone"
  skip_outputs = !local.is_fast2dev_domain
  mock_outputs = {
    name_servers = ["ns1"]
  }
}

inputs = {
  project_id = include.root.locals.mgmt_zone_project_id
  type       = "public"
  name       = include.root.locals.mgmt_zone_name
  domain     = include.root.locals.mgmt_zone_domain
  enabled    = local.is_fast2dev_domain

  recordsets = local.is_fast2dev_domain ? [
    {
      name    = include.root.locals.dns_record_name
      type    = "NS"
      ttl     = 21600
      records = dependency.zone.outputs.name_servers
    },
  ] : []
}
