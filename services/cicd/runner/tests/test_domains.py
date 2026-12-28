import json

import pytest

from fast2dev_ci.publish import ensure_domains, manifest_domains


def _manifest(tmp_path, nodes, sources=None):
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps({"nodes": nodes, "sources": sources or {}}))
    return path


def test_manifest_domains_reads_meta_and_config_meta(tmp_path):
    path = _manifest(
        tmp_path,
        {
            "model.p.a": {"meta": {"domain": "community"}},
            "model.p.b": {"config": {"meta": {"domain": "mobility"}}},
            "model.p.c": {"meta": {"domain": " community "}},
            "model.p.d": {"meta": {}},
        },
        {"source.p.s": {"meta": {"domain": "product"}}},
    )
    assert manifest_domains(path) == ["community", "mobility", "product"]


class FakeGraph:
    def __init__(self, existing):
        self.existing = set(existing)
        self.emitted = []

    def exists(self, urn):
        return urn in self.existing

    def emit(self, mcp):
        self.emitted.append(mcp)


def test_ensure_domains_creates_only_missing(tmp_path):
    pytest.importorskip("datahub")
    path = _manifest(tmp_path, {"model.p.a": {"meta": {"domain": "community"}},
                                "model.p.b": {"meta": {"domain": "mobility"}}})
    graph = FakeGraph({"urn:li:domain:mobility"})
    assert ensure_domains(path, graph) == ["community"]
    assert [m.entityUrn for m in graph.emitted] == ["urn:li:domain:community"]
    assert graph.emitted[0].aspect.name == "community"


def test_ensure_domains_no_domains_skips_datahub(tmp_path):
    path = _manifest(tmp_path, {"model.p.a": {"meta": {}}})
    assert ensure_domains(path, graph=object()) == []
