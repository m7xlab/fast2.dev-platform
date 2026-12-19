"""external-dns ownership records: prefixed names and the migration plan."""
from utils.dns_ownership import (
    Record, new_txt_name, old_txt_target, ownership_value, plan_ownership_records,
)

OWNER = "external-dns"
ZONE = "data-dev.example.com"


def owned(host, record_type="a", resource="ingress/ns/app"):
    return Record(f"{record_type}-{host}", "TXT", f'"{ownership_value(OWNER, resource)}"')


def test_prefixed_name_keeps_the_apex_inside_the_zone():
    assert new_txt_name(ZONE, "A") == "extdns-a.data-dev.example.com"
    assert new_txt_name(f"airflow.{ZONE}", "CNAME") == "extdns-cname.airflow.data-dev.example.com"


def test_old_name_is_parsed_back_to_host_and_type():
    assert old_txt_target(f"a-airflow.{ZONE}.") == (f"airflow.{ZONE}", "a")
    assert old_txt_target(f"cname-bi.{ZONE}") == (f"bi.{ZONE}", "cname")
    assert old_txt_target(f"s745873._domainkey.{ZONE}") is None
    assert old_txt_target(f"extdns-a.airflow.{ZONE}") is None


def test_owned_records_are_copied_to_the_new_name():
    records = [Record(f"airflow.{ZONE}", "A", "1.2.3.4"), owned(f"airflow.{ZONE}", resource="ingress/airflow/web")]
    plan = plan_ownership_records(records, {}, OWNER)
    assert plan == [Record(f"extdns-a.airflow.{ZONE}", "TXT", ownership_value(OWNER, "ingress/airflow/web"))]


def test_unowned_apex_asked_for_by_an_ingress_is_adopted():
    records = [Record(f"{ZONE}.", "A", "1.2.3.4"), Record(f"{ZONE}.", "NS", "ns1.")]
    plan = plan_ownership_records(records, {ZONE: "ingress/console/console"}, OWNER, apex=ZONE)
    assert plan == [Record(f"extdns-a.{ZONE}", "TXT", ownership_value(OWNER, "ingress/console/console"))]


def test_unowned_records_below_the_apex_are_not_adopted():
    records = [Record(f"www.{ZONE}", "CNAME", "cdn.example.net."), Record(f"api.{ZONE}", "A", "9.9.9.9")]
    wanted = {f"www.{ZONE}": "ingress/web/web", f"api.{ZONE}": "ingress/api/api"}
    assert plan_ownership_records(records, wanted, OWNER, apex=ZONE) == []


def test_records_of_other_owners_and_unrequested_records_are_left_alone():
    records = [
        Record(f"bi.{ZONE}", "A", "1.2.3.4"),
        Record(f"a-bi.{ZONE}", "TXT", ownership_value("someone-else", "ingress/x/y")),
        Record(f"mail.{ZONE}", "A", "5.6.7.8"),
        Record(f"link.{ZONE}", "CNAME", "track.example.net."),
    ]
    assert plan_ownership_records(records, {f"bi.{ZONE}": "ingress/bi/bi"}, OWNER, apex=f"bi.{ZONE}") == []


def test_existing_new_records_are_not_created_twice():
    records = [
        Record(f"airflow.{ZONE}", "A", "1.2.3.4"),
        owned(f"airflow.{ZONE}"),
        Record(f"extdns-a.airflow.{ZONE}.", "TXT", ownership_value(OWNER, "ingress/ns/app")),
    ]
    assert plan_ownership_records(records, {f"airflow.{ZONE}": "ingress/ns/app"}, OWNER, apex=ZONE) == []


def test_records_outside_the_domain_filters_are_left_alone():
    records = [
        Record("other.example.com", "A", "1.2.3.4"),
        owned("other.example.com"),
        Record(f"airflow.{ZONE}", "A", "1.2.3.4"),
        owned(f"airflow.{ZONE}"),
    ]
    plan = plan_ownership_records(records, {"other.example.com": "ingress/x/y"}, OWNER, [ZONE])
    assert [r.name for r in plan] == [f"extdns-a.airflow.{ZONE}"]


def test_cloud_dns_zone_is_matched_on_a_label_boundary(monkeypatch):
    from utils import dns_ownership

    zones = [{"name": "wrong", "dnsName": "ta.example.com."}, {"name": "parent", "dnsName": "example.com."}]
    monkeypatch.setattr(dns_ownership.GoogleCloudDns, "_gcloud", lambda self, args: zones)
    dns = dns_ownership.GoogleCloudDns("project", "data.example.com")
    assert (dns.zone, dns.apex) == ("parent", "example.com")


def test_cloud_dns_create_keeps_the_commas_in_one_txt_value(monkeypatch):
    from utils import dns_ownership

    calls = []
    monkeypatch.setattr(dns_ownership.GoogleCloudDns, "_gcloud", lambda self, args: calls.append(args) or [])
    dns = dns_ownership.GoogleCloudDns.__new__(dns_ownership.GoogleCloudDns)
    dns.zone = "zone"
    value = ownership_value(OWNER, "ingress/ns/app")
    dns.create_txt(Record(f"extdns-a.airflow.{ZONE}", "TXT", value))
    assert f'--rrdatas=^~^"{value}"' in calls[0]
    assert "~" not in value


def test_cloud_dns_create_rejects_a_value_with_the_delimiter(monkeypatch):
    import pytest
    from utils import dns_ownership

    monkeypatch.setattr(dns_ownership.GoogleCloudDns, "_gcloud", lambda self, args: pytest.fail("gcloud called"))
    dns = dns_ownership.GoogleCloudDns.__new__(dns_ownership.GoogleCloudDns)
    dns.zone = "zone"
    with pytest.raises(ValueError, match="contains '~'"):
        dns.create_txt(Record(f"extdns-a.x.{ZONE}", "TXT", ownership_value("prod~eu", "ingress/ns/app")))
