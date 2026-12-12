import sys

import pytest

if sys.platform != "linux":
    pytest.skip("Linux resource limits are platform-specific", allow_module_level=True)

from dpdfnet_mic_bridge.realtime_env.linux import render_pam_limits_content


def test_render_pam_limits_content_exact():
    assert render_pam_limits_content(
        "alice",
        rtprio=30,
        nice=-10,
        memlock_kb=1048576,
    ) == (
        "# Managed by dpdfnet-mic-bridge.\n"
        "# Grants the current user enough scheduling and memory-lock budget for low-latency audio.\n"
        "alice - rtprio 30\n"
        "alice - nice -10\n"
        "alice - memlock 1048576\n"
    )


def test_pam_limits_replacement_is_atomic_and_verified(tmp_path, monkeypatch):
    from dpdfnet_mic_bridge.realtime_env import linux

    path = tmp_path / "limits.conf"
    path.write_text("old")
    monkeypatch.setattr(linux, "LIMITS_PATH", path)
    assert linux.write_limits("new").status == "applied"
    assert path.read_text() == "new"
    assert path.stat().st_mode & 0o777 == 0o644

    def fail(*_):
        raise OSError("replace failed")

    monkeypatch.setattr(linux.os, "replace", fail)
    assert linux.write_limits("invalid").status == "failed"
    assert path.read_text() == "new"
    assert list(tmp_path.iterdir()) == [path]
