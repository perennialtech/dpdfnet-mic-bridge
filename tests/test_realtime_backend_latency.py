import os
from types import SimpleNamespace

import pytest

from dpdfnet_mic_bridge.app import main
from dpdfnet_mic_bridge.bridge import pulse_runner, runner


@pytest.mark.parametrize("mode", ["off", "auto", "strict"])
@pytest.mark.parametrize("latency", ["old", None])
def test_linux_route_leaves_latency_environment_unchanged(monkeypatch, mode, latency):
    monkeypatch.setattr(runner.platform, "system", lambda: "Linux")
    for key in ("PULSE_LATENCY_MSEC", "PIPEWIRE_LATENCY"):
        if latency is None:
            monkeypatch.delenv(key, raising=False)
        else:
            monkeypatch.setenv(key, latency)

    def stream(args, *events):
        assert args.realtime == mode
        assert args.source == "usb"
        assert os.environ.get("PIPEWIRE_LATENCY") == latency
        assert os.environ.get("PULSE_LATENCY_MSEC") == latency
        return 42

    monkeypatch.setattr(pulse_runner, "run_pulse_bridge", stream)
    assert main(["run", "--source", "usb", "--realtime", mode]) == 42
    assert os.environ.get("PIPEWIRE_LATENCY") == latency
    assert os.environ.get("PULSE_LATENCY_MSEC") == latency


def test_linux_does_not_reinterpret_native_ids_as_pulse_sources(monkeypatch):
    monkeypatch.setattr(runner.platform, "system", lambda: "Linux")
    with pytest.raises(ValueError, match="Remove --output"):
        runner.run_bridge(SimpleNamespace(input=5, output=6))
