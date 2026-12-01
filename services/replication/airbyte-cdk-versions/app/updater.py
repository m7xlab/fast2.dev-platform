"""What Airbyte's DeclarativeSourcesUpdater should do, reading Docker Hub tags newest first.

Airbyte lists every tag of ``airbyte/source-declarative-manifest`` oldest first. Docker Hub answers
anonymous requests past the first 1000 tags with 403 and the repository has more, so Airbyte's job
fails on every run (airbytehq/airbyte#84928). Newest first, the latest release of every major
version is inside those 1000 tags.

Per major version, in one transaction: upsert ``declarative_manifest_image_version`` and move the
Connector Builder sources on the previous version to the new one (``actor_definition_version``),
the same writes Airbyte makes. Versions the Airbyte platform compatibility list blocks, or does
not allow for the running Airbyte version, are skipped. Nothing is ever moved to an older version.
"""
from __future__ import annotations

import json
import logging
import re
import urllib.request
from dataclasses import dataclass
from typing import Callable, Iterable

logger = logging.getLogger("fast2dev.cdk_versions")

REPOSITORY = "airbyte/source-declarative-manifest"
DEFINITION_ID = "8dbab097-db1e-4555-87e8-52f5f94bfad4"
TAGS_URL = "https://hub.docker.com/v2/repositories/{repo}/tags?page_size=100&ordering=last_updated&page={page}"
LOGIN_URL = "https://hub.docker.com/v2/users/login"
COMPATIBILITY_URL = "https://connectors.airbyte.com/files/platform/v0/platform-compatibility.json"
MAX_PAGES = 10
SEMVER = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")
COMPARATOR = re.compile(r"^(>=|<=|>|<|=|==)?\s*v?(\d+)(?:\.(\d+))?(?:\.(\d+))?$")

Fetch = Callable[[str], dict]


@dataclass(frozen=True)
class ImageVersion:
    major: int
    version: str
    sha: str


def version_tuple(version: str) -> tuple[int, int, int]:
    match = SEMVER.match(version.strip().lstrip("v").split("-")[0])
    if not match:
        raise ValueError(f"not a semantic version: {version}")
    return tuple(int(part) for part in match.groups())  # type: ignore[return-value]


def http_fetcher(token: str | None = None, timeout: int = 30) -> Fetch:
    def fetch(url: str) -> dict:
        headers = {"Accept": "application/json", "User-Agent": "fast2dev-airbyte-cdk-versions"}
        if token and url.startswith("https://hub.docker.com/"):
            headers["Authorization"] = f"Bearer {token}"
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=timeout) as response:
            return json.load(response)
    return fetch


