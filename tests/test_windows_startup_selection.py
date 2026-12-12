from types import SimpleNamespace

import pytest

from dpdfnet_mic_bridge import desktop_process
from dpdfnet_mic_bridge.audio import inventory
from dpdfnet_mic_bridge.audio.inventory import AudioInventory, Device
from dpdfnet_mic_bridge.bridge import config

WASAPI = "Windows WASAPI"
VIRTUAL = "VB-Audio Virtual Cable"


def device(id, name, *, inputs=0, outputs=0, api=WASAPI, **metadata):
    return Device.from_info(
        api,
        dict(
            id=id,
            name=name,
            max_input_channels=inputs,
            max_output_channels=outputs,
            default_samplerate=48000.0,
            **metadata,
        ),
    )


MIC = device(1, "Microphone (USB)", inputs=1)
SPEAKERS = device(2, "Unrelated Headset", outputs=2)
PLAYBACK = device(3, "CABLE Input (VB-Audio Virtual Cable)", outputs=2)
MME = device(4, "CABLE Input (MME)", outputs=2, api="Windows MME")
A_IN = device(5, "CABLE-A Input (VB-Audio Cable A)", outputs=2)
A_OUT = device(6, "CABLE-A Output (VB-Audio Cable A)", inputs=2)
CAPTURE = device(7, "CABLE Output (VB-Audio Virtual Cable)", inputs=2)


def devices(*more):
    return AudioInventory([MIC, SPEAKERS, MME, *more], [WASAPI, "Windows MME"])


def route(snapshot, mic=1, output=None, source=None, realtime="off"):
    args = SimpleNamespace(
        model="dpdfnet8_48khz_hr",
        realtime=realtime,
        input=mic,
        output=output,
        source=source,
        latency="high",
    )
    return config.open_route(args, snapshot)


@pytest.fixture
def attempts(monkeypatch):
    calls = []

    def probe(mic, playback, rate, latency, realtime):
        assert mic.id == 1 and playback.id in (
            3,
            5,
            11,
        ), "Unrelated audio device was probed"
        assert (rate, latency) == (48000, "high")
        calls.append(playback.id)
        if playback.id == 3:
            raise RuntimeError("Unavailable output")
        return object(), 960, 1, 2

    monkeypatch.setattr(config, "open_stream", probe)
    return calls


def test_windows_desktop_tries_only_matching_cables_until_one_opens(attempts):
    result = route(devices(PLAYBACK, A_IN, A_OUT, CAPTURE), mic=None, source=MIC.key)
    assert attempts == [3, 5]
    assert (result.microphone.id, result.playback.id) == (1, 5)
    assert result.app_microphone_name == A_OUT.name


def test_windows_never_selects_cable_without_its_matching_capture(attempts):
    with pytest.raises(RuntimeError, match="capture endpoint matching"):
        route(devices(PLAYBACK, A_IN, CAPTURE))
    assert attempts == [3]


def test_windows_desktop_reports_missing_wasapi_cable(attempts):
    with pytest.raises(ValueError, match="No VB-CABLE render endpoint"):
        route(devices(CAPTURE))
    assert not attempts


@pytest.mark.parametrize("input_id", [1, None])
def test_windows_explicit_output_is_not_reselected(attempts, input_id):
    result = route(devices(PLAYBACK, CAPTURE, A_IN, A_OUT), mic=input_id, output=5)
    assert attempts == [5]
    assert result.playback.id == 5
    assert result.app_microphone_name == A_OUT.name


def test_windows_explicit_output_requires_its_own_capture(attempts):
    with pytest.raises(ValueError, match="capture endpoint matching"):
        route(devices(PLAYBACK, CAPTURE, A_IN), output=5)
    assert not attempts


@pytest.mark.parametrize(
    "output,reason", [(2, "not the VB-CABLE"), (4, "WASAPI"), (17, "not available")]
)
def test_invalid_pin_never_falls_back(attempts, output, reason):
    with pytest.raises(ValueError, match=reason):
        route(devices(A_IN, A_OUT), output=output)
    assert not attempts


