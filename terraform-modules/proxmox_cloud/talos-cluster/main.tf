locals {
  # Talos default pod subnet; Cilium routes it natively.
  pod_cidr       = "10.244.0.0/16"
  control_planes = { for name, n in var.nodes : name => n if n.role == "controlplane" }
  workers        = { for name, n in var.nodes : name => n if n.role == "worker" }
  cp_ips         = [for name in sort(keys(local.control_planes)) : local.control_planes[name].ip]
  endpoint       = "https://${var.vip}:6443"

  proxmox_cluster_config = yamlencode({
    clusters = [{
      url          = var.proxmox_api_url
      insecure     = var.proxmox_insecure
      token_id     = var.proxmox_token_id
      token_secret = var.proxmox_token_secret
      region       = var.cluster_name
    }]
  })

  cilium_args = [
    "install",
    "--version=${trimprefix(var.versions.cilium, "v")}",
    "--set=ipam.mode=kubernetes",
    "--set=kubeProxyReplacement=true",
    "--set=k8sServiceHost=localhost",
    "--set=k8sServicePort=7445",
    "--set=l2announcements.enabled=true",
    "--set=routingMode=native",
    "--set=autoDirectNodeRoutes=true",
    "--set=ipv4NativeRoutingCIDR=${local.pod_cidr}",
    "--set=cgroup.autoMount.enabled=false",
    "--set=cgroup.hostRoot=/sys/fs/cgroup",
    "--set=securityContext.capabilities.ciliumAgent={CHOWN,KILL,NET_ADMIN,NET_RAW,IPC_LOCK,SYS_ADMIN,SYS_RESOURCE,DAC_OVERRIDE,FOWNER,SETGID,SETUID}",
    "--set=securityContext.capabilities.cleanCiliumState={NET_ADMIN,SYS_ADMIN,SYS_RESOURCE}",
    "--set=operator.replicas=${length(var.nodes) > 1 ? 2 : 1}",
  ]

  cilium_install = [
    {
      apiVersion = "v1"
      kind       = "ServiceAccount"
      metadata   = { name = "cilium-install", namespace = "kube-system" }
    },
    {
      apiVersion = "rbac.authorization.k8s.io/v1"
      kind       = "ClusterRoleBinding"
      metadata   = { name = "cilium-install" }
      roleRef    = { apiGroup = "rbac.authorization.k8s.io", kind = "ClusterRole", name = "cluster-admin" }
      subjects   = [{ kind = "ServiceAccount", name = "cilium-install", namespace = "kube-system" }]
    },
    {
      apiVersion = "batch/v1"
      kind       = "Job"
      metadata   = { name = "cilium-install", namespace = "kube-system" }
      spec = {
        backoffLimit = 10
        template = {
          metadata = { labels = { app = "cilium-install" } }
          spec = {
            restartPolicy      = "OnFailure"
            serviceAccountName = "cilium-install"
            hostNetwork        = true
            tolerations        = [{ operator = "Exists" }]
            affinity = {
              nodeAffinity = {
                requiredDuringSchedulingIgnoredDuringExecution = {
                  nodeSelectorTerms = [{
                    matchExpressions = [{ key = "node-role.kubernetes.io/control-plane", operator = "Exists" }]
                  }]
                }
              }
            }
            containers = [{
              name    = "cilium-install"
              image   = "quay.io/cilium/cilium-cli:${var.versions.cilium_cli}"
              command = concat(["cilium"], local.cilium_args)
              env = [
                { name = "KUBERNETES_SERVICE_HOST", valueFrom = { fieldRef = { apiVersion = "v1", fieldPath = "status.podIP" } } },
                { name = "KUBERNETES_SERVICE_PORT", value = "6443" },
              ]
            }]
          }
        }
      }
    },
  ]

  storage_classes = [
    for sc in [
      { name = "proxmox-default", fstype = "ext4", default = true },
      { name = "proxmox-xfs", fstype = "xfs", default = false },
      ] : {
      apiVersion = "storage.k8s.io/v1"
      kind       = "StorageClass"
      metadata = {
        name        = sc.name
        annotations = { "storageclass.kubernetes.io/is-default-class" = tostring(sc.default) }
      }
      provisioner = "csi.proxmox.sinextra.dev"
      parameters = {
        "cache"                     = "writeback"
        "csi.storage.k8s.io/fstype" = sc.fstype
        "storage"                   = var.csi_storage
      }
      reclaimPolicy        = "Delete"
      volumeBindingMode    = "WaitForFirstConsumer"
      allowVolumeExpansion = true
    }
  ]

  etcd_backup = [
    {
      apiVersion = "v1"
      kind       = "Namespace"
      metadata   = { name = "etcd-backup" }
    },
    {
      apiVersion = "v1"
      kind       = "Secret"
      type       = "Opaque"
      metadata   = { name = "talosconfig", namespace = "etcd-backup" }
      stringData = { config = data.talos_client_configuration.this.talos_config }
    },
    {
      apiVersion = "batch/v1"
      kind       = "CronJob"
      metadata   = { name = "etcd-snapshot", namespace = "etcd-backup" }
      spec = {
        schedule                   = "7 * * * *"
        concurrencyPolicy          = "Forbid"
        successfulJobsHistoryLimit = 3
        failedJobsHistoryLimit     = 3
        startingDeadlineSeconds    = 300
        jobTemplate = {
          spec = {
            backoffLimit = 2
            template = {
              spec = {
                restartPolicy = "OnFailure"
                nodeSelector  = { "node-role.kubernetes.io/control-plane" = "" }
                tolerations   = [{ key = "node-role.kubernetes.io/control-plane", operator = "Exists", effect = "NoSchedule" }]
                containers = [{
                  name    = "snapshot"
                  image   = var.versions.etcd_backup_image
                  command = ["/bin/sh", "-c"]
                  args = [join("\n", [
                    "set -eu",
                    "apk add --no-cache curl >/dev/null",
                    "curl -fsSL -o /usr/local/bin/talosctl https://github.com/siderolabs/talos/releases/download/${var.talos_version}/talosctl-linux-amd64",
                    "chmod +x /usr/local/bin/talosctl",
                    "SNAP=/snapshots/etcd-snap-$(date -u +%Y%m%d-%H%M%S).db",
                    "TALOSCONFIG=/etc/talos/config talosctl -n \"$NODE_IP\" etcd snapshot \"$SNAP\"",
                    "find /snapshots -maxdepth 1 -name 'etcd-snap-*.db' -mtime +1 -delete",
                  ])]
                  env = [{ name = "NODE_IP", valueFrom = { fieldRef = { fieldPath = "status.hostIP" } } }]
                  resources = {
                    requests = { cpu = "50m", memory = "64Mi" }
                    limits   = { cpu = "200m", memory = "256Mi" }
                  }
                  volumeMounts = [
                    { name = "talosconfig", mountPath = "/etc/talos", readOnly = true },
                    { name = "snapshots", mountPath = "/snapshots" },
                  ]
                }]
                volumes = [
                  { name = "talosconfig", secret = { secretName = "talosconfig" } },
                  { name = "snapshots", hostPath = { path = "/var/local/etcd-snapshots", type = "DirectoryOrCreate" } },
                ]
              }
            }
          }
        }
      }
    },
  ]

  common_docs = [
    { apiVersion = "v1alpha1", kind = "KubeFlannelCNIConfig", "$patch" = "delete" },
    { apiVersion = "v1alpha1", kind = "KubeletConfig", extraArgs = { "rotate-server-certificates" = "true" } },
    {
      apiVersion   = "v1alpha1"
      kind         = "UnattendedInstallConfig"
      installer    = { image = var.installer_image }
      provisioning = { diskSelector = { match = "disk.dev_path == \"/dev/sda\"" }, wipe = false }
    },
  ]

  control_plane_docs = concat(local.common_docs, [
    {
      cluster = {
        externalCloudProvider = {
          enabled = true
          manifests = [
            "https://raw.githubusercontent.com/sergelogvinov/proxmox-cloud-controller-manager/${var.versions.proxmox_ccm}/docs/deploy/cloud-controller-manager.yml",
            "https://raw.githubusercontent.com/sergelogvinov/proxmox-csi-plugin/${var.versions.proxmox_csi}/docs/deploy/proxmox-csi-plugin-release.yml",
          ]
        }
      }
    },
    { apiVersion = "v1alpha1", kind = "KubeProxyConfig", enabled = false },
    { apiVersion = "v1alpha1", kind = "KubeAPIServerConfig", certExtraSANs = [var.vip] },
    {
      apiVersion = "v1alpha1"
      kind       = "KubeAdmissionControlConfig"
      name       = "PodSecurity"
      configuration = {
        apiVersion = "pod-security.admission.config.k8s.io/v1alpha1"
        kind       = "PodSecurityConfiguration"
        defaults = {
          enforce = "privileged", "enforce-version" = "latest"
          audit   = "privileged", "audit-version" = "latest"
          warn    = "privileged", "warn-version" = "latest"
        }
        exemptions = { namespaces = [], runtimeClasses = [], usernames = [] }
      }
    },
    {
      apiVersion = "v1alpha1"
      kind       = "KubeExternalManifestConfig"
      name       = "kubelet-serving-cert-approver"
      url        = "https://raw.githubusercontent.com/alex1989hu/kubelet-serving-cert-approver/${var.versions.kubelet_serving_cert_approver}/deploy/standalone-install.yaml"
    },
    {
      apiVersion = "v1alpha1"
      kind       = "KubeExternalManifestConfig"
      name       = "metrics-server"
      url        = "https://github.com/kubernetes-sigs/metrics-server/releases/download/${var.versions.metrics_server}/components.yaml"
    },
    {
      apiVersion = "v1alpha1"
      kind       = "KubeInlineManifestConfig"
      name       = "proxmox-cloud-controller-manager"
      manifest = yamlencode({
        apiVersion = "v1"
        kind       = "Secret"
        type       = "Opaque"
        metadata   = { name = "proxmox-cloud-controller-manager", namespace = "kube-system" }
        stringData = { "config.yaml" = local.proxmox_cluster_config }
      })
    },
    {
      apiVersion = "v1alpha1"
      kind       = "KubeInlineManifestConfig"
      name       = "proxmox-csi-plugin"
      manifest = join("---\n", [
        yamlencode({
          apiVersion = "v1"
          kind       = "Namespace"
          metadata   = { name = "csi-proxmox", labels = { "pod-security.kubernetes.io/enforce" = "privileged" } }
        }),
        yamlencode({
          apiVersion = "v1"
          kind       = "Secret"
          type       = "Opaque"
          metadata   = { name = "proxmox-csi-plugin", namespace = "csi-proxmox" }
          stringData = { "config.yaml" = local.proxmox_cluster_config }
        }),
      ])
    },
    {
      apiVersion = "v1alpha1"
      kind       = "KubeInlineManifestConfig"
      name       = "cilium-install"
      manifest   = join("---\n", [for m in local.cilium_install : yamlencode(m)])
    },
    {
      apiVersion = "v1alpha1"
      kind       = "KubeInlineManifestConfig"
      name       = "storage-classes"
      manifest   = join("---\n", [for m in local.storage_classes : yamlencode(m)])
    },
    {
      apiVersion = "v1alpha1"
      kind       = "KubeInlineManifestConfig"
      name       = "etcd-backup"
      manifest   = join("---\n", [for m in local.etcd_backup : yamlencode(m)])
    },
  ])

  worker_docs = concat(local.common_docs, [
    {
      cluster = { externalCloudProvider = { enabled = true } }
    },
  ])
}

