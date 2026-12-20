resource "talos_image_factory_schematic" "this" {
  schematic = yamlencode({
    customization = {
      systemExtensions = {
        officialExtensions = var.system_extensions
      }
    }
  })
}

data "talos_image_factory_urls" "this" {
  talos_version     = var.talos_version
  schematic_id      = talos_image_factory_schematic.this.id
  platform          = "nocloud"
  architecture      = "amd64"
  disk_image_format = "qcow2"
}

locals {
  download_hosts = var.image_storage_shared ? [sort(var.hosts)[0]] : sort(distinct(var.hosts))
  file_name      = "talos-${var.talos_version}-${substr(talos_image_factory_schematic.this.id, 0, 12)}-nocloud-amd64.qcow2"
}

resource "proxmox_download_file" "talos" {
  for_each = toset(local.download_hosts)

  node_name    = each.value
  datastore_id = var.image_storage
  content_type = "import"
  file_name    = local.file_name
  url          = data.talos_image_factory_urls.this.urls.disk_image
  overwrite    = false
}
