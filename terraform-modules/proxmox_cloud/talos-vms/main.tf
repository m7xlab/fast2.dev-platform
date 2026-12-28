resource "proxmox_virtual_environment_vm" "node" {
  for_each = var.nodes

  name        = each.key
  node_name   = each.value.host
  vm_id       = each.value.vm_id
  tags        = [var.cluster_name, each.value.role]
  description = "fast2.dev ${var.cluster_name} ${each.value.role}"

  on_boot         = true
  started         = true
  stop_on_destroy = true
  scsi_hardware   = "virtio-scsi-pci"
  boot_order      = ["scsi0"]

  operating_system {
    type = "l26"
  }

  cpu {
    type  = "host"
    cores = each.value.cores
  }

  memory {
    dedicated = each.value.memory_mib
  }

  agent {
    enabled = true
  }

  disk {
    interface    = "scsi0"
    datastore_id = var.vm_storage
    import_from  = var.image_file_ids[each.value.host]
    size         = each.value.disk_gb
    file_format  = "raw"
    iothread     = false
    discard      = "on"
    ssd          = true
  }

  network_device {
    bridge  = var.bridge
    vlan_id = var.vlan_id
  }

  initialization {
    datastore_id = var.vm_storage

    ip_config {
      ipv4 {
        address = "${each.value.ip}/${var.network_prefix}"
        gateway = var.gateway
      }
    }

    dns {
      servers = var.dns_servers
    }
  }

  lifecycle {
    ignore_changes = [disk[0].import_from]
  }
}
