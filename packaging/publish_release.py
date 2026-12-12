"""Publish the tagged setup instructions and the verified release files."""

import argparse
import os
from pathlib import Path
import subprocess
import tomllib


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tag")
    parser.add_argument("--run-id", type=int, help="CI run supplying existing packages")
    args = parser.parse_args()
    project = tomllib.loads(Path("pyproject.toml").read_text("utf-8"))["project"]
    version = project["version"]
    if args.tag != f"v{version}":
        raise ValueError("Tag must match the project version")

    readme = Path("README.md").read_text("utf-8")
    _, start, body = readme.partition("## Install\n")
    setup, end, _ = body.partition("\n## Command line\n")
    if not start or not end or not setup.strip() or "VB-Audio" not in setup:
        raise ValueError("Missing installation instructions or VB-Audio attribution")

    repo = f"https://github.com/{os.environ['GITHUB_REPOSITORY']}"
    notes = f"{start}{setup.rstrip()}\n\n[Help and troubleshooting]({repo}/tree/{args.tag}#troubleshooting)"
    if args.run_id:
        notes += f"\n\nPackages from [verified CI run {args.run_id}]({repo}/actions/runs/{args.run_id})."

    assets = sorted(p for p in Path("release").iterdir() if p.is_file())
    if Path("release/SHA256SUMS") not in assets or not {".AppImage", ".exe"}.issubset(
        p.suffix for p in assets
    ):
        raise ValueError("Missing release files or checksums")
    subprocess.run(
        [
            "gh",
            "release",
            "create",
            args.tag,
            *assets,
            "--verify-tag",
            "--title",
            f"{project['name']} {version}",
            "--generate-notes",
            "--notes",
            notes,
        ],
        check=True,
    )


if __name__ == "__main__":
    main()
