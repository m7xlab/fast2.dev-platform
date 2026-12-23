#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Tests for the platform environment (production / development) sizing.

Run with::

    cd platform
    python -m unittest discover -s tests -v
"""

from __future__ import annotations

import importlib.util
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import yaml
from jinja2 import Environment, FileSystemLoader, select_autoescape

from cli import wizard
from cli.config import load_config_from_file
from utils.environment_profiles import (
    DEVELOPMENT,
    ENVIRONMENTS,
    PRODUCTION,
    load_profiles,
    resolve_environment,
    service_size,
)

CHARTS = Path(__file__).resolve().parent.parent / "charts"


DEPLOYERS = CHARTS.parent / "deployers" / "services"
HELM_ESCAPED_TEMPLATES = {
    "infra_services_charts/cert_manager/template_values.yaml": ("infra_services/2.0_cert_manager.py", "CertManager"),
    "infra_services_charts/traefik_lb/template_values.yaml": ("infra_services/4.0_traefik_lb.py", "TraefikIngress"),
}


def deployer_class(module_file: str, class_name: str):
    spec = importlib.util.spec_from_file_location(Path(module_file).stem, DEPLOYERS / module_file)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return getattr(module, class_name)


def render(template: str, service: str, environment: str, **context) -> str:
    path = CHARTS / template
    env = Environment(autoescape=select_autoescape(enabled_extensions=("html", "htm", "xml"), default_for_string=False, default=False), loader=FileSystemLoader(str(path.parent)))
    source = path.read_text()
    if template in HELM_ESCAPED_TEMPLATES:
        source = deployer_class(*HELM_ESCAPED_TEMPLATES[template])._escape_helm_template_syntax(source)
    return env.from_string(source).render(
        {"size": service_size(service, environment), "platform_environment": environment, **context}
    )


def render_yaml(template: str, service: str, environment: str, **context):
    return yaml.safe_load(render(template, service, environment, **context))


class ResolveEnvironmentTests(unittest.TestCase):
    def test_explicit_value_is_normalised(self):
        self.assertEqual(resolve_environment("Development"), DEVELOPMENT)
        self.assertEqual(resolve_environment(" production "), PRODUCTION)

    def test_unknown_value_is_rejected(self):
        with self.assertRaises(ValueError):
            resolve_environment("staging")

    def test_missing_value_keeps_the_sizing_of_older_deployments(self):
        self.assertEqual(resolve_environment(None, "gcp"), PRODUCTION)
        self.assertEqual(resolve_environment("", "aws"), PRODUCTION)
        self.assertEqual(resolve_environment(None, "self-managed"), DEVELOPMENT)


class ProfileFileTests(unittest.TestCase):
    def test_every_service_defines_both_environments_with_the_same_keys(self):
        for service, block in load_profiles().items():
            self.assertEqual(set(block), set(ENVIRONMENTS), service)
            self.assertEqual(set(block[PRODUCTION]), set(block[DEVELOPMENT]), service)

    def test_unknown_service_has_no_sizing(self):
        self.assertEqual(service_size("does_not_exist", PRODUCTION), {})


class ConfigFileTests(unittest.TestCase):
    def _load(self, basic: dict) -> dict:
        with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as f:
            yaml.safe_dump({"basic": {"customer": "acme", **basic}}, f)
        return load_config_from_file(f.name)

    def test_environment_is_read_from_the_basic_section(self):
        self.assertEqual(self._load({"environment": "development"})["platform_environment"], DEVELOPMENT)

    def test_environment_is_optional(self):
        self.assertNotIn("platform_environment", self._load({}))

    def test_invalid_environment_is_rejected(self):
        with self.assertRaises(ValueError):
            self._load({"environment": "staging"})


class WizardTests(unittest.TestCase):
    def test_simple_input_maps_the_choice_to_the_environment_name(self):
        label = next(k for k, v in wizard.PLATFORM_ENVIRONMENT_CHOICES.items() if v == DEVELOPMENT)
        with mock.patch.object(wizard, "safe_select", return_value=label):
            self.assertEqual(wizard.collect_platform_environment(use_simple_input=True), DEVELOPMENT)


class ChartSizingTests(unittest.TestCase):
    def _sgcluster(self, environment: str) -> dict:
        doc = render_yaml(
            "infra_services_charts/stackgres_postgres_db/template_values_extra.yaml",
            "stackgres_postgresql", environment, cloud_provider="gcp",
        )
        return next(m for m in doc["manifests"] if m["kind"] == "SGCluster")["spec"]

    def test_lightdash_does_not_scale_out_in_development(self):
        path = "data_services_charts/data_analysis/lightdash/template_values.yaml"
        dev = render_yaml(path, "data_analysis", DEVELOPMENT)["autoscaling"]
        prod = render_yaml(path, "data_analysis", PRODUCTION)["autoscaling"]
        self.assertEqual((dev["maxReplicas"], prod["maxReplicas"]), (1, 3))

    def test_postgres_is_a_single_instance_in_development(self):
        spec = self._sgcluster(DEVELOPMENT)
        self.assertEqual(spec["instances"], 1)
        self.assertEqual(spec["sgInstanceProfile"], "size-development")
        self.assertNotIn("replication", spec)

    def test_postgres_is_highly_available_in_production(self):
        spec = self._sgcluster(PRODUCTION)
        self.assertEqual(spec["instances"], 3)
        self.assertEqual(spec["sgInstanceProfile"], "size-production-small")
        self.assertEqual(spec["replication"], {"mode": "sync", "role": "ha"})

    def test_object_storage_is_standalone_in_development(self):
        template = "data_services_charts/object_storage_operator/template_values.yaml"
        dev = render_yaml(template, "object_storage", DEVELOPMENT)
        prod = render_yaml(template, "object_storage", PRODUCTION)
        self.assertEqual((dev["replicaCount"], dev["drivesPerNode"]), (1, 1))
        self.assertTrue(dev["mode"]["standalone"]["enabled"])
        self.assertFalse(dev["mode"]["distributed"]["enabled"])
        self.assertEqual((prod["replicaCount"], prod["drivesPerNode"]), (4, 4))
        self.assertFalse(prod["mode"]["standalone"]["enabled"])
        self.assertTrue(prod["mode"]["distributed"]["enabled"])

    def test_opensearch_has_three_nodes_only_in_production(self):
        template = "data_services_charts/data_governance/template_opensearch_values.yaml"
        dev = render_yaml(template, "data_governance", DEVELOPMENT, opensearch_version="3.10.0")
        prod = render_yaml(template, "data_governance", PRODUCTION, opensearch_version="3.10.0")
        self.assertEqual((dev["singleNode"], dev["replicas"]), (True, 1))
        self.assertEqual((prod["singleNode"], prod["replicas"]), (False, 3))
        self.assertIn("-Xmx1g", dev["opensearchJavaOpts"])
        self.assertIn("-Xmx4g", prod["opensearchJavaOpts"])
        self.assertEqual(dev["resources"]["requests"]["memory"], "2Gi")
        self.assertEqual(prod["resources"]["requests"]["memory"], "4Gi")

    def test_airflow_runs_single_scheduler_and_fewer_workers_in_development(self):
        path = "data_services_charts/data_orchestration/template_values.yaml"
        dev = render_yaml(path, "data_orchestration", DEVELOPMENT, data_orchestration_app_version="3.0.0", data_orchestration_image_tag="v3.0.0-1.0.0")
        prod = render_yaml(path, "data_orchestration", PRODUCTION, data_orchestration_app_version="3.0.0", data_orchestration_image_tag="v3.0.0-1.0.0")
        self.assertEqual((dev["scheduler"]["replicas"], dev["triggerer"]["replicas"]), (1, 1))
        self.assertEqual((prod["scheduler"]["replicas"], prod["triggerer"]["replicas"]), (2, 2))
        self.assertEqual(dev["workers"]["hpa"]["maxReplicaCount"], 1)
        self.assertEqual(prod["workers"]["hpa"]["maxReplicaCount"], 6)

    def test_single_replica_services_have_no_disruption_budget_blocking_node_removal(self):
        template = "infra_services_charts/pvc_autoscaller/template_values.yaml"
        dev = render_yaml(template, "pvc_autoscaler", DEVELOPMENT)["controller"]
        prod = render_yaml(template, "pvc_autoscaler", PRODUCTION)["controller"]
        self.assertFalse(dev["podDisruptionBudget"]["enabled"])
        self.assertTrue(prod["podDisruptionBudget"]["enabled"])

    def test_replica_counts_follow_the_environment(self):
        cases = [
            ("infra_services_charts/cert_manager/template_values.yaml", "cert_manager", ("replicaCount",), 1, 3),
            ("infra_services_charts/traefik_lb/template_values.yaml", "traefik_lb", ("deployment", "replicas"), 1, 3),
            ("infra_services_charts/pvc_autoscaller/template_values.yaml", "pvc_autoscaler", ("controller", "replicas"), 1, 2),
            ("data_services_charts/data_streaming/template_values.yaml", "data_streaming", ("worker", "replicas"), 1, 2),
        ]
        for template, service, keys, dev_expected, prod_expected in cases:
            for environment, expected in ((DEVELOPMENT, dev_expected), (PRODUCTION, prod_expected)):
                context = {"cloud_provider": "gcp", **service_size(service, environment)}
                value = render_yaml(template, service, environment, **context)
                for key in keys:
                    value = value[key]
                self.assertEqual(value, expected, f"{template} {environment}")


if __name__ == "__main__":
    unittest.main()
