# Proxmox VE modules

Create a Talos Linux Kubernetes cluster on Proxmox VE. The installer runs them through
`platform/terraform/proxmox_cloud/terragrunt` in this order:

| Module | Creates |
|---|---|
| [talos-image](talos-image/) | Talos Image Factory schematic (qemu-guest-agent) and the `nocloud` disk image in a Proxmox storage |
| [talos-vms](talos-vms/) | One VM per node, with a static IP from a cloud-init drive |
| [talos-cluster](talos-cluster/) | Talos configuration, bootstrap, kubeconfig and talosconfig, cluster add-ons |

Cluster add-ons are part of the Talos configuration: Cilium (kube-proxy replacement, native
routing, L2 LoadBalancer announcements), Proxmox cloud controller manager, Proxmox CSI driver with
the `proxmox-default` (ext4, default) and `proxmox-xfs` StorageClasses, metrics-server, the
kubelet serving certificate approver, and an hourly etcd snapshot CronJob.

Provider credentials come from `PROXMOX_VE_ENDPOINT`, `PROXMOX_VE_API_TOKEN` and
`PROXMOX_VE_INSECURE`. The token secret used by the cloud controller manager and CSI driver is
passed as `TF_VAR_proxmox_token_secret`. Requires Proxmox VE 8.4 or later (disk import from storage).