locals {
  control_plane_patch = join("---\n", [for d in local.control_plane_docs : yamlencode(d)])
  worker_patch        = join("---\n", [for d in local.worker_docs : yamlencode(d)])
}

resource "talos_machine_secrets" "this" {
  talos_version = var.talos_version
}

data "talos_client_configuration" "this" {
  cluster_name         = var.cluster_name
  client_configuration = talos_machine_secrets.this.client_configuration
  endpoints            = local.cp_ips
  nodes                = local.cp_ips
}

data "talos_machine_configuration" "node" {
  for_each = var.nodes

  cluster_name       = var.cluster_name
  cluster_endpoint   = local.endpoint
  machine_type       = each.value.role
  machine_secrets    = talos_machine_secrets.this.machine_secrets
  talos_version      = var.talos_version
  kubernetes_version = var.kubernetes_version
  docs               = false
  examples           = false

  config_patches = [
    each.value.role == "controlplane" ? local.control_plane_patch : local.worker_patch,
    join("---\n", concat(
      [yamlencode({ apiVersion = "v1alpha1", kind = "HostnameConfig", auto = "off", hostname = each.key })],
      each.value.role == "controlplane" ? [yamlencode({ apiVersion = "v1alpha1", kind = "Layer2VIPConfig", name = var.vip, link = var.interface })] : [],
    )),
  ]
}

