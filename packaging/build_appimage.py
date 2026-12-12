"""Wrap the frozen folder using checksum-pinned AppImage tools."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import tomllib

from checksums import fetch_pinned

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--bundle", type=Path, default=ROOT / "dist/dpdfnet-mic-bridge")
    parser.add_argument("--appdir", type=Path, default=ROOT / "build/AppDir")
    parser.add_argument("--output-dir", type=Path, default=ROOT / "release")
    args = parser.parse_args()
    version = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
    appdir = args.appdir.resolve()
    if appdir.exists():
        raise RuntimeError(
            f"Use a clean build directory; AppDir already exists: {appdir}"
        )
    executable = appdir / "usr/bin/dpdfnet-mic-bridge"
    executable.parent.mkdir(parents=True)
    executable.write_text(
        '#!/bin/sh\nexec "$(dirname "$0")/../lib/dpdfnet-mic-bridge/dpdfnet-mic-bridge" "$@"\n'
    )
    executable.chmod(0o755)
    assets = ROOT / "packaging"
    shutil.copy2(assets / "AppRun", appdir)
    (appdir / "AppRun").chmod(0o755)
    for asset, folder in (
        ("dpdfnet-mic-bridge.desktop", "applications"),
        ("dpdfnet-mic-bridge.svg", "icons/hicolor/scalable/apps"),
    ):
        target = appdir / "usr/share" / folder / asset
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(assets / asset, target)
        (appdir / asset).symlink_to(target.relative_to(appdir))
    (appdir / ".DirIcon").symlink_to("dpdfnet-mic-bridge.svg")

    tools = {}
    manifest = json.loads((ROOT / "packaging/appimage-tools.json").read_text())
    for name, spec in manifest.items():
        target = ROOT / "build" / f"{name}.AppImage"
        fetch_pinned(target, spec)
        target.chmod(0o755)
        tools[name] = str(target)
    env = {
        **os.environ,
        "APPIMAGE_EXTRACT_AND_RUN": "1",
        "ARCH": "x86_64",
        "VERSION": version,
    }
    shutil.copytree(args.bundle, appdir / "usr/lib/dpdfnet-mic-bridge")
    release = args.output_dir.resolve()
    release.mkdir(parents=True, exist_ok=True)
    target = release / f"dpdfnet-mic-bridge-{version}-linux-x86_64.AppImage"
    subprocess.run(
        [
            tools["appimagetool"],
            "--runtime-file",
            tools["runtime"],
            str(appdir),
            str(target),
        ],
        check=True,
        env=env,
    )
    print(target)


if __name__ == "__main__":
    main()
