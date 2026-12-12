"""Retain exact Ubuntu source versions, including superseded Launchpad uploads."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
from urllib.parse import unquote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from checksums import sha256

ROOT = Path(__file__).resolve().parents[1]
ARCHIVE = "https://api.launchpad.net/1.0/ubuntu/+archive/primary"


TRUSTED_HOSTS = {"api.launchpad.net", "launchpad.net", "launchpadlibrarian.net"}


def require_trusted_url(url: str) -> None:
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.hostname not in TRUSTED_HOSTS:
        raise RuntimeError("Ubuntu publisher download redirected outside trusted HTTPS")


class TrustedRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        require_trusted_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def request(url: str):
    require_trusted_url(url)
    response = build_opener(TrustedRedirectHandler()).open(
        Request(url, headers={"User-Agent": "dpdfnet-mic-bridge-release-builder"}),
        timeout=120,
    )
    try:
        require_trusted_url(response.geturl())
    except RuntimeError:
        response.close()
        raise
    return response


def read_json(url: str):
    with request(url) as response:
        return json.load(response)


def parse_descriptor(text: str, source: str, version: str) -> dict:
    for field, expected in (("Source", source), ("Version", version)):
        match = re.search(rf"(?m)^{field}: (.+)$", text)
        if match is None or match.group(1).strip() != expected:
            raise RuntimeError(
                f"Source descriptor does not match expected {field}: {expected}"
            )
    block = re.search(r"(?m)^Checksums-Sha256:\r?\n((?:[ \t].*\r?\n)+)", text)
    if block is None:
        raise RuntimeError("Source descriptor has no SHA-256 file checksums")
    files = {}
    for line in block.group(1).splitlines():
        digest, size, name = line.split()
        if (
            "/" in name
            or "\\" in name
            or name in {".", ".."}
            or not re.fullmatch(r"[0-9a-f]{64}", digest)
            or not size.isdecimal()
        ):
            raise RuntimeError("Invalid source descriptor file entry")
        files[name] = {"sha256": digest, "size": int(size)}
    if not files:
        raise RuntimeError("Source descriptor lists no files")
    return files


def verify_file(path: Path, expected: dict) -> None:
    if path.stat().st_size != expected["size"] or sha256(path) != expected["sha256"]:
        raise RuntimeError(f"Archived source checksum mismatch: {path.name}")


def published_source_descriptor(source: str, version: str):
    """Fetch the exact published Jammy descriptor independently of the cache."""
    publication = None
    for status in ("Published", "Superseded", "Deleted"):
        query = urlencode(
            {
                "ws.op": "getPublishedSources",
                "source_name": source,
                "version": version,
                "exact_match": "true",
                "status": status,
            }
        )
        entries = read_json(ARCHIVE + "?" + query).get("entries", [])
        publication = next(
            (
                item
                for item in entries
                if item["distro_series_link"]
                == "https://api.launchpad.net/1.0/ubuntu/jammy"
                and item["source_package_name"] == source
                and item["source_package_version"] == version
            ),
            None,
        )
        if publication is not None:
            break
    if publication is None:
        raise RuntimeError(
            f"No exact Ubuntu 22.04 source publication for {source}={version}"
        )
    if not publication["self_link"].startswith(ARCHIVE + "/+sourcepub/"):
        raise RuntimeError("Unexpected source publication URL")
    urls = read_json(publication["self_link"] + "?ws.op=sourceFileUrls")
    files = {}
    for url in urls:
        parsed = urlsplit(url)
        name = unquote(parsed.path.rsplit("/", 1)[-1])
        if (
            parsed.scheme != "https"
            or parsed.hostname != "launchpad.net"
            or "/" in name
            or "\\" in name
            or name in {".", ".."}
        ):
            raise RuntimeError("Unexpected archived source file URL")
        files[name] = url
    descriptors = [name for name in files if name.endswith(".dsc")]
    if len(descriptors) != 1:
        raise RuntimeError("Expected one archived source descriptor")
    descriptor = descriptors[0]
    with request(files[descriptor]) as response:
        data = response.read(5_000_001)
    if len(data) > 5_000_000:
        raise RuntimeError("Archived source descriptor is oversized")
    expected = parse_descriptor(data.decode("utf-8"), source, version)
    return files, descriptor, data, expected


def stage_sources(packages, destination: Path, *, verify_only: bool):
    """Authenticate every package against one fresh Ubuntu descriptor."""
    accounted_for = set()
    for source, version in sorted(packages):
        # apt handles current versions. Launchpad retains superseded uploads.
        fallback = (
            not verify_only
            and subprocess.run(
                ["apt-get", "source", "--download-only", f"{source}={version}"],
                cwd=destination,
            ).returncode
            != 0
        )
        files, descriptor, data, checksums = published_source_descriptor(
            source, version
        )
        path = destination / descriptor
        if fallback:
            path.write_bytes(data)
        elif not path.is_file():
            raise RuntimeError(f"Missing cached source descriptor: {descriptor}")
        elif path.read_bytes() != data:
            raise RuntimeError(
                f"Cached source descriptor differs from Ubuntu: {descriptor}"
            )
        accounted_for.add(descriptor)

        for name, integrity in checksums.items():
            target = destination / name
            if fallback and not target.exists():
                if name not in files:
                    raise RuntimeError(
                        f"Archive does not provide descriptor file: {name}"
                    )
                temporary = target.with_name(name + ".download")
                try:
                    with (
                        request(files[name]) as response,
                        temporary.open("wb") as output,
                    ):
                        shutil.copyfileobj(response, output)
                    verify_file(temporary, integrity)
                    temporary.replace(target)
                finally:
                    temporary.unlink(missing_ok=True)
            elif target.is_file():
                verify_file(target, integrity)
            else:
                raise RuntimeError(f"Missing cached source file: {name}")
            accounted_for.add(name)

        record = re.sub(r"[^A-Za-z0-9._-]", "_", f"{source}-{version}") + "-source.json"
        provenance = {
            "source": source,
            "version": version,
            "descriptor_sha256": hashlib.sha256(data).hexdigest(),
            "files": checksums,
        }
        path = destination / record
        if fallback:
            path.write_text(json.dumps(provenance, indent=2) + "\n")
        elif path.exists():
            cached = json.loads(path.read_text())
            if any(cached.get(key) != value for key, value in provenance.items()):
                raise RuntimeError(f"Cached source provenance mismatch: {record}")
        if path.exists():
            accounted_for.add(record)
        print(f"Verified sources for {source}={version}", flush=True)

    extras = {path.name for path in destination.iterdir()} - accounted_for
    if extras:
        raise RuntimeError(f"Unexpected cached source files: {sorted(extras)}")


if __name__ == "__main__":
    destination = ROOT / "build/third-party-sources/ubuntu"
    destination.mkdir(parents=True, exist_ok=True)
    versions = (
        (ROOT / "build/notices/native-package-versions.txt").read_text().splitlines()
    )
    packages = {tuple(line.split()[2:4]) for line in versions if line.strip()}
    stage_sources(packages, destination, verify_only="--verify-only" in sys.argv[1:])