resource "talos_machine_configuration_apply" "node" {
  for_each = var.nodes

  client_configuration        = talos_machine_secrets.this.client_configuration
  machine_configuration_input = data.talos_machine_configuration.node[each.key].machine_configuration
  node                        = each.value.ip
  endpoint                    = each.value.ip
}

resource "talos_machine_bootstrap" "this" {
  depends_on = [talos_machine_configuration_apply.node]

  client_configuration = talos_machine_secrets.this.client_configuration
  node                 = local.cp_ips[0]
  endpoint             = local.cp_ips[0]
}

resource "talos_cluster_kubeconfig" "this" {
  depends_on = [talos_machine_bootstrap.this]

  client_configuration = talos_machine_secrets.this.client_configuration
  node                 = local.cp_ips[0]
  endpoint             = local.cp_ips[0]
}

data "talos_cluster_health" "this" {
  depends_on = [talos_cluster_kubeconfig.this]

  client_configuration = data.talos_client_configuration.this.client_configuration
  control_plane_nodes  = local.cp_ips
  worker_nodes         = [for name in sort(keys(local.workers)) : local.workers[name].ip]
  endpoints            = local.cp_ips

  timeouts = {
    read = "20m"
  }
}

resource "local_sensitive_file" "kubeconfig" {
  content         = talos_cluster_kubeconfig.this.kubeconfig_raw
  filename        = "${var.output_path}/kubeconfig"
  file_permission = "0600"
}

