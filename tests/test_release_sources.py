import hashlib
from io import BytesIO
import json
from pathlib import PurePosixPath
from urllib.error import URLError
from urllib.parse import parse_qs, urlsplit

import pytest

import checksums
import stage_native_sources as ubuntu
import stage_qt_notices


def mock_published_descriptor(
    monkeypatch, descriptor, status="Published", publication_id="123", archive=None
):
    publication = {
        "distro_series_link": "https://api.launchpad.net/1.0/ubuntu/jammy",
        "source_package_name": "example",
        "source_package_version": "1:2.0-1",
        "self_link": ubuntu.ARCHIVE + f"/+sourcepub/{publication_id}",
    }
    descriptor_url = "https://launchpad.net/ubuntu/+archive/primary/+files/example.dsc"
    archive_url = (
        "https://launchpad.net/ubuntu/+archive/primary/+files/example.orig.tar.xz"
    )
    statuses = []
    downloaded = []

    def read_json(url):
        if url.startswith(ubuntu.ARCHIVE + "?"):
            query = parse_qs(urlsplit(url).query)
            statuses.append(query["status"][0])
            assert query["source_name"] == ["example"]
            assert query["exact_match"] == ["true"]
            return {"entries": [publication] if query["status"] == [status] else []}
        assert url == publication["self_link"] + "?ws.op=sourceFileUrls"
        return [descriptor_url, archive_url]

    def request(url):
        downloaded.append(url)
        if archive is not None and url == archive_url:
            return BytesIO(archive)
        assert url == descriptor_url  # Never re-download the large archive.
        return BytesIO(descriptor.encode())

    monkeypatch.setattr(ubuntu, "read_json", read_json)
    monkeypatch.setattr(ubuntu, "request", request)
    return statuses, downloaded


def source_descriptor(data):
    return (
        "Source: example\nVersion: 1:2.0-1\nChecksums-Sha256:\n"
        f" {hashlib.sha256(data).hexdigest()} {len(data)} example.orig.tar.xz\n"
    )


def test_qt_notice_names_are_short_and_traceable():
    path = "qt/source/" + "deeply-nested/" * 40 + "LICENSE"
    name = stage_qt_notices.compact_notice_name("qt.tar.xz", path)
    assert len(name) < 80
    assert name.endswith("-LICENSE")
    assert stage_qt_notices.compact_notice_name("qt.tar.xz", path + ".txt") != name
    assert stage_qt_notices.is_notice(PurePosixPath(path))
    assert not stage_qt_notices.is_notice(
        PurePosixPath("node_modules/.bin/license-checker")
    )
    assert not stage_qt_notices.is_notice(PurePosixPath("tools/license.py"))


def test_archived_source_descriptor_matches_exact_version(tmp_path):
    digest = hashlib.sha256(b"source").hexdigest()
    descriptor = f"Source: example\nVersion: 1:2.0-1\nChecksums-Sha256:\n {digest} 6 example.tar.xz\nFiles:\n unused\n"
    files = ubuntu.parse_descriptor(descriptor, "example", "1:2.0-1")
    target = tmp_path / "example.tar.xz"
    target.write_bytes(b"source")
    ubuntu.verify_file(target, files[target.name])
    target.write_bytes(b"edited")
    with pytest.raises(RuntimeError, match="checksum mismatch"):
        ubuntu.verify_file(target, files[target.name])
    with pytest.raises(RuntimeError, match="expected Version"):
        ubuntu.parse_descriptor(descriptor, "example", "different")
    with pytest.raises(RuntimeError, match="Invalid source descriptor"):
        ubuntu.parse_descriptor(
            descriptor.replace("example.tar.xz", "../escape.tar.xz"),
            "example",
            "1:2.0-1",
        )


