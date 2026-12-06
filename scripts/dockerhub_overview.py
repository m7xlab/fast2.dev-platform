"""Write the Docker Hub overview for one service from services.yaml.

Usage: python scripts/dockerhub_overview.py <slug> <output.md>
Prints the short description on stdout.
"""
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
GH = "https://github.com/m7xlab/fast2.dev-platform"
RAW = "https://raw.githubusercontent.com/m7xlab/fast2.dev-platform/main/.github/assets"


def overview(service: dict) -> str:
    repo = service["image"].split("/")[-1]
    tag = service["version"]
    lines = [
        '<p align="center">',
        f'  <a href="https://fast2.dev"><img src="{RAW}/logo-light.png" alt="fast2.dev" width="180"></a>',
        "</p>",
        "",
        f"# {repo}",
        "",
        service["description"],
        "",
        "Part of **[fast2.dev](https://fast2.dev)**, the open-source data platform that runs on your own "
        f"Kubernetes. Area: **{service['area']}**.",
        "",
        "## Use",
        "",
        "```bash",
        f"docker pull m7xlab/{repo}:{tag}",
        "```",
        "",
        "The fast2.dev installer deploys this image for you; you rarely need to run it by hand.",
        "",
        "## Tags",
        "",
    ]
    if service.get("upstream"):
        lines.append(
            "Tags are `v<upstream version>-<fast2.dev version>`, for example "
            f"`{tag}`: the upstream release first, then the fast2.dev build of it."
        )
    else:
        lines.append(f"Tags follow the fast2.dev release version, for example `{tag}`.")
    lines += [
        "Images are built for `linux/amd64` and `linux/arm64`.",
        "",
        "## Links",
        "",
        f"- Source: {GH}/tree/main/{service['path']}",
        "- Documentation: https://fast2.dev/docs/",
        f"- Issues: {GH}/issues",
        "",
        "## License",
        "",
        "fast2.dev code is licensed under the Apache License 2.0. Bundled upstream software keeps its own licence.",
    ]
    return "\n".join(lines) + "\n"


def main() -> int:
    slug, out = sys.argv[1], Path(sys.argv[2])
    services = yaml.safe_load((ROOT / "services.yaml").read_text())["services"]
    service = next(s for s in services if s["slug"] == slug)
    if len(service["description"]) > 100:
        raise SystemExit(f"{slug}: description longer than 100 characters")
    out.write_text(overview(service))
    print(service["description"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