def docker_hub_token(username: str, password: str, timeout: int = 30) -> str:
    body = json.dumps({"username": username, "password": password}).encode()
    request = urllib.request.Request(LOGIN_URL, data=body, method="POST",
                                     headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        token = json.load(response).get("token")
    if not token:
        raise RuntimeError("Docker Hub login returned no token")
    return token


def latest_per_major(fetch: Fetch, repository: str = REPOSITORY) -> dict[int, ImageVersion]:
    """Latest X.Y.Z tag per major version from the newest MAX_PAGES pages of Docker Hub tags."""
    best: dict[int, tuple[tuple[int, int, int], ImageVersion]] = {}
    for page in range(1, MAX_PAGES + 1):
        body = fetch(TAGS_URL.format(repo=repository, page=page))
        for result in body.get("results") or []:
            name, digest = result.get("name") or "", result.get("digest") or ""
            if not SEMVER.match(name) or not digest:
                continue
            key = version_tuple(name)
            if key > best.get(key[0], ((-1, -1, -1), None))[0]:
                best[key[0]] = (key, ImageVersion(key[0], name, digest))
        if not body.get("next"):
            break
    return {major: item for major, (_, item) in best.items()}


def satisfies(version: str, spec: str) -> bool | None:
    """Simple npm-style ranges (">=1.2.0 <2.0.0", "^1.2", "~1.2.3", "1.x", "a || b"); None if unreadable."""
    value = version_tuple(version)
    for alternative in re.split(r"\s*\|\|\s*", spec.strip()):
        ok = True
        for part in [p for p in re.split(r"[\s,]+", alternative) if p]:
            part = part.replace(".x", "").replace(".*", "")
            if part in ("*", "x", ""):
                continue
            if part[0] in "^~":
                nums = [int(n) for n in part[1:].split(".") if n.isdigit()]
                low = tuple(nums + [0] * (3 - len(nums)))
                if part[0] == "^":
                    high = (low[0] + 1, 0, 0) if low[0] else ((0, low[1] + 1, 0) if low[1] else (0, 0, low[2] + 1))
                else:
                    high = (low[0], low[1] + 1, 0)
                ok = ok and low <= value < high
                continue
            match = COMPARATOR.match(part)
            if not match:
                return None
            op, *nums = match.groups()
            given = [n for n in nums if n is not None]
            target = tuple(int(n) for n in given) + (0,) * (3 - len(given))
            if not op or op in ("=", "=="):
                ok = ok and value[: len(given)] == target[: len(given)]
            else:
                ok = ok and {">=": value >= target, "<=": value <= target, ">": value > target, "<": value < target}[op]
        if ok:
            return True
    return False


def is_compatible(version: str, matrix: Iterable[dict], airbyte_version: str | None) -> tuple[bool, str]:
    """Airbyte's rule: the first entry whose connectorVersion matches decides."""
    for rule in matrix or []:
        matched = satisfies(version, str(rule.get("connectorVersion") or ""))
        if matched is None:
            return False, f"unreadable compatibility rule {rule.get('connectorVersion')!r}"
        if not matched:
            continue
        if rule.get("blocked"):
            return False, "blocked by the Airbyte platform compatibility list"
        required = str(rule.get("airbyteVersion") or "").strip()
        if not required or not airbyte_version:
            return True, ""
        try:
            allowed = satisfies(airbyte_version, required)
        except ValueError:
            return True, ""
        if allowed is None:
            return False, f"unreadable Airbyte version rule {required!r}"
        return (True, "") if allowed else (False, f"needs Airbyte {required}, running {airbyte_version}")
    return True, ""


def compatibility_matrix(fetch: Fetch) -> list[dict]:
    for connector in fetch(COMPATIBILITY_URL).get("compatibleConnectors") or []:
        if connector.get("connectorDefinitionId") == DEFINITION_ID:
            return connector.get("compatibilityMatrix") or []
    return []


def plan(current: dict[int, ImageVersion], latest: dict[int, ImageVersion], matrix: list[dict],
         airbyte_version: str | None) -> list[tuple[ImageVersion, ImageVersion | None]]:
    """(new, previous) pairs to write, newest major first."""
    changes = []
    for major in sorted(latest, reverse=True):
        new, old = latest[major], current.get(major)
        if old and old.version == new.version and old.sha == new.sha:
            continue
        if old and version_tuple(new.version) < version_tuple(old.version):
            continue
        ok, reason = is_compatible(new.version, matrix, airbyte_version)
        if not ok:
            logger.warning("skipping %s %s: %s", REPOSITORY, new.version, reason)
            continue
        changes.append((new, old))
    return changes


CURRENT_SQL = "SELECT major_version, image_version, image_sha FROM declarative_manifest_image_version"
UPSERT_SQL = """
INSERT INTO declarative_manifest_image_version (major_version, image_version, image_sha, created_at, updated_at)
VALUES (%(major)s, %(version)s, %(sha)s, now(), now())
ON CONFLICT (major_version) DO UPDATE
SET image_version = EXCLUDED.image_version, image_sha = EXCLUDED.image_sha, updated_at = now()
"""
MOVE_SQL = """
UPDATE actor_definition_version SET docker_image_tag = %(new)s, updated_at = now()
WHERE docker_repository = %(repo)s AND docker_image_tag = %(old)s
"""
COUNT_SQL = "SELECT count(*) FROM actor_definition_version WHERE docker_repository = %(repo)s AND docker_image_tag = %(old)s"


def read_current(conn) -> dict[int, ImageVersion]:
    with conn.cursor() as cur:
        cur.execute(CURRENT_SQL)
        rows = cur.fetchall()
    conn.rollback()
    return {int(m): ImageVersion(int(m), v, s) for m, v, s in rows}


def apply(conn, new: ImageVersion, old: ImageVersion | None, dry_run: bool) -> int:
    """Write one major version; returns the number of Builder source versions moved (or to move)."""
    params = {"repo": REPOSITORY, "old": old.version if old else "", "new": new.version}
    move = bool(old) and old.version != new.version
    try:
        with conn.cursor() as cur:
            if dry_run:
                if not move:
                    return 0
                cur.execute(COUNT_SQL, params)
                return int(cur.fetchone()[0])
            moved = 0
            if move:
                cur.execute(MOVE_SQL, params)
                moved = cur.rowcount
            cur.execute(UPSERT_SQL, {"major": new.major, "version": new.version, "sha": new.sha})
        conn.commit()
        return moved
    except Exception:
        conn.rollback()
        raise
    finally:
        if dry_run:
            conn.rollback()
