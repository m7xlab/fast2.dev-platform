# Proxmox VE (Talos)

Phase 1 for `cloud_provider: self-managed` with `onprem_provisioner: proxmox`. The installer
writes `terragrunt/defaults.yaml` and `terragrunt/bi-platform/root.hcl` from the wizard answers
and runs `terragrunt apply --all` in `terragrunt/`:

| Unit | Module |
|---|---|
| `00-talos-image` | `terraform-modules/proxmox_cloud/talos-image` |
| `01-talos-vms` | `terraform-modules/proxmox_cloud/talos-vms` |
| `02-talos-cluster` | `terraform-modules/proxmox_cloud/talos-cluster` (writes `kubeconfig` and `talosconfig`) |

State is local (`bi-platform/<unit>/.terraform/<customer>/...`).

## Prerequisites on Proxmox

Proxmox VE 8.4 or later.

1. A storage that accepts the `import` content type, on every host that runs cluster VMs
   (or one shared storage). For the default `local` storage, add `import` to the content
   types it already has:

   ```bash
   pvesm status --content import          # storages that already accept it
   pvesm set local --content iso,vztmpl,backup,import
   ```

2. An API token for the installer, also used by the cloud controller manager and CSI driver:

   ```bash
   pveum role add Fast2devTalos -privs "Datastore.Allocate Datastore.AllocateSpace \
     Datastore.AllocateTemplate Datastore.Audit Sys.Audit Sys.Modify SDN.Use SDN.Audit \
     VM.Allocate VM.Audit VM.Config.CDROM VM.Config.CPU VM.Config.Cloudinit VM.Config.Disk \
     VM.Config.HWType VM.Config.Memory VM.Config.Network VM.Config.Options VM.PowerMgmt \
     VM.GuestAgent.Audit"
   pveum user add fast2dev@pve
   pveum aclmod / -user fast2dev@pve -role Fast2devTalos
   pveum user token add fast2dev@pve installer --privsep 0
   ```

   The installer asks for the token ID (`fast2dev@pve!installer`) and its secret.

3. A free IP plan in the node network: one API virtual IP, one IP per node, and a
   LoadBalancer range. The last IP of the range is used by the platform ingress.

## Run Terragrunt by hand

```bash
export PROXMOX_VE_ENDPOINT=https://pve.example.com:8006
export PROXMOX_VE_API_TOKEN='fast2dev@pve!installer=<secret>'
export PROXMOX_VE_INSECURE=true
export TF_VAR_proxmox_token_secret='<secret>'
cd terragrunt && terragrunt run --all plan
```
