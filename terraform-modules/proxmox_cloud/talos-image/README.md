# talos-image

Builds a Talos Image Factory schematic with the given system extensions and downloads the
`nocloud` qcow2 disk image into a Proxmox storage that accepts the `import` content type.
The image is downloaded once per host, or once in total when the storage is shared.

## Inputs

| Name | Description | Type | Default |
|---|---|---|---|
| talos_version | Talos version, for example `v1.14.8` | `string` | required |
| system_extensions | Official system extensions | `list(string)` | `["siderolabs/qemu-guest-agent"]` |
| image_storage | Storage with the `import` content type | `string` | required |
| image_storage_shared | Storage is shared by all hosts | `bool` | `false` |
| hosts | Proxmox hosts that run cluster VMs | `list(string)` | required |

## Outputs

| Name | Description |
|---|---|
| schematic_id | Image Factory schematic ID |
| installer_image | Talos installer image for upgrades |
| image_file_ids | Disk image file ID per host, for `import_from` |
