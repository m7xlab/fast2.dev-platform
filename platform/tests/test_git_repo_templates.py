import os
import re

import pytest
import yaml
from jinja2 import Environment, FileSystemLoader, select_autoescape

ROOT = os.path.join(os.path.dirname(__file__), "..", "utils", "templates", "git_repo_templates", "dbt_data_model")
PROVIDERS = ("github", "gitea", "gitlab", "bitbucket")
CI_FILES = {
    "github": ".github/workflows/argo-workflows.yml_template",
    "gitea": ".gitea/workflows/argo-workflows.yml_template",
    "gitlab": ".gitlab-ci.yml_template",
    "bitbucket": "bitbucket-pipelines.yml_template",
}


def _render(path: str, url_type: str) -> str:
    env = Environment(autoescape=select_autoescape(enabled_extensions=("html", "htm", "xml"), default_for_string=False, default=False), loader=FileSystemLoader(os.path.dirname(path)), trim_blocks=True, lstrip_blocks=True)
    return env.get_template(os.path.basename(path)).render(
        customer="acme",
        argo_server_url_type=url_type,
        ARGO_SERVER_URL="argo:2746",
        ARGO_CLI_VERSION="v4.1.7",
        ARGO_UI_URL="https://workflows.acme.example.com",
    )


def _ci(provider: str, url_type: str = "internal") -> str:
    return _render(os.path.join(ROOT, provider, CI_FILES[provider]), url_type)


@pytest.mark.parametrize("provider", PROVIDERS)
@pytest.mark.parametrize("url_type", ["internal", "external"])
def test_provider_files_render_to_valid_yaml(provider, url_type):
    base = os.path.join(ROOT, provider)
    for root, _, files in os.walk(base):
        for name in files:
            path = os.path.join(root, name)
            text = _render(path, url_type) if name.endswith("_template") else open(path).read()
            if re.search(r"\.ya?ml(_template)?$", name):
                assert yaml.safe_load(text), path


@pytest.mark.parametrize("provider", [p for p in PROVIDERS if p != "github"])
def test_every_provider_sends_the_same_argo_parameters_and_labels(provider):
    params = lambda text: set(re.findall(r'-p "([a-z_]+)=', text))
    labels = lambda text: set(re.findall(r"([a-z_-]+)=\$\{", re.search(r'LABELS="([^"]+)"', text).group(1)))
    github = _ci("github")
    other = _ci(provider)
    assert params(other) == params(github)
    assert labels(other) == labels(github)
    assert "${ARGO_UI_BASE}/workflows/${ARGO_NAMESPACE}/" in other


def test_repository_files_are_company_neutral():
    for root, _, files in os.walk(ROOT):
        for name in files:
            text = open(os.path.join(root, name), encoding="utf-8").read().lower()
            for word in ("bigquery",):
                assert word not in text, f"{word} in {os.path.join(root, name)}"
