# talos-cluster

Generates the Talos machine configuration for every node, applies it, bootstraps etcd on the
first control plane, waits for the cluster to be healthy and writes `kubeconfig` and
`talosconfig` (mode 0600) to `output_path`. Control planes share the API virtual IP. After the
cluster is healthy, the Cilium LoadBalancer IP pool and L2 announcement policy are applied with
`kubectl`.

## Inputs

| Name | Description | Type | Default |
|---|---|---|---|
| cluster_name | Cluster name; also the Proxmox CCM/CSI region | `string` | required |
| nodes | Node name to `role`, `host`, `ip`, `vm_id` (from talos-vms) | `map(object)` | required |
| vip | Kubernetes API virtual IP | `string` | required |
| interface | Node interface for the VIP and L2 announcements | `string` | `ens18` |
| talos_version | Talos version | `string` | required |
| kubernetes_version | Kubernetes version | `string` | required |
| installer_image | Talos installer image (from talos-image) | `string` | required |
| proxmox_api_url | Proxmox API URL ending in `/api2/json` | `string` | required |
| proxmox_token_id | Token for the CCM and CSI driver | `string` | required |
| proxmox_token_secret | Token secret (sensitive) | `string` | required |
| proxmox_insecure | Skip TLS verification of the Proxmox API | `bool` | `false` |
| csi_storage | Storage for Kubernetes volumes | `string` | required |
| lb_pool_start / lb_pool_stop | LoadBalancer IP range | `string` | required |
| versions | Add-on versions (`cilium`, `cilium_cli`, `proxmox_ccm`, `proxmox_csi`, `kubelet_serving_cert_approver`, `metrics_server`, `etcd_backup_image`) | `object` | required |
| output_path | Directory for kubeconfig and talosconfig | `string` | required |

## Outputs

| Name | Description |
|---|---|
| kubeconfig_path | Path of the kubeconfig |
| talosconfig_path | Path of the talosconfig |
| endpoint | Kubernetes API endpoint |

Requires `kubectl` on the machine that runs Terraform.