def test_cached_ubuntu_sources_are_verified(tmp_path, monkeypatch):
    data = b"source"
    descriptor = source_descriptor(data)
    statuses, downloaded = mock_published_descriptor(monkeypatch, descriptor)
    (tmp_path / "example.dsc").write_bytes(descriptor.encode())
    archive = tmp_path / "example.orig.tar.xz"
    archive.write_bytes(data)
    record = tmp_path / "example-1_2.0-1-source.json"
    record.write_text(
        json.dumps(
            {
                "publication": ubuntu.ARCHIVE + "/+sourcepub/123",
                "source": "example",
                "version": "1:2.0-1",
                "descriptor_sha256": hashlib.sha256(descriptor.encode()).hexdigest(),
                "files": ubuntu.parse_descriptor(descriptor, "example", "1:2.0-1"),
            }
        )
    )
    ubuntu.stage_sources({("example", "1:2.0-1")}, tmp_path, verify_only=True)
    assert statuses == ["Published"]
    assert downloaded == [
        "https://launchpad.net/ubuntu/+archive/primary/+files/example.dsc"
    ]
    # A source can be published in security and updates under different IDs.
    # Existing records keep their earlier publication URL; the exact .dsc
    # and archive checksums, not that URL, identify trustworthy source bytes.
    mock_published_descriptor(monkeypatch, descriptor, publication_id="999")
    ubuntu.stage_sources({("example", "1:2.0-1")}, tmp_path, verify_only=True)
    provenance = json.loads(record.read_text())
    provenance["source"] = "not-example"
    record.write_text(json.dumps(provenance))
    with pytest.raises(RuntimeError, match="provenance mismatch"):
        ubuntu.stage_sources({("example", "1:2.0-1")}, tmp_path, verify_only=True)
    provenance["source"] = "example"
    record.write_text(json.dumps(provenance))
    extra = tmp_path / "EXTRA-UNVERIFIED"
    extra.write_text("not a corresponding source")
    with pytest.raises(RuntimeError, match="Unexpected cached source files"):
        ubuntu.stage_sources({("example", "1:2.0-1")}, tmp_path, verify_only=True)
    extra.unlink()
    with pytest.raises(RuntimeError, match="No exact Ubuntu 22.04 source publication"):
        ubuntu.stage_sources({("example", "other-version")}, tmp_path, verify_only=True)
    archive.write_bytes(b"broken")
    with pytest.raises(RuntimeError, match="checksum mismatch"):
        ubuntu.stage_sources({("example", "1:2.0-1")}, tmp_path, verify_only=True)
    archive.unlink()
    with pytest.raises(RuntimeError, match="Missing cached source file"):
        ubuntu.stage_sources({("example", "1:2.0-1")}, tmp_path, verify_only=True)


def test_forged_descriptor_archive_and_provenance_are_rejected(tmp_path, monkeypatch):
    authentic = source_descriptor(b"source")
    mock_published_descriptor(monkeypatch, authentic)
    forged = source_descriptor(b"forged")
    (tmp_path / "example.dsc").write_bytes(forged.encode())
    (tmp_path / "example.orig.tar.xz").write_bytes(b"forged")
    (tmp_path / "example-1_2.0-1-source.json").write_text(
        json.dumps(
            {
                "publication": ubuntu.ARCHIVE + "/+sourcepub/123",
                "source": "example",
                "version": "1:2.0-1",
                "descriptor_sha256": hashlib.sha256(forged.encode()).hexdigest(),
                "files": ubuntu.parse_descriptor(forged, "example", "1:2.0-1"),
            }
        )
    )
    with pytest.raises(RuntimeError, match="descriptor differs from Ubuntu"):
        ubuntu.stage_sources({("example", "1:2.0-1")}, tmp_path, verify_only=True)


def test_superseded_jammy_cache_is_authenticated(tmp_path, monkeypatch):
    descriptor = source_descriptor(b"source")
    statuses, downloaded = mock_published_descriptor(
        monkeypatch, descriptor, status="Superseded"
    )
    (tmp_path / "example.dsc").write_bytes(descriptor.encode())
    (tmp_path / "example.orig.tar.xz").write_bytes(b"source")
    ubuntu.stage_sources({("example", "1:2.0-1")}, tmp_path, verify_only=True)
    assert statuses == ["Published", "Superseded"]
    assert len(downloaded) == 1


