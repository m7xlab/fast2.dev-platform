terraform {
  # NS delegation: create the subdomain's NS records in the PARENT Route53 zone,
  # mirroring GCP's 06-create-dns-ns-record. Only runs when the parent zone is in
  # Route53; for a Cloudflare/other parent, delegation is done manually (the NS
  # values are printed by 05-create-dns-zone).
  source = "git::https://github.com/terraform-aws-modules/terraform-aws-route53.git//modules/records?ref=v3.1.0"
}

include "root" {
  path   = find_in_parent_folders("root.hcl")
  expose = true
}

locals {
  parent_in_route53 = include.root.locals.parent_dns_provider == "route53"
}

dependencies {
  paths = local.parent_in_route53 ? ["../05-create-dns-zone"] : []
}

dependency "zone" {
  config_path  = "../05-create-dns-zone"
  skip_outputs = !local.parent_in_route53
  mock_outputs = {
    route53_zone_name_servers = {
      (include.root.locals.subdomain) = ["ns-1.example.org", "ns-2.example.com"]
    }
  }
}

inputs = {
  create    = local.parent_in_route53
  zone_name = include.root.locals.parent_dns_zone_name

  records = local.parent_in_route53 ? [
    {
      name    = include.root.locals.dns_record_name
      type    = "NS"
      ttl     = 21600
      records = dependency.zone.outputs.route53_zone_name_servers[include.root.locals.subdomain]
    },
  ] : []
}
