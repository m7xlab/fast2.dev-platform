terraform {
  # Cloud-native Route53 hosted zone for the platform subdomain ({customer}.{domain}),
  # mirroring GCP's 05-create-dns-zone. The parent zone delegates to it in 06.
  source = "git::https://github.com/terraform-aws-modules/terraform-aws-route53.git//modules/zones?ref=v3.1.0"
}

include "root" {
  path   = find_in_parent_folders("root.hcl")
  expose = true
}

inputs = {
  zones = {
    (include.root.locals.subdomain) = {
      comment = "fast2.dev platform subdomain for ${include.root.locals.customer}"
      tags = {
        customer = include.root.locals.customer
        platform = "fast2.dev"
      }
    }
  }
}
