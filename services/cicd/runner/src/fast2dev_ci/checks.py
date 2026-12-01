"""Static checks: yamllint, dbtf lint and dbt-bouncer."""
from __future__ import annotations

import json
import re
import subprocess
from collections import defaultdict
from pathlib import Path
from typing import Any

from . import warehouse
from .project import Project
from .util import CIError, bullet, error, info, ok, print_table, redact, run, section, skip, tooling_banner, warn

DEFAULT_YAMLLINT = "{extends: default, rules: {document-start: disable, line-length: disable, truthy: disable}}"
DEFAULT_BOUNCER = Path(__file__).parent / "defaults" / "dbt-bouncer.yml"
_SKIP_DIRS = {"dbt_packages", "target", "logs", ".git"}


def _project_files(project: Project, suffixes: tuple[str, ...]) -> list[str]:
    found: list[str] = []
    for path in project.path.rglob("*"):
        if not path.is_file() or path.suffix not in suffixes:
            continue
        rel = path.relative_to(project.path)
        if any(part in _SKIP_DIRS for part in rel.parts):
            continue
        found.append(str(rel))
    return sorted(found)


def _list_files(title: str, files: list[str]) -> None:
    info(f"{title}  ({len(files)})")
    for path in files:
        bullet(path)


_YAMLLINT_LINE = re.compile(
    r"^(?P<file>.+?):(?P<line>\d+):(?P<col>\d+):\s+\[(?P<level>\w+)\]\s+"
    r"(?P<msg>.*?)\s+\((?P<rule>[\w-]+)\)$"
)


def _rel_display(path: str, root: Path | None = None) -> str:
    text = path.strip()
    if text.startswith("./"):
        text = text[2:]
    if root:
        try:
            return str(Path(text).resolve().relative_to(root.resolve()))
        except ValueError:
            pass
    return text


def parse_yamllint(text: str, root: Path | None = None) -> list[dict[str, str]]:
    """Parse ``yamllint -f parsable`` lines into file/loc/level/rule/message rows."""
    findings: list[dict[str, str]] = []
    for raw in text.splitlines():
        line = re.sub(r"\x1b\[[0-9;]*m", "", raw).strip()
        if not line:
            continue
        match = _YAMLLINT_LINE.match(line)
        if not match:
            continue
        findings.append(
            {
                "file": _rel_display(match.group("file"), root),
                "loc": f"{match.group('line')}:{match.group('col')}",
                "level": match.group("level").lower(),
                "rule": match.group("rule"),
                "message": match.group("msg").strip(),
            }
        )
    return findings


def print_yaml_findings(findings: list[dict[str, str]]) -> None:
    if not findings:
        return
    info("findings")
    print_table(
        ("file", "loc", "level", "rule", "message"),
        [(f["file"], f["loc"], f["level"], f["rule"], f["message"]) for f in findings],
    )


def yaml_lint(project: Project) -> None:
    section(f"YAML lint  ·  {project.name}")
    config = project.path / "yamllint-config.yaml"
    args = ["-c", str(config)] if config.exists() else ["-d", DEFAULT_YAMLLINT]
    yamls = _project_files(project, (".yml", ".yaml"))
    _list_files("YAML files", yamls)
    shown = f"-c {config.name}" if config.exists() else "-d default"
    targets = yamls or ["."]
    proc = run(
        ["yamllint", *args, "-f", "parsable", *targets],
        cwd=project.path,
        check=False,
        capture=True,
        echo_on_fail=False,
        separate_stderr=True,
        label=f"yamllint {shown} -- {len(targets)} files",
    )
    if proc.stderr and proc.stderr.strip():
        print(redact(proc.stderr), flush=True)
    findings = parse_yamllint(proc.stdout or "", project.path)
    if not findings and (proc.stdout or "").strip() and proc.returncode != 0:
        print(redact(proc.stdout), flush=True)
    print_yaml_findings(findings)
    errors = sum(1 for f in findings if f["level"] == "error")
    warnings = sum(1 for f in findings if f["level"] != "error")
    if proc.returncode != 0 or errors:
        error(f"YAML failed  {errors} error(s), {warnings} warning(s)")
        raise CIError("YAML lint failed")
    if warnings:
        warn(f"YAML passed with {warnings} warning(s)")
        return
    ok("YAML is clean")