@pytest.mark.parametrize("letter", "ABCD")
def test_real_vb_cable_families_are_recognized(letter):
    render = device(3, f"CABLE-{letter} Input (VB-Audio Cable {letter})", outputs=2)
    capture = device(7, f"CABLE-{letter} Output (VB-Audio Cable {letter})", inputs=2)
    assert render.playback == capture.recording == letter.casefold()
    assert render.recording is capture.playback is None
    assert devices(render, capture).pairs == {3: capture.name}


@pytest.mark.parametrize("automatic", [True, False])
@pytest.mark.parametrize("renamed", [True, False])
def test_renamed_cable_and_automatic_selection(monkeypatch, automatic, renamed):
    if renamed:
        meta = dict(
            manufacturer="VB-Audio Software",
            device_description=VIRTUAL,
            container_id="one",
        )
        render = device(3, "Studio Playback", outputs=2, **meta)
        capture = device(7, "Conference Capture", inputs=2, **meta)
    else:
        render = PLAYBACK
        capture = device(7, "CABLE Output (Voice Chat)", inputs=2)
    monkeypatch.setattr(config, "open_stream", lambda *_: (object(), 960, 1, 2))
    result = route(devices(render, capture), mic=None if automatic else 1)
    assert (result.microphone.id, result.playback.id) == (1, 3)
    assert result.app_microphone_name == capture.name
    assert render.playback == ""


@pytest.mark.parametrize(
    "duplicate", [PLAYBACK.name, "CABLE Input (VB-Audio Another Cable)"]
)
def test_ambiguous_playback_names_rejected_without_identity(attempts, duplicate):
    capture = device(7, "CABLE Output (Voice Chat)", inputs=2)
    with pytest.raises(RuntimeError, match="ambiguous"):
        route(devices(PLAYBACK, capture, device(8, duplicate, outputs=2)))
    assert not attempts


def test_duplicate_playback_names_can_use_distinct_container_identity(monkeypatch):
    snapshot = devices(
        device(3, PLAYBACK.name, outputs=2, container_id="one"),
        device(7, CAPTURE.name, inputs=2, container_id="one"),
        device(8, PLAYBACK.name, outputs=2, container_id="two"),
    )
    assert snapshot.pairs == {3: CAPTURE.name}
    monkeypatch.setattr(config, "open_stream", lambda *_: (object(), 960, 1, 2))
    result = route(snapshot)
    assert result.playback.id == 3
    assert result.app_microphone_name == CAPTURE.name


def test_conflicting_native_container_ids_reject_single_cable_pair(attempts):
    render = device(
        3,
        "Studio Playback",
        outputs=2,
        device_description=VIRTUAL,
        container_id="driver",
    )
    capture = device(
        7,
        "Conference Capture",
        inputs=2,
        device_description=VIRTUAL,
        container_id="other",
    )
    with pytest.raises(ValueError, match="missing or ambiguous"):
        route(devices(render, capture), output=3)
    assert not attempts


def test_driver_family_rejects_conflicting_renamed_capture_label(attempts):
    render = device(5, A_IN.name, outputs=2, device_description="VB-Audio Cable A")
    capture = device(
        6, "CABLE-A Output (renamed)", inputs=2, device_description="VB-Audio Cable B"
    )
    assert capture.recording is None
    with pytest.raises(ValueError, match="missing or ambiguous"):
        route(devices(render, capture), output=5)
    assert not attempts


@pytest.mark.parametrize(
    "render,capture,ready",
    [
        (A_IN, A_OUT, True),
        (A_IN, device(6, "CABLE-B Output (VB-Audio Cable B)", inputs=2), False),
        (
            device(
                3,
                "Studio Playback",
                outputs=2,
                device_description=VIRTUAL,
                container_id="same",
            ),
            device(
                7,
                "Conference Capture",
                inputs=2,
                device_description=VIRTUAL,
                container_id="same",
            ),
            True,
        ),
    ],
)
def test_desktop_discovery_uses_same_pairs_as_stream(
    monkeypatch, render, capture, ready
):
    monkeypatch.setattr("platform.system", lambda: "Windows")
    monkeypatch.setattr(
        inventory, "query_audio_inventory", lambda: devices(render, capture)
    )
    assert desktop_process.desktop_inventory() == {
        "microphones": [{"key": MIC.key, "name": MIC.name}],
        "driver_ready": ready,
    }


