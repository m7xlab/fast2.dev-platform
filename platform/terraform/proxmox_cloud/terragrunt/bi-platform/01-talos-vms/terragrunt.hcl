terraform {
  source = "${include.root.locals.module_base}proxmox_cloud/talos-vms${include.root.locals.module_ref}"
}

include "root" {
  path   = find_in_parent_folders("root.hcl")
  expose = true
}

locals {
  cfg = include.root.locals.cfg
}

dependency "image" {
  config_path = "../00-talos-image"
  mock_outputs = {
    image_file_ids  = { for h in distinct([for n in values(local.cfg.nodes) : n.host]) : h => "${local.cfg.image_storage}:import/talos.qcow2" }
    installer_image = "factory.talos.dev/nocloud-installer/mock:${local.cfg.talos_version}"
  }
  mock_outputs_allowed_terraform_commands = ["validate", "plan"]
}

inputs = {
  cluster_name   = local.cfg.cluster_name
  nodes          = local.cfg.nodes
  image_file_ids = dependency.image.outputs.image_file_ids
  vm_storage     = local.cfg.vm_storage
  bridge         = local.cfg.bridge
  vlan_id        = local.cfg.vlan_id
  network_prefix = local.cfg.network_prefix
  gateway        = local.cfg.gateway
  dns_servers    = local.cfg.dns_servers
}
