"""Check pinned downloads and write the release checksum manifest."""

import hashlib
from pathlib import Path
import shutil
from urllib.request import urlopen


def sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def fetch_pinned(target: Path, spec: dict):
    def verify(path):
        if sha256(path) != spec["sha256"]:
            raise RuntimeError(f"Checksum mismatch for {target}")

    if target.exists():
        verify(target)
        return
    temporary = target.with_name(target.name + ".download")
    try:
        print(f"Downloading {target.name}", flush=True)
        with (
            urlopen(spec["url"], timeout=120) as response,
            temporary.open("wb") as output,
        ):
            shutil.copyfileobj(response, output)
        verify(temporary)
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)


if __name__ == "__main__":
    root = Path("release")
    lines = [
        f"{sha256(path)}  {path.name}\n"
        for path in sorted(root.iterdir())
        if path.is_file() and path.name != "SHA256SUMS"
    ]
    if not lines:
        raise RuntimeError("No release files to checksum")
    (root / "SHA256SUMS").write_text("".join(lines), encoding="utf-8")