resource "local_sensitive_file" "talosconfig" {
  content         = data.talos_client_configuration.this.talos_config
  filename        = "${var.output_path}/talosconfig"
  file_permission = "0600"
}

resource "terraform_data" "load_balancer_pool" {
  depends_on = [data.talos_cluster_health.this, local_sensitive_file.kubeconfig]

  triggers_replace = [var.lb_pool_start, var.lb_pool_stop, var.interface]

  input = join("---\n", [
    yamlencode({
      apiVersion = "cilium.io/v2"
      kind       = "CiliumLoadBalancerIPPool"
      metadata   = { name = "${var.cluster_name}-pool" }
      spec       = { blocks = [{ start = var.lb_pool_start, stop = var.lb_pool_stop }] }
    }),
    yamlencode({
      apiVersion = "cilium.io/v2alpha1"
      kind       = "CiliumL2AnnouncementPolicy"
      metadata   = { name = "${var.cluster_name}-l2" }
      spec = {
        nodeSelector    = { matchExpressions = [{ key = "node-role.kubernetes.io/control-plane", operator = "DoesNotExist" }] }
        interfaces      = ["^${var.interface}$"]
        externalIPs     = true
        loadBalancerIPs = true
      }
    }),
  ])

  provisioner "local-exec" {
    environment = {
      KUBECONFIG = local_sensitive_file.kubeconfig.filename
      POOL       = self.input
    }
    command     = <<-EOT
      set -e
      for crd in ciliumloadbalancerippools.cilium.io ciliuml2announcementpolicies.cilium.io; do
        for i in $(seq 1 60); do kubectl get crd "$crd" >/dev/null 2>&1 && break; sleep 10; done
        kubectl wait --for condition=established --timeout=300s "crd/$crd"
      done
      printf '%s' "$POOL" | kubectl apply -f -
    EOT
    interpreter = ["/bin/sh", "-c"]
  }
}
