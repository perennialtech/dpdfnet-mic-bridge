import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tomllib

import pytest

ROOT = Path(__file__).resolve().parents[1]
PUBLISH = ROOT / "packaging/publish_release.py"


@pytest.fixture
def release(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GITHUB_REPOSITORY", "example/bridge")
    for name in ("pyproject.toml", "README.md"):
        shutil.copy(ROOT / name, name)
    Path("release").mkdir()
    for name in ("SHA256SUMS", "bridge.AppImage", "setup.exe"):
        Path("release", name).touch()
    project = tomllib.loads(Path("pyproject.toml").read_text("utf-8"))["project"]
    monkeypatch.setattr(sys, "argv", [str(PUBLISH), "v" + project["version"]])
    commands = []

    def record(args, *, check):
        assert check
        commands.append([os.fspath(arg) for arg in args])

    monkeypatch.setattr(subprocess, "run", record)
    return project, commands


@pytest.mark.parametrize("manual", [False, True])
def test_publish_tagged_setup_and_build_provenance(release, manual):
    project, commands = release
    workflow = "publish-tested-candidates.yml" if manual else "ci.yml"
    content = (ROOT / ".github/workflows" / workflow).read_text()
    assert content.count("packaging/publish_release.py") == 1
    assert ('--run-id "$RUN_ID"' in content) == manual
    if manual:
        sys.argv.extend(["--run-id", "123"])
    runpy.run_path(str(PUBLISH), run_name="__main__")
    (command,) = commands
    assert command[:4] == ["gh", "release", "create", sys.argv[1]]
    assert (
        command[command.index("--title") + 1]
        == f"dpdfnet-mic-bridge {project['version']}"
    )
    assert "--generate-notes" in command and "--verify-tag" in command
    assert set(command[4:7]) == {str(p) for p in Path("release").iterdir()}
    notes = command[command.index("--notes") + 1]
    assert "VB-Audio" in notes and "DPDFNet_Mic" in notes and "CABLE Output" in notes
    assert f"/tree/{sys.argv[1]}#troubleshooting" in notes
    assert (
        "Packages from [verified CI run 123](https://github.com/example/bridge/actions/runs/123)"
        in notes
    ) == manual


@pytest.mark.parametrize(
    "fault", ["empty", "missing", "attribution", "version", "checksums", "installer"]
)
def test_invalid_release_never_reaches_github(release, fault):
    _, commands = release
    readme = Path("README.md")
    if fault == "empty":
        readme.write_text("")
    elif fault == "missing":
        readme.unlink()
    elif fault == "attribution":
        readme.write_text(
            readme.read_text("utf-8").replace("VB-Audio", ""), encoding="utf-8"
        )
    elif fault == "version":
        sys.argv[1] = "v0.0.0"
    elif fault == "installer":
        Path("release/setup.exe").unlink()
    else:
        Path("release/SHA256SUMS").unlink()
    with pytest.raises((ValueError, FileNotFoundError)):
        runpy.run_path(str(PUBLISH), run_name="__main__")
    assert not commands