_ANNOTATION = re.compile(
    r"^::(error|warning) file=([^,]*),line=(\d+),(?:end_line=\d+,)?col=(\d+)(?:,end_column=\d+)?,title=([A-Z]+\d+)::(.*)$"
)


def _dbtf_version() -> str:
    try:
        proc = subprocess.run(["dbtf", "--version"], text=True, capture_output=True, timeout=30)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return "missing"
    match = re.search(r"(\d+\.\d+\.\d+\S*)", proc.stdout or proc.stderr or "")
    return match.group(1) if match else "unknown"


def parse_dbtf_lint(text: str) -> list[dict[str, str]]:
    """Real lint findings from ``dbtf lint --format github-annotation`` (rule codes only)."""
    rows: list[dict[str, str]] = []
    seen: set[str] = set()
    for line in text.splitlines():
        match = _ANNOTATION.match(line.strip())
        if not match or line in seen:
            continue
        seen.add(line)
        level, path, ln, col, rule, message = match.groups()
        rows.append({"level": level, "file": path, "loc": f"{ln}:{col}", "rule": rule, "message": message.strip()})
    return rows


def sql_lint(project: Project, files: list[str]) -> None:
    """``dbtf lint`` (dbt v2 binary, no warehouse connection) on the changed SQL files."""
    section(f"SQL lint  ·  {project.name}")
    tooling_banner()
    sql = [
        f for f in files
        if f.endswith(".sql")
        and f.split("/", 1)[0] in {"models", "snapshots", "analyses", "tests"}
        and (project.path / f).exists()
    ]
    if not sql:
        skip("no changed SQL files in models/snapshots/analyses/tests — nothing to lint")
        return
    _list_files("changed SQL files", sql)
    info("dbtf lint")
    print_table(("tool", "version", "rules"), [("dbtf", _dbtf_version(), ".sqlfluff in the project root")])
    project.drop_quality_packages()
    project.deps()
    env = {"DBT_PROFILES_DIR": str(project.path)}
    findings: list[dict[str, str]] = []
    broken: list[str] = []
    rows: list[tuple[str, str, str]] = []
    for rel in sql:
        proc = run(
            ["dbtf", "lint", rel, "--format", "github-annotation"],
            cwd=project.path,
            env=env,
            check=False,
            capture=True,
            echo_on_fail=False,
            quiet=True,
        )
        out = (proc.stdout or "") + "\n" + (proc.stderr or "")
        if "Started linting" not in out:
            broken.append(rel)
            rows.append((rel, "ERROR", "-"))
            error(f"dbtf lint could not run for {rel}")
            print(redact("\n".join(out.strip().splitlines()[-15:])), flush=True)
            continue
        hits = parse_dbtf_lint(out)
        findings.extend(hits)
        rows.append((rel, "FAIL" if hits else "PASS", str(len(hits))))
    print_table(("file", "result", "findings"), rows)
    if findings:
        info("findings")
        print_table(("file", "loc", "rule", "message"), [(f["file"], f["loc"], f["rule"], f["message"]) for f in findings])
        per_rule = defaultdict(int)
        for f in findings:
            per_rule[f["rule"]] += 1
        info("findings per rule")
        print_table(("rule", "count"), sorted(per_rule.items(), key=lambda kv: -kv[1]))
        info("fix locally from the project folder: dbtf lint <file> --fix   (layout only: dbtf format <file>)")
    if findings or broken:
        error(f"SQL failed  {len(findings)} finding(s), {len(broken)} file(s) not linted")
        raise CIError("SQL lint failed")
    ok("all changed SQL files passed linting")


def _check_name(run_id: str) -> str:
    return run_id.split(":", 1)[0] if run_id else "check"


def _is_warn(result: dict[str, Any]) -> bool:
    return "warn" in str(result.get("severity") or "error").lower()