def test_cache_verification_fails_closed_without_publisher(tmp_path, monkeypatch):
    descriptor = source_descriptor(b"source")
    mock_published_descriptor(monkeypatch, descriptor)
    (tmp_path / "example.dsc").write_bytes(descriptor.encode())
    (tmp_path / "example.orig.tar.xz").write_bytes(b"source")

    def unavailable(url):
        raise URLError("publisher unavailable")

    monkeypatch.setattr(ubuntu, "request", unavailable)
    with pytest.raises(URLError, match="publisher unavailable"):
        ubuntu.stage_sources({("example", "1:2.0-1")}, tmp_path, verify_only=True)


def test_publisher_redirect_must_remain_https(monkeypatch):

    class RedirectedResponse(BytesIO):
        def geturl(self):
            return "http://launchpadlibrarian.net/example.dsc"

    response = RedirectedResponse(b"untrusted")

    class FakeOpener:
        def open(self, request, timeout):
            return response

    monkeypatch.setattr(ubuntu, "build_opener", lambda handler: FakeOpener())
    with pytest.raises(RuntimeError, match="outside trusted HTTPS"):
        ubuntu.request("https://launchpad.net/example.dsc")
    assert response.closed


def test_redirects_reject_insecure_intermediate_or_untrusted_host(monkeypatch):

    class FakeOpener:
        def __init__(self, handler):
            self.handler = handler

        def open(self, request, timeout):
            # A safe first hop does not make an HTTP second hop safe.
            first = self.handler.redirect_request(
                request,
                None,
                302,
                "Found",
                {},
                "https://launchpadlibrarian.net/first",
            )
            self.handler.redirect_request(
                first,
                None,
                302,
                "Found",
                {},
                "http://launchpadlibrarian.net/second",
            )
            raise AssertionError("Should reject the insecure intermediate hop")

    monkeypatch.setattr(ubuntu, "build_opener", lambda handler: FakeOpener(handler))
    with pytest.raises(RuntimeError, match="outside trusted HTTPS"):
        ubuntu.request("https://launchpad.net/ubuntu/source.dsc")

    handler = ubuntu.TrustedRedirectHandler()
    for url in (
        "https://attacker.example/source.dsc",
        "http://launchpadlibrarian.net/source.dsc",
    ):
        with pytest.raises(RuntimeError, match="outside trusted HTTPS"):
            handler.redirect_request(
                ubuntu.Request("https://launchpad.net/ubuntu/source.dsc"),
                None,
                302,
                "Found",
                {},
                url,
            )


def test_verified_download_never_caches_bad_bytes(tmp_path):
    source, target = tmp_path / "source", tmp_path / "target"
    spec = {"url": source.as_uri(), "sha256": hashlib.sha256(b"expected").hexdigest()}
    source.write_bytes(b"unexpected")
    with pytest.raises(RuntimeError, match="Checksum mismatch"):
        checksums.fetch_pinned(target, spec)
    assert list(tmp_path.iterdir()) == [source]
    source.write_bytes(b"expected")
    checksums.fetch_pinned(target, spec)
    source.unlink()
    checksums.fetch_pinned(target, spec)
    assert target.read_bytes() == b"expected"
    target.write_bytes(b"changed")
    with pytest.raises(RuntimeError, match="Checksum mismatch"):
        checksums.fetch_pinned(target, spec)


def test_launchpad_fallback_stages_and_verifies_once(tmp_path, monkeypatch):
    import subprocess

    data = b"source"
    statuses, downloads = mock_published_descriptor(
        monkeypatch, source_descriptor(data), archive=data
    )

    def apt(command, cwd):
        assert cwd == tmp_path
        assert command == ["apt-get", "source", "--download-only", "example=1:2.0-1"]
        return subprocess.CompletedProcess(command, 100)

    monkeypatch.setattr(ubuntu.subprocess, "run", apt)
    packages = {("example", "1:2.0-1")}
    ubuntu.stage_sources(packages, tmp_path, verify_only=False)
    assert statuses == ["Published"]
    assert [url.rsplit("/", 1)[-1] for url in downloads] == [
        "example.dsc",
        "example.orig.tar.xz",
    ]
    assert (tmp_path / "example.orig.tar.xz").read_bytes() == data
    assert (tmp_path / "example-1_2.0-1-source.json").is_file()
    ubuntu.stage_sources(packages, tmp_path, verify_only=True)
    assert len(downloads) == 3
