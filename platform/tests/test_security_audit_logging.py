"""Security audit logs: Keycloak sign-ins reach Loki, keep the client IP and are kept longer."""
from pathlib import Path

import jinja2
import yaml

from utils.environment_profiles import ENVIRONMENTS, service_size

CHARTS = Path(__file__).resolve().parents[1] / "charts" / "infra_services_charts"


def _render(path, **ctx):
    return jinja2.Environment(undefined=jinja2.ChainableUndefined, autoescape=True).from_string(path.read_text()).render(**ctx)


def test_every_profile_keeps_audit_logs_for_90_days():
    for env in ENVIRONMENTS:
        assert service_size("services_logs", env)["audit_retention"] == "2160h"


def test_loki_keeps_audit_streams_longer_and_can_query_them():
    for env in ENVIRONMENTS:
        size = service_size("services_logs", env)
        limits = yaml.safe_load(_render(CHARTS / "services_logs" / "template_loki_values.yaml", size=size))["loki"]["limits_config"]
        assert limits["retention_stream"] == [{"selector": '{audit=~".+"}', "priority": 1, "period": "2160h"}]
        assert limits["max_query_lookback"] == "2160h"


def test_alloy_tags_keycloak_events_and_access_logs():
    text = (CHARTS / "services_logs" / "template_alloy_values.yaml").read_text()
    assert '{namespace="sso-keycloak", container="keycloak"} |= "org.keycloak.events"' in text
    assert 'audit = "auth"' in text
    assert text.count('audit = "access"') == 2


def test_keycloak_logs_successful_events():
    assert "--spi-events-listener--jboss-logging--success-level=info" in (CHARTS / "idp_sso_manager" / "template_values.yaml").read_text()


def test_traefik_keeps_the_client_ip():
    text = (CHARTS / "traefik_lb" / "template_values.yaml").read_text()
    assert "  spec:\n    type: LoadBalancer\n    externalTrafficPolicy: Local\n" in text
