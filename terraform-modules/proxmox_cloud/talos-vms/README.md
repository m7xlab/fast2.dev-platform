# talos-vms

Creates one Proxmox VM per node from the Talos disk image. Each VM gets its static IP, gateway
and DNS servers from a cloud-init drive, so no DHCP server is needed: Talos starts in maintenance
mode on that IP and waits for its configuration.

## Inputs

| Name | Description | Type | Default |
|---|---|---|---|
| cluster_name | Used as VM tag | `string` | required |
| nodes | Map of node name to `role`, `host`, `vm_id`, `ip`, `cores`, `memory_mib`, `disk_gb` | `map(object)` | required |
| image_file_ids | Disk image file ID per host (from talos-image) | `map(string)` | required |
| vm_storage | Storage for system disks and cloud-init drives | `string` | required |
| bridge | Network bridge | `string` | `vmbr0` |
| vlan_id | VLAN tag | `number` | `null` |
| network_prefix | Prefix length of the node network | `number` | required |
| gateway | Default gateway | `string` | required |
| dns_servers | DNS servers | `list(string)` | required |

## Outputs

| Name | Description |
|---|---|
| nodes | Node name to role, host, IP and VM ID |