def summarize_bouncer(results: list[dict[str, Any]]) -> tuple[int, int, int]:
    """Print grouped dbt-bouncer results. Returns (passed, warnings, errors)."""
    passed = warnings = errors = 0
    failed: dict[str, list[dict[str, Any]]] = defaultdict(list)
    passed_names: dict[str, int] = defaultdict(int)
    for row in results:
        name = _check_name(str(row.get("check_run_id") or "check"))
        outcome = str(row.get("outcome") or "").lower()
        if outcome != "failed":
            passed += 1
            passed_names[name] += 1
            continue
        if _is_warn(row):
            warnings += 1
        else:
            errors += 1
        failed[name].append(row)

    if not failed:
        ok(f"dbt-bouncer  {passed} passed")
        for name, count in passed_names.items():
            bullet(f"{name}  passed ({count})")
        return passed, warnings, errors

    if errors:
        error(f"dbt-bouncer  {errors} failed, {warnings} warning(s), {passed} passed")
    else:
        warn(f"dbt-bouncer  {warnings} warning(s), {passed} passed")

    for name, count in passed_names.items():
        bullet(f"{name}  passed ({count})")
    for name, rows in failed.items():
        icon_fn = warn if all(_is_warn(r) for r in rows) else error
        icon_fn(f"{name}  ({len(rows)})")
        for row in rows:
            message = (row.get("failure_message") or "").strip() or name
            path = (row.get("file_path") or "").strip()
            bullet(f"{path}  {message}" if path else message)
    return passed, warnings, errors


def _load_bouncer_results(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text())
    except ValueError:
        return []
    return data if isinstance(data, list) else []


def _bouncer_config(project: Project) -> Path:
    """Prefer a project/repo file. Platform default is copied next to the project
    with an absolute artifacts dir so ``target/`` is not resolved relative to the
    installed package (``.../fast2dev_ci/defaults/target``)."""
    for path in (project.path / "dbt-bouncer.yml", project.path.parent / "dbt-bouncer.yml"):
        if path.exists():
            info(f"dbt-bouncer config  {path}")
            return path
    dest = project.path / "target" / "f2d-dbt-bouncer.yml"
    dest.parent.mkdir(parents=True, exist_ok=True)
    artifacts = str((project.path / "target").resolve())
    text = re.sub(
        r"^dbt_artifacts_dir:\s*.*$",
        f"dbt_artifacts_dir: {artifacts}",
        DEFAULT_BOUNCER.read_text(),
        count=1,
        flags=re.M,
    )
    dest.write_text(text)
    skip("no dbt-bouncer.yml in the project — using the platform default")
    info(f"artifacts  {artifacts}")
    return dest


def dbt_quality(project: Project, target: str) -> None:
    """dbt parse + dbt-bouncer against the manifest (no warehouse queries)."""
    section(f"dbt quality  ·  {project.name}")
    tooling_banner()
    project.drop_quality_packages()
    project.drop_file("macros/set_data_tablesample.sql")
    project.deps()
    info(f"dbt parse --target {target}  (builds manifest.json, no warehouse run)")
    project.dbt("parse", "--target", target, quiet=True, label=f"dbt parse --target {target}")
    config = _bouncer_config(project)

    report = project.path / "target" / "dbt-bouncer-results.json"
    report.parent.mkdir(parents=True, exist_ok=True)
    # Stream stdout so the Argo log shows the real CLI + findings, not a one-liner.
    baseline = project.path / "dbt-bouncer-baseline.json"
    extra: list[str] = []
    if baseline.exists() and config.parent == project.path:
        info(f"dbt-bouncer baseline  {baseline.name}  (only new failures are reported)")
        extra = ["--baseline", str(baseline)]
    proc = run(
        [
            "dbt-bouncer",
            "run",
            "--config-file",
            str(config),
            *extra,
            "--output-file",
            str(report),
            "--output-format",
            "json",
            "--show-all-failures",
        ],
        cwd=project.path,
        check=False,
        echo_on_fail=False,
    )
    results = _load_bouncer_results(report)
    if results:
        _, _, errors = summarize_bouncer(results)
    elif proc.returncode == 0:
        ok("dbt-bouncer finished with no structured results file")
        errors = 0
    else:
        if proc.stdout:
            print(redact(proc.stdout), flush=True)
        error("dbt-bouncer produced no results file — see command output above")
        errors = 1
    if proc.returncode != 0 or errors:
        raise CIError("dbt quality checks failed")
    ok("dbt quality checks passed")
