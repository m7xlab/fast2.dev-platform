"""
Teardown: destroy the entire environment, clean up state.

Owns the reverse-deployment logic that runs when the user passes
``--destroy`` to the CLI. Order matters — data services are removed
first (in reverse deployment order), then infrastructure services,
then cloud infrastructure, then local state files.

Also provides :func:`cleanup_local_environment` for the ``--cleanup``
flag (which only removes local temp files, not remote resources).
"""

from __future__ import annotations

import glob
import json
import os
import shutil
import subprocess
from pathlib import Path

import click

from cli.state import DeploymentState

GKE_CLUSTER_NAME = "data-development-platform"


def _terragrunt_destroy_all() -> subprocess.CompletedProcess:
    """`terragrunt destroy --all` with one progress line per unit; errors come back in stderr."""
    from deployers.clouds.terragrunt_progress import run_with_progress

    command = ["terragrunt", "destroy", "--all", "--non-interactive", "--no-color",
               "--log-format=json", "--log-level=info"]
    try:
        return run_with_progress(command, echo=click.echo)
    except subprocess.CalledProcessError as e:
        errors = [line for line in (e.output or "").splitlines() if '"level":"error"' in line]
        return subprocess.CompletedProcess(command, e.returncode, stdout=e.output or "",
                                           stderr="\n".join(errors[-5:]) or "see the log")