def test_bundled_windows_driver_pairs_standard_pin_even_when_named_speakers(
    monkeypatch, attempts
):
    # Both playback pins of VB-CABLE 3.3.1.7 share a container.
    speaker = "{DFF21CE1-F70F-11D0-B917-00A0C9223196}"
    line = "{DFF21FE3-F70F-11D0-B917-00A0C9223196}"
    cable = dict(
        matching_device_id="VBAudioVACWDM",
        container_id="00000000-0000-0000-ffff-ffffffffffff",
    )
    physical = device(
        9,
        "Speakers (USB)",
        outputs=2,
        matching_device_id="USB\\Class_01",
        jack_subtype=speaker,
    )
    extra = device(
        10,
        "CABLE In 16 Ch (VB-Audio Virtual Cable)",
        outputs=2,
        jack_subtype=line,
        **cable,
    )
    render = device(
        11,
        "Speakers (VB-Audio Virtual Cable)",
        outputs=2,
        device_description="Speakers",
        jack_subtype=speaker,
        **cable,
    )
    capture = device(12, CAPTURE.name, inputs=2, jack_subtype=line, **cable)

    monkeypatch.setattr("platform.system", lambda: "Windows")
    pins = [physical, extra, render, capture]
    monkeypatch.setattr(inventory, "query_audio_inventory", lambda: devices(*pins))
    assert desktop_process.desktop_inventory() == {
        "driver_ready": True,
        "microphones": [{"key": MIC.key, "name": MIC.name}],
    }
    assert physical.playback is extra.playback is None
    result = route(devices(*pins))
    assert attempts == [11]
    assert result.playback.id == 11
    assert result.app_microphone_name == capture.name
    pins.remove(render)
    assert not desktop_process.desktop_inventory()["driver_ready"]
    with pytest.raises(ValueError, match="No VB-CABLE render endpoint"):
        route(devices(*pins))


def test_key_survives_id_changes_but_not_ambiguous_devices(monkeypatch):
    monkeypatch.setattr(config, "open_stream", lambda *_: (object(), 960, 1, 2))
    other = device(21, MIC.name, inputs=1)
    moved = AudioInventory([other, PLAYBACK, CAPTURE], [WASAPI])
    assert route(moved, mic=None, source=MIC.key).microphone.id == 21
    with pytest.raises(RuntimeError, match="microphone changed"):
        route(devices(other, PLAYBACK, CAPTURE), mic=None, source=MIC.key)


@pytest.mark.parametrize(
    "mode, pro_audio", [("off", False), ("auto", True), ("strict", True)]
)
def test_probe_order_and_channel_fallback(monkeypatch, mode, pro_audio):
    import dpdfnet_mic_bridge

    attempts = []
    opened = object()

    def check(*params):
        attempts.append(params)
        if params[2:4] != (2, 1) or params[5] < 1440:
            raise RuntimeError("unsupported")
        return opened

    monkeypatch.setattr(
        dpdfnet_mic_bridge,
        "_native_audio",
        SimpleNamespace(AudioEngine=check),
        raising=False,
    )
    mic = device(9, "Mic", inputs=2)
    result = route(devices(mic, A_IN, A_OUT), mic=9, output=5, realtime=mode)
    assert result.engine is opened
    assert (result.block_size, result.input_channels, result.output_channels) == (
        1440,
        2,
        1,
    )
    assert attempts == [
        (9, 5, i, o, 48000, b, "high", pro_audio)
        for b in (960, 1440)
        for i in (1, 2)
        for o in (2, 1)
    ]
