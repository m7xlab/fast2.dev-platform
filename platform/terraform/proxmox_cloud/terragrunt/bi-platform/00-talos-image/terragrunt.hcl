terraform {
  source = "${include.root.locals.module_base}proxmox_cloud/talos-image${include.root.locals.module_ref}"
}

include "root" {
  path   = find_in_parent_folders("root.hcl")
  expose = true
}

locals {
  cfg = include.root.locals.cfg
}

inputs = {
  talos_version        = local.cfg.talos_version
  image_storage        = local.cfg.image_storage
  image_storage_shared = local.cfg.image_storage_shared
  hosts                = distinct([for n in values(local.cfg.nodes) : n.host])
}