class EnvironmentDestroyer:
    """Tear down a deployed fast2.dev environment in the correct order."""

    CUSTOM_NAMESPACES = [
        "vault", "elastic-system", "cert-manager",
        "traefik-ingress", "stackgres", "monitoring",
        "external-dns", "global-postgresql", "k8s-cleanup",
        "sso-keycloak", "pvc-autoscaler", "data-cicd-runners",
        "global-object-storage", "data-cicd-workflows", "data-replication", "data-streaming",
        "data-orchestration", "data-modeling", "data-analysis",
        "data-governance", "data-control-plane", "data-mcp-hub", "data-dbt-server",
        "cicd-workload-trigger", "rustfs", "cicd-workflows", "dbt-server", "platform-backup",
    ]

    def __init__(self, state_file: str) -> None:
        self.state_file = state_file
        self.state = DeploymentState()
        self.state.load_state(state_file)
        self.cloud_errors: list[str] = []

    # ------------------------------------------------------------------ main flow

    def destroy_environment(self) -> None:
        """Destroy the entire environment in the correct order."""
        click.echo("\n🗑️  ENVIRONMENT DESTRUCTION")
        click.echo("=" * 50)

        if not self.state.config:
            click.echo("❌ No deployment configuration found. Nothing to destroy.")
            return

        # Show what will be destroyed
        self._show_destruction_summary()

        # Step 1: Destroy Kubernetes resources (Helm charts and namespaces)
        self._destroy_kubernetes_resources()

        # Step 2: Destroy cloud infrastructure
        self._destroy_cloud_infrastructure()

        # Step 3: Clean up state and configuration
        self._cleanup_state()

        if self.cloud_errors:
            click.echo(f"\n⚠️  Environment destruction completed with {len(self.cloud_errors)} cloud error(s):")
            for err in self.cloud_errors:
                click.echo(f"   - {err}")
            click.echo("   Re-run the destroy once the cause is resolved; it is safe to run again.")
        else:
            click.echo("\n✅ Environment destruction completed successfully!")
        click.echo("💡 You can now run 'f2dev install' to start a fresh deployment.")

    def _show_destruction_summary(self) -> None:
        click.echo("📋 Destruction Summary:")
        click.echo(f"  Customer: {self.state.config.get('customer', 'Unknown')}")
        click.echo(f"  Cloud Provider: {self.state.config.get('cloud_provider', 'Unknown')}")
        click.echo(f"  Domain: {self.state.config.get('domain_name', 'Unknown')}")

        infra_services = len([s for s in self.state.deployed_services.get("infrastructure_services", {}).values() if s.get('deployed')])
        data_services = len([s for s in self.state.deployed_services.get("data_services", {}).values() if s.get('deployed')])

        click.echo(f"  Infrastructure Services: {infra_services} deployed")
        click.echo(f"  Data Services: {data_services} deployed")
        click.echo("")

    # ------------------------------------------------------------------ K8s

    def _ensure_kubeconfig(self) -> str | None:
        """Return a usable kubeconfig path, regenerating it from Terraform state if needed.

        Phase 6 removes the local kubeconfig, and ``--destroy --all`` restores a
        deployment onto a fresh machine where it never existed. In both cases the
        cluster is still running, so for GCP the kubeconfig is regenerated from the
        ``17-kubeconfig`` module. Without it the Kubernetes teardown is skipped and the
        cloud destroy orphans the resources Kubernetes created (PVC disks, load-balancer
        IPs, DNS records)."""
        path = self.state.kubeconfig_path
        if path and Path(path).exists():
            return path
        if not self._owns_cluster():
            own = self.state.config.get("onprem_kubeconfig_path")
            return own if own and Path(own).exists() else None
        if not path or self.state.config.get("cloud_provider") != "gcp":
            return None
        module_dir = Path("terraform/google_cloud/terragrunt/bi-platform/17-kubeconfig")
        if not (module_dir.parent / "root.hcl").exists():
            click.echo("  🔑 Kubeconfig missing — fetching it with gcloud...")
            self._kubeconfig_from_gcloud(path)
            return path if Path(path).exists() else None
        click.echo("  🔑 Kubeconfig missing — regenerating it from Terraform state...")
        original_dir = os.getcwd()
        os.chdir(module_dir)
        try:
            subprocess.run(
                ["terragrunt", "apply", "--non-interactive"],
                capture_output=True, text=True, timeout=900,
            )
        except Exception as e:  # noqa: BLE001
            click.echo(f"    ⚠️  Could not regenerate kubeconfig: {e}")
        finally:
            os.chdir(original_dir)
        if not Path(path).exists():
            self._kubeconfig_from_gcloud(path)
        return path if Path(path).exists() else None

    def _owns_cluster(self) -> bool:
        """False for a self-managed cluster: the user created it and keeps it after destroy."""
        return self.state.config.get("cloud_provider") != "self-managed"

    def _kubeconfig_from_gcloud(self, path: str) -> None:
        """Write a kubeconfig with gcloud when the Terragrunt files are gone (after phase 6)."""
        project = self.state.config.get("gcp_project_id")
        if not project or not shutil.which("gcloud"):
            return
        try:
            listed = subprocess.run(
                ["gcloud", "container", "clusters", "list", "--project", project,
                 "--filter", f"name={GKE_CLUSTER_NAME}", "--format", "value(location)"],
                capture_output=True, text=True, timeout=120,
            )
            location = listed.stdout.strip().splitlines()[0] if listed.stdout.strip() else ""
            if not location:
                return
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            subprocess.run(
                ["gcloud", "container", "clusters", "get-credentials", GKE_CLUSTER_NAME,
                 "--location", location, "--project", project],
                capture_output=True, text=True, timeout=120,
                env={**os.environ, "KUBECONFIG": str(Path(path).resolve())},
            )
            if Path(path).exists():
                click.echo(f"    ✅ Kubeconfig fetched with gcloud ({GKE_CLUSTER_NAME}, {location})")
        except Exception as e:  # noqa: BLE001
            click.echo(f"    ⚠️  Could not fetch kubeconfig with gcloud: {e}")

    def _destroy_kubernetes_resources(self) -> None:
        click.echo("🔧 Step 1: Destroying Kubernetes resources...")

        kubeconfig_path = self._ensure_kubeconfig()
        if not kubeconfig_path or not Path(kubeconfig_path).exists():
            click.echo("⚠️  Kubeconfig not found. Skipping Kubernetes resource destruction.")
            click.echo(f"  Expected path: {self.state.kubeconfig_path}")
            return

        os.environ["KUBECONFIG"] = kubeconfig_path

        try:
            if not self._owns_cluster():
                self._remove_platform_from_cluster()
                return
            self._destroy_data_services()
            self._destroy_infrastructure_services()
            self._delete_custom_namespaces()
            self._delete_pod_disruption_budgets()
            click.echo("✅ Kubernetes resources destroyed successfully")
        except Exception as e:
            click.echo(f"❌ Error destroying Kubernetes resources: {e}")
            click.echo("⚠️  You may need to manually clean up Kubernetes resources")

    def _remove_platform_from_cluster(self, timeout_s: int = 1500) -> None:
        """Self-managed cluster: remove everything fast2.dev installed and leave the cluster
        and the user's own workloads as they were before the install."""
        if self._clean_cluster(timeout_s):
            click.echo("✅ fast2.dev removed from the cluster")
        else:
            self.cloud_errors.append("platform namespaces are still terminating")

    def _clean_cluster(self, timeout_s: int) -> bool:
        """Uninstall every release and delete the platform namespaces, webhooks, CRDs and
        released volumes. False when namespaces are still terminating after timeout_s."""
        self._destroy_data_services()
        self._destroy_infrastructure_services()
        self._delete_pod_disruption_budgets()
        namespaces = self._present_custom_namespaces()
        for ns in namespaces:
            subprocess.run(["kubectl", "delete", "namespace", ns, "--wait=false"],
                           capture_output=True, text=True, timeout=60)
        if not self._wait_namespaces_gone(namespaces, timeout_s):
            return False
        self._delete_webhooks_for(set(self.CUSTOM_NAMESPACES))
        self._delete_crds()
        self._delete_released_volumes(set(self.CUSTOM_NAMESPACES))
        return True

    def _delete_pod_disruption_budgets(self) -> None:
        """Remove every PodDisruptionBudget before the cloud teardown deletes the
        node pool. A PDB that allows 0 disruptions (e.g. kube-system
        filestore-lock-release-controller-pdb) blocks GKE node drain, wedging
        DELETE_NODE_POOL for hours. The cluster is being destroyed, so dropping all
        PDBs is safe."""
        if not self._owns_cluster():
            return
        click.echo("  🛡️  Removing PodDisruptionBudgets (unblocks node-pool drain)...")
        try:
            result = subprocess.run(
                ["kubectl", "delete", "pdb", "--all", "--all-namespaces"],
                capture_output=True, text=True, timeout=120,
            )
            if result.returncode == 0:
                click.echo("    ✅ PodDisruptionBudgets removed")
            else:
                click.echo("    ⚠️  No PodDisruptionBudgets to remove (or already gone)")
        except subprocess.TimeoutExpired:
            click.echo("    ⚠️  Timeout removing PodDisruptionBudgets")
        except Exception as e:  # noqa: BLE001
            click.echo(f"    ⚠️  Could not remove PodDisruptionBudgets: {e}")

    def _destroy_data_services(self) -> None:
        """Destroy all data services in reverse deployment order."""
        click.echo("  📊 Destroying data services...")
        data_services = [
            "13.0_data_mcp_hub",
            "12.0_control_plane",
            "8.0_data_analysis",
            "7.0_data_governance",
            "6.0_data_modeling",
            "5.0_data_orchestration",
            "4.5_data_streaming",
            "4.0_data_replication",
            "3.0_data_cicd_workflows",
            "2.5_services_logs",
            "2.0_object_storage_operator",
            "1.0_cicd_workload_runner",
        ]
        for service in data_services:
            if self.state.is_service_deployed("data_services", service):
                click.echo(f"    🗑️  Destroying {service}...")
                self._destroy_helm_release(service)

    def _destroy_infrastructure_services(self) -> None:
        """Destroy all infrastructure services in reverse deployment order."""
        click.echo("  🏗️  Destroying infrastructure services...")
        infra_services = [
            "10.0_cluster_pvc_autoscaller",
            "9.0_idp_sso_manager",
            "8.0_cluster_cleaner",
            "7.0_services_monitoring",
            "6.0_services_metrics",
            "5.0_stackgres_postgresql",
            "4.0_traefik_lb",
            "3.0_external_dns",
            "2.0_cert_manager",
            "1.0_secret_operator",
        ]
        for service in infra_services:
            if self.state.is_service_deployed("infrastructure_services", service):
                click.echo(f"    🗑️  Destroying {service}...")
                if service == "5.0_stackgres_postgresql":
                    self._delete_stackgres_clusters()
                self._destroy_helm_release(service)
                if service == "5.0_stackgres_postgresql":
                    self._clear_stackgres_finalizers()

    def _stackgres_clusters(self) -> list[tuple[str, str]]:
        result = subprocess.run(
            ["kubectl", "get", "sgclusters.stackgres.io", "-A", "-o",
             "jsonpath={range .items[*]}{.metadata.namespace} {.metadata.name}{\"\\n\"}{end}"],
            capture_output=True, text=True, timeout=60,
        )
        if result.returncode != 0:
            return []
        return [tuple(line.split()) for line in result.stdout.splitlines() if len(line.split()) == 2]

    def _delete_stackgres_clusters(self) -> None:
        """Delete SGClusters while the StackGres operator still runs, so it can release its finalizer."""
        try:
            for namespace, name in self._stackgres_clusters():
                subprocess.run(
                    ["kubectl", "delete", "sgclusters.stackgres.io", name, "-n", namespace,
                     "--wait=true", "--timeout=300s"],
                    capture_output=True, text=True, timeout=330,
                )
                click.echo(f"      ✅ SGCluster {namespace}/{name} deleted")
        except subprocess.TimeoutExpired:
            click.echo("      ⚠️  Timeout deleting SGClusters; finalizers will be cleared")

    def _clear_stackgres_finalizers(self) -> None:
        """Without the operator nothing removes stackgres.io finalizers; clear any left so namespaces can terminate."""
        for namespace, name in self._stackgres_clusters():
            subprocess.run(
                ["kubectl", "patch", "sgclusters.stackgres.io", name, "-n", namespace,
                 "--type=merge", "-p", '{"metadata":{"finalizers":null}}'],
                capture_output=True, text=True, timeout=60,
            )
            click.echo(f"      ✅ SGCluster {namespace}/{name} finalizer cleared")

    def _destroy_helm_release(self, service_name: str) -> None:
        """Uninstall every Helm release in the service's namespace."""
        try:
            service_config = None
            namespace = "default"

            infra_config_path = "cli/config/infrastructure_services_config.json"
            if Path(infra_config_path).exists():
                with open(infra_config_path, "r") as f:
                    infra_config = json.load(f)
                    if service_name in infra_config.get("infrastructure_services", {}):
                        service_config = infra_config["infrastructure_services"][service_name]
                        namespace = service_config.get("namespace", "default")

            if not service_config:
                data_config_path = "cli/config/data_services_config.json"
                if Path(data_config_path).exists():
                    with open(data_config_path, "r") as f:
                        data_config = json.load(f)
                        if service_name in data_config.get("data_services", {}):
                            service_config = data_config["data_services"][service_name]
                            namespace = service_config.get("namespace", "default")

            result = subprocess.run(
                ["helm", "list", "--namespace", namespace, "--output", "json"],
                capture_output=True, text=True, timeout=60,
            )
            if result.returncode != 0:
                click.echo(f"      ⚠️  No Helm releases found in namespace {namespace}")
                return

            try:
                releases = json.loads(result.stdout)
            except json.JSONDecodeError:
                click.echo(f"      ⚠️  Error parsing Helm releases for namespace {namespace}")
                return

            if not releases:
                click.echo(f"      ⚠️  No Helm releases found in namespace {namespace}")
                return

            for release in releases:
                release_name = release.get("name", "")
                if not release_name:
                    continue
                uninstall_result = subprocess.run(
                    ["helm", "uninstall", release_name, "--namespace", namespace],
                    capture_output=True, text=True, timeout=300,
                )
                if uninstall_result.returncode == 0:
                    click.echo(f"      ✅ {service_name} - {release_name} destroyed (namespace: {namespace})")
                else:
                    click.echo(f"      ⚠️  {service_name} - {release_name} not found or already destroyed (namespace: {namespace})")
        except subprocess.TimeoutExpired:
            click.echo(f"      ⚠️  Timeout destroying {service_name}")
        except Exception as e:
            click.echo(f"      ❌ Error destroying {service_name}: {e}")

    def _delete_custom_namespaces(self) -> None:
        """Delete custom namespaces created during deployment."""
        click.echo("  🗂️  Cleaning up custom namespaces...")
        custom_namespaces = self.CUSTOM_NAMESPACES
        for namespace in custom_namespaces:
            try:
                result = subprocess.run(
                    ["kubectl", "delete", "namespace", namespace],
                    capture_output=True, text=True, timeout=60,
                )
                if result.returncode == 0:
                    click.echo(f"    ✅ Namespace {namespace} deleted")
                else:
                    click.echo(f"    ⚠️  Namespace {namespace} not found or already deleted")
            except subprocess.TimeoutExpired:
                click.echo(f"    ⚠️  Timeout deleting namespace {namespace}")
            except Exception as e:
                click.echo(f"    ❌ Error deleting namespace {namespace}: {e}")

    # ------------------------------------------------------------------ reset services

    # API groups of the CRDs our phase 4/5 charts install. Deleted on reset so the next
    # run installs them fresh (stale CRDs keep old webhooks/conversion settings).
    RESET_CRD_GROUPS = (
        "cert-manager.io", "acme.cert-manager.io", "external-secrets.io",
        "generators.external-secrets.io", "traefik.io", "traefik.containo.us",
        "stackgres.io", "actions.summerwind.dev", "monitoring.coreos.com",
        "elasticsearch.k8s.elastic.co", "kibana.k8s.elastic.co", "eck.k8s.elastic.co",
        "agent.k8s.elastic.co", "apm.k8s.elastic.co", "beat.k8s.elastic.co",
        "enterprisesearch.k8s.elastic.co", "logstash.k8s.elastic.co",
        "maps.k8s.elastic.co", "autoscaling.k8s.elastic.co", "stackconfigpolicy.k8s.elastic.co",
        "externaldns.k8s.io",
    )

    def reset_services(self, timeout_s: int = 1500) -> bool:
        """Remove everything phases 2-6 put on the cluster and reset their state.

        Phase 1 (cloud infrastructure, the cluster itself) and the wizard answers stay.
        Returns False when the cluster could not be cleaned."""
        click.echo("\n♻️  RESET SERVICES (phases 2-6)")
        click.echo("=" * 50)
        kubeconfig = self._ensure_kubeconfig()
        if not kubeconfig:
            click.echo(f"❌ Kubeconfig not found ({self.state.kubeconfig_path}); nothing reset.")
            return False
        os.environ["KUBECONFIG"] = kubeconfig

        if not self._clean_cluster(timeout_s):
            return False

        for flag in ("secrets_generated", "repositories_configured", "infra_services_deployed",
                     "data_services_deployed", "deployment_finalized"):
            setattr(self.state, flag, False)
        self.state.deployed_services = {"infrastructure_services": {}, "data_services": {}}
        self.state.save_state(self.state_file)
        click.echo("✅ Cluster services removed; state reset to 'Phase 1 done'.")
        click.echo("💡 Run 'f2dev install' to deploy phases 2-6 again.")
        return True

    def _present_custom_namespaces(self) -> list[str]:
        res = subprocess.run(["kubectl", "get", "ns", "-o", "jsonpath={.items[*].metadata.name}"],
                             capture_output=True, text=True, timeout=60)
        present = set(res.stdout.split())
        return [ns for ns in self.CUSTOM_NAMESPACES if ns in present]

    def _wait_namespaces_gone(self, namespaces: list[str], timeout_s: int) -> bool:
        import time
        deadline = time.time() + timeout_s
        stripped = False
        while True:
            left = [ns for ns in namespaces if ns in self._present_custom_namespaces()]
            if not left:
                click.echo("  ✅ All namespaces deleted")
                return True
            # After 5 minutes, objects whose controller is already gone keep their
            # finalizers forever; remove them so the namespace can finish deleting.
            if not stripped and time.time() > deadline - timeout_s + 300:
                for ns in left:
                    self._strip_finalizers(ns)
                stripped = True
            if time.time() > deadline:
                click.echo(f"  ❌ Namespaces still terminating after {timeout_s // 60} min: {', '.join(left)}")
                return False
            click.echo(f"  ⏳ Waiting for {len(left)} namespace(s) to finish deleting: {', '.join(left)}")
            time.sleep(20)

    @staticmethod
    def _strip_finalizers(ns: str) -> None:
        res = subprocess.run(["kubectl", "api-resources", "--verbs=list", "--namespaced", "-o", "name"],
                             capture_output=True, text=True, timeout=120)
        kinds = ",".join(k for k in res.stdout.split() if k not in ("events", "events.events.k8s.io"))
        res = subprocess.run(["kubectl", "get", kinds, "-n", ns, "-o", "json", "--ignore-not-found"],
                             capture_output=True, text=True, timeout=300)
        try:
            items = json.loads(res.stdout or "{}").get("items", [])
        except json.JSONDecodeError:
            items = []
        for item in items:
            if item.get("metadata", {}).get("finalizers"):
                ref = f"{item['kind'].lower()}.{item['apiVersion'].split('/')[0]}" if "/" in item["apiVersion"] else item["kind"].lower()
                subprocess.run(["kubectl", "patch", ref, item["metadata"]["name"], "-n", ns, "--type=merge",
                                "-p", '{"metadata":{"finalizers":null}}'],
                               capture_output=True, text=True, timeout=60)
                click.echo(f"    🔓 Removed finalizers from {ns}/{item['kind']}/{item['metadata']['name']}")

    @staticmethod
    def _delete_webhooks_for(namespaces: set[str]) -> None:
        for kind in ("validatingwebhookconfigurations", "mutatingwebhookconfigurations"):
            res = subprocess.run(["kubectl", "get", kind, "-o", "json"], capture_output=True, text=True, timeout=60)
            try:
                items = json.loads(res.stdout or "{}").get("items", [])
            except json.JSONDecodeError:
                continue
            for item in items:
                svc_ns = {((w.get("clientConfig") or {}).get("service") or {}).get("namespace")
                          for w in item.get("webhooks") or []}
                if svc_ns & namespaces:
                    subprocess.run(["kubectl", "delete", kind, item["metadata"]["name"]],
                                   capture_output=True, text=True, timeout=60)
                    click.echo(f"  🧹 Deleted {kind[:-1]} {item['metadata']['name']}")

    @staticmethod
    def _delete_released_volumes(namespaces: set[str]) -> None:
        """Volumes with reclaim policy Retain outlive their namespace and keep a cloud disk.

        A fresh deploy would not reuse them (new claims get new volumes), so remove the
        volume and its GCE persistent disk."""
        res = subprocess.run(["kubectl", "get", "pv", "-o", "json"], capture_output=True, text=True, timeout=60)
        try:
            pvs = json.loads(res.stdout or "{}").get("items", [])
        except json.JSONDecodeError:
            return
        for pv in pvs:
            spec, name = pv.get("spec") or {}, pv["metadata"]["name"]
            if (pv.get("status") or {}).get("phase") != "Released":
                continue
            if (spec.get("claimRef") or {}).get("namespace") not in namespaces:
                continue
            subprocess.run(["kubectl", "delete", "pv", name, "--wait=false"],
                           capture_output=True, text=True, timeout=60)
            handle = (spec.get("csi") or {}).get("volumeHandle", "")
            parts = handle.split("/")
            if (spec.get("csi") or {}).get("driver") == "pd.csi.storage.gke.io" and len(parts) == 6:
                _, project, scope, location, _, disk = parts
                flag = "--region" if scope == "regions" else "--zone"
                d = subprocess.run(["gcloud", "compute", "disks", "delete", disk, f"--project={project}",
                                    f"{flag}={location}", "--quiet"], capture_output=True, text=True, timeout=300)
                status = "and its disk" if d.returncode == 0 else f"(disk not deleted: {d.stderr.strip()[-150:]})"
                click.echo(f"  🧹 Deleted volume {name} {status}")
            else:
                click.echo(f"  🧹 Deleted volume {name}")

    def _delete_crds(self) -> None:
        res = subprocess.run(["kubectl", "get", "crd", "-o", "jsonpath={.items[*].metadata.name}"],
                             capture_output=True, text=True, timeout=60)
        crds = [c for c in res.stdout.split() if any(c.endswith("." + g) for g in self.RESET_CRD_GROUPS)]
        if crds:
            subprocess.run(["kubectl", "delete", "crd", *crds, "--timeout=300s"],
                           capture_output=True, text=True, timeout=360)
            click.echo(f"  🧹 Deleted {len(crds)} CRDs")

    # ------------------------------------------------------------------ cloud

    def _destroy_cloud_infrastructure(self) -> None:
        click.echo("☁️  Step 2: Destroying cloud infrastructure...")
        cloud_provider = self.state.config.get("cloud_provider")
        if not cloud_provider:
            click.echo("⚠️  No cloud provider configured. Skipping infrastructure destruction.")
            return
        if not self._owns_cluster():
            click.echo("  ℹ️  Self-managed cluster: it was not created by fast2.dev and keeps running.")
            return
        try:
            if cloud_provider == "gcp":
                self._destroy_gcp_infrastructure()
            elif cloud_provider == "aws":
                self._destroy_aws_infrastructure()
            elif cloud_provider == "azure":
                self._destroy_azure_infrastructure()
            else:
                click.echo(f"⚠️  Unsupported cloud provider: {cloud_provider}")
        except Exception as e:
            click.echo(f"❌ Error destroying cloud infrastructure: {e}")
            click.echo("⚠️  You may need to manually destroy infrastructure resources")

    def _destroy_gcp_infrastructure(self) -> None:
        click.echo("  🗑️  Destroying GCP infrastructure...")
        terraform_dir = "terraform/google_cloud/terragrunt/bi-platform"
        if not Path(terraform_dir).exists():
            click.echo(f"    ⚠️  Terraform directory not found: {terraform_dir}")
            return
        original_dir = os.getcwd()
        os.chdir(terraform_dir)
        try:
            click.echo("    🔧 Running 'terragrunt destroy --all --non-interactive'...")
            result = _terragrunt_destroy_all()
            if result.returncode == 0:
                click.echo("    ✅ GCP infrastructure destroyed successfully")
            else:
                click.echo(f"    ❌ Error destroying GCP infrastructure: {result.stderr}")
                tail = (result.stderr or "").strip().splitlines()
                self.cloud_errors.append("GCP terragrunt destroy: " + (tail[-1] if tail else "see log"))
        except subprocess.TimeoutExpired:
            click.echo("    ⚠️  Timeout destroying GCP infrastructure")
            self.cloud_errors.append("GCP terragrunt destroy timed out")
        except Exception as e:
            click.echo(f"    ❌ Error destroying GCP infrastructure: {e}")
        finally:
            os.chdir(original_dir)

    def _destroy_aws_infrastructure(self) -> None:
        click.echo("  🗑️  Destroying AWS infrastructure...")
        terraform_dir = "terraform/aws_cloud/terragrunt/bi-platform"
        if not Path(terraform_dir).exists():
            click.echo(f"    ⚠️  Terraform directory not found: {terraform_dir}")
            return
        original_dir = os.getcwd()
        os.chdir(terraform_dir)
        try:
            click.echo("    🔧 Running 'terragrunt destroy --all --non-interactive'...")
            result = _terragrunt_destroy_all()
            if result.returncode == 0:
                click.echo("    ✅ AWS infrastructure destroyed successfully")
            else:
                click.echo(f"    ❌ Error destroying AWS infrastructure: {result.stderr}")
        except subprocess.TimeoutExpired:
            click.echo("    ⚠️  Timeout destroying AWS infrastructure")
        except Exception as e:
            click.echo(f"    ❌ Error destroying AWS infrastructure: {e}")
        finally:
            os.chdir(original_dir)

    def _destroy_azure_infrastructure(self) -> None:
        click.echo("  🗑️  Destroying Azure infrastructure...")
        click.echo("    ⚠️  Azure infrastructure destruction not implemented yet")

    # ------------------------------------------------------------------ state

    def _cleanup_state(self) -> None:
        click.echo("🧹 Step 3: Cleaning up state and configuration...")
        if self.cloud_errors:
            click.echo("  ⚠️  Destroy is incomplete: the state file is kept so destroy can be run again")
            return
        try:
            if Path(self.state_file).exists():
                os.remove(self.state_file)
                click.echo("  ✅ State file deleted")

            kubeconfig_path = self.state.kubeconfig_path
            if self._owns_cluster() and kubeconfig_path and Path(kubeconfig_path).exists():
                os.remove(kubeconfig_path)
                click.echo("  ✅ Kubeconfig file deleted")

            self._cleanup_temp_files()
            click.echo("  ✅ Cleanup completed")
        except Exception as e:
            click.echo(f"  ❌ Error during cleanup: {e}")

    def _cleanup_temp_files(self) -> None:
        """Remove .terraform.lock.hcl and any .terraform/ without customer state."""
        temp_files = [".terraform.lock.hcl"]
        for temp_file in temp_files:
            if Path(temp_file).exists():
                try:
                    if Path(temp_file).is_dir():
                        shutil.rmtree(temp_file)
                    else:
                        os.remove(temp_file)
                except Exception:
                    pass

        customer = self.state.config.get("customer", "") if self.state and self.state.config else ""
        if Path(".terraform").exists():
            if customer:
                customer_state_dir = Path(".terraform") / customer
                if customer_state_dir.exists():
                    click.echo(f"  ℹ️  Preserving .terraform directory with state files for customer: {customer}")
                else:
                    try:
                        shutil.rmtree(".terraform")
                        click.echo("  ✅ Removed .terraform directory without state files")
                    except Exception:
                        pass
            else:
                click.echo("  ℹ️  Preserving .terraform directory (no customer info available)")


