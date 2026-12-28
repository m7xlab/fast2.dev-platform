terraform {
  source = "${include.root.locals.module_base}proxmox_cloud/talos-cluster${include.root.locals.module_ref}"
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
    installer_image = "factory.talos.dev/nocloud-installer/mock:${local.cfg.talos_version}"
  }
  mock_outputs_allowed_terraform_commands = ["validate", "plan"]
}

dependency "vms" {
  config_path = "../01-talos-vms"
  mock_outputs = {
    nodes = { for name, n in local.cfg.nodes : name => { role = n.role, host = n.host, ip = n.ip, vm_id = n.vm_id } }
  }
  mock_outputs_allowed_terraform_commands = ["validate", "plan"]
}

# proxmox_token_secret comes from TF_VAR_proxmox_token_secret, set by the installer.
inputs = {
  cluster_name       = local.cfg.cluster_name
  nodes              = dependency.vms.outputs.nodes
  vip                = local.cfg.vip
  interface          = local.cfg.interface
  talos_version      = local.cfg.talos_version
  kubernetes_version = local.cfg.kubernetes_version
  installer_image    = dependency.image.outputs.installer_image
  proxmox_api_url    = local.cfg.proxmox_api_url
  proxmox_token_id   = local.cfg.proxmox_token_id
  proxmox_insecure   = local.cfg.proxmox_insecure
  csi_storage        = local.cfg.csi_storage
  lb_pool_start      = local.cfg.lb_pool_start
  lb_pool_stop       = local.cfg.lb_pool_stop
  versions           = local.cfg.versions
  output_path        = get_terragrunt_dir()
}
