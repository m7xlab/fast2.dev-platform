output "nodes" {
  description = "Created nodes: name => role, host, IP and VM ID"
  value = {
    for name, n in var.nodes : name => {
      role  = n.role
      host  = n.host
      ip    = n.ip
      vm_id = proxmox_virtual_environment_vm.node[name].vm_id
    }
  }
}