def cleanup_local_environment() -> None:
    """Clean up local temporary deployment files (state files, logs, etc.)."""
    click.echo("🧹 Cleaning up local temporary deployment files...")

    cleanup_paths = [
        "cli/state/",
        "local_environment/",
        "deployment_*.log",
        "*.tmp",
        "temp_*",
        "*.tfstate.backup",
    ]

    cleaned_count = 0
    for path_pattern in cleanup_paths:
        try:
            if path_pattern.endswith("/"):
                dir_path = Path(path_pattern)
                if dir_path.exists() and dir_path.is_dir():
                    shutil.rmtree(dir_path)
                    click.echo(f"  🗑️  Removed directory: {path_pattern}")
                    cleaned_count += 1
            else:
                for file_path in glob.glob(path_pattern):
                    if os.path.exists(file_path):
                        if not any(important in file_path for important in
                                   ["values.yaml", "template", "README", "deployment_configuration"]):
                            os.remove(file_path)
                            click.echo(f"  🗑️  Removed file: {file_path}")
                            cleaned_count += 1
        except Exception as e:
            click.echo(f"  ⚠️  Could not remove {path_pattern}: {e}")

    if cleaned_count == 0:
        click.echo("  ℹ️  No temporary deployment files found to clean up")
    else:
        click.echo(f"  ✅ Cleaned up {cleaned_count} temporary items")
