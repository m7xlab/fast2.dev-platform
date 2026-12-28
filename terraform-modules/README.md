# fast2.dev Terraform modules

Terraform modules used by the fast2.dev installer. The installer's Terragrunt templates
(`platform/terraform/`) load them from this folder, so a change here applies to every
new deployment. They are not published as a separate module registry.

| Cloud | Modules |
|---|---|
| [Google Cloud](google_cloud/) | Organisation folder, project, APIs, networking, GKE, DNS, service accounts, kubeconfig |
| [AWS](aws_cloud/) (preview) | VPC, EKS, DNS zone delegation |
| [Proxmox VE](proxmox_cloud/) | Talos image, VMs, Talos cluster with Cilium, Proxmox CCM and CSI |
| [Azure](azure_cloud/) | Planned |
| [Oracle Cloud](oracle_cloud/) | Planned |
