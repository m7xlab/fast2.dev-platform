"""CPU quota check stops a fresh 12-CPU project before services fail to schedule."""
from cli.gcp_quota import MIN_PLATFORM_CPUS, cpu_limits, cpu_quota_shortfall, quota_message


def _desc(metric, limit):
    return {"quotas": [{"metric": "OTHER", "limit": 1000}, {"metric": metric, "limit": float(limit)}]}


def test_new_project_quota_is_short():
    limits = cpu_limits(_desc("CPUS_ALL_REGIONS", 12), _desc("CPUS", 24))
    assert limits == {"all_regions": 12, "region": 24}
    assert cpu_quota_shortfall(limits) == {"all_regions": 12}


def test_raised_quota_passes():
    assert cpu_quota_shortfall(cpu_limits(_desc("CPUS_ALL_REGIONS", 48), _desc("CPUS", 48))) == {}


def test_missing_metric_is_not_reported():
    assert cpu_quota_shortfall(cpu_limits({}, {})) == {}


def test_message_names_project_and_link():
    msg = quota_message("demo-x", {"all_regions": 12})
    assert "demo-x" in msg and f"{MIN_PLATFORM_CPUS} CPUs" in msg and "iam-admin/quotas?project=demo-x" in msg
