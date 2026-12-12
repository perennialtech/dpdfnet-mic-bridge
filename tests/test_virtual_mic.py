import pytest

from dpdfnet_mic_bridge.audio import virtual_mic as mic


@pytest.fixture
def server(monkeypatch):
    calls = []
    loaded = {}

    def pactl(command, *args, operation):
        calls.append((command, *args))
        if command == "load-module":
            key = str(41 + len(loaded))
            loaded[key] = (args[0], " ".join(args[1:]))
            return key
        assert command == "unload-module"
        del loaded[args[0]]

    monkeypatch.setattr(mic, "pactl", pactl)
    monkeypatch.setattr(mic, "loaded_modules", lambda: loaded)
    return calls, loaded


@pytest.mark.parametrize(
    "failure", [RuntimeError("capture failed"), KeyboardInterrupt()]
)
def test_capture_failure_rolls_back_sink(server, monkeypatch, failure):
    calls, loaded = server
    pactl = mic.pactl

    def fail(*args, **kwargs):
        if "module-remap-source" in args:
            raise failure
        return pactl(*args, **kwargs)

    monkeypatch.setattr(mic, "pactl", fail)
    with pytest.raises(type(failure)) as raised:
        with mic.virtual_mic(48000):
            pytest.fail("Monitor-only setup must not succeed")
    assert raised.value is failure
    assert calls[-1] == ("unload-module", "41")
    assert not loaded


def test_owned_endpoints_are_unique_and_cleaned(server, monkeypatch):
    calls, loaded = server
    names = []
    monkeypatch.setattr(mic, "wait_for_endpoints", names.append)
    for _ in range(2):
        events = []
        with mic.virtual_mic(48000, lambda *args: events.append(args)) as sink:
            assert names[-1] == sink
            assert f"source_name={sink}_capture" in loaded["42"][1]
            assert events == [(sink, ("41",)), (sink, ("41", "42"))]
        assert calls[-2:] == [("unload-module", "42"), ("unload-module", "41")]
        assert not loaded
    assert len(set(names)) == 2


def test_endpoint_visibility_failure_cleans_both_modules(server, monkeypatch):
    calls, loaded = server

    def fail(name):
        raise RuntimeError("invisible")

    monkeypatch.setattr(mic, "wait_for_endpoints", fail)
    with pytest.raises(RuntimeError, match="invisible"):
        with mic.virtual_mic(48000):
            pytest.fail("Invisible endpoints must not be used")
    assert calls[-2:] == [("unload-module", "42"), ("unload-module", "41")]
    assert not loaded


def test_recovery_never_unloads_reused_unrelated_ids(server):
    calls, loaded = server
    sink = "dpdfnet_mic_bridge_" + "a" * 32
    loaded["41"] = ("module-null-sink", f"sink_name={sink}")
    loaded["42"] = ("module-null-sink", "sink_name=user_audio")
    loaded["43"] = ("module-remap-source", f"master={sink}.monitor source_name=other")
    mic.cleanup_owned_endpoint(sink, ["41", "42", "43"])
    assert calls == [("unload-module", "41")]


def test_verifies_sink_and_capture_source(monkeypatch):
    calls = []

    def listing(kind):
        calls.append(kind)
        return [{"name": "owned" if kind == "sinks" else "owned_capture"}]

    monkeypatch.setattr(mic, "pulse_list", listing)
    mic.wait_for_endpoints("owned")
    assert calls == ["sinks", "sources"]


def test_module_ids_use_portable_short_listing(monkeypatch):
    def pactl(*args, operation):
        assert args == ("list", "short", "modules")
        return "1\tlibpipewire-module-rt\t{\n nice.level = -11\n}\n536870918\tmodule-null-sink\tsink_name=owned\t\n"

    monkeypatch.setattr(mic, "pactl", pactl)
    assert mic.loaded_modules() == {
        "1": ("libpipewire-module-rt", "{"),
        "536870918": ("module-null-sink", "sink_name=owned"),
    }


def test_virtual_sink_preserves_float_output_at_model_rate(server, monkeypatch):
    calls, loaded = server
    monkeypatch.setattr(mic, "wait_for_endpoints", lambda name: None)
    with mic.virtual_mic(16000):
        assert list(loaded) == ["41", "42"]
        assert "format=float32le" in calls[0]
        assert "rate=16000" in calls[0]
