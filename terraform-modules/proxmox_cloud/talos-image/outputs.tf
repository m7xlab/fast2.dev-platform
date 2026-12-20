output "schematic_id" {
  description = "Talos Image Factory schematic ID"
  value       = talos_image_factory_schematic.this.id
}

output "installer_image" {
  description = "Talos installer image for this schematic and version"
  value       = data.talos_image_factory_urls.this.urls.installer
}

output "image_file_ids" {
  description = "Disk image file ID per host, for import_from"
  value = {
    for host in distinct(var.hosts) : host => (
      var.image_storage_shared ? one(values(proxmox_download_file.talos)).id : proxmox_download_file.talos[host].id
    )
  }
}
