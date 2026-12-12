"""One Windows device snapshot, shared by discovery, diagnostics and streaming."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
from itertools import product
import os
import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .._native_audio import AudioEngine

from .. import CLI_NAME
from ..models import SAMPLE_RATE
from .tags import device_tags, vb_cable_family

HOST_APIS = {
    "wasapi": "Windows WASAPI",
    "mme": "MME",
    "directsound": "Windows DirectSound",
    "wdm-ks": "Windows WDM-KS",
    "all": "all PortAudio host APIs",
}


@contextmanager
def silence_native_stderr():
    # PortAudio writes directly to fd 2 when probing unsupported devices.
    try:
        fd = sys.stderr.fileno()
        saved = os.dup(fd)
    except (AttributeError, OSError, ValueError):
        yield
        return
    try:
        with open(os.devnull, "wb") as null:
            os.dup2(null.fileno(), fd)
        try:
            yield
        finally:
            os.dup2(saved, fd)
    finally:
        os.close(saved)


def channels(maximum: int, *, output: bool) -> tuple[int, ...]:
    # Prefer mono capture, stereo playback, then the device's native width.
    preferred = (2, 1) if output else (1, 2)
    return tuple(dict.fromkeys(c for c in (*preferred, maximum) if 0 < c <= maximum))


def api_key(name: str) -> str:
    normalized = name.casefold().replace("_", "-").replace(" ", "-")
    return next((key for key in HOST_APIS if normalized.endswith(key)), normalized)


def stable_device_key(api: str, info: dict) -> str:
    # Numeric IDs can change between discovery and the worker launch.
    signature = "|".join(
        (
            api.casefold().strip(),
            info["name"].casefold().strip(),
            str(info["max_input_channels"]),
            str(info["max_output_channels"]),
            str(info["default_samplerate"]),
        )
    )
    return "portaudio:" + hashlib.sha256(signature.encode()).hexdigest()[:24]


@dataclass(frozen=True)
class Device:
    id: int
    name: str
    api: str
    inputs: int
    outputs: int
    rate: float
    key: str
    tags: frozenset[str]
    playback: str | None
    recording: str | None
    container: str

    @classmethod
    def from_info(cls, api: str, info: dict) -> Device:
        playback = vb_cable_family(info, "input")
        recording = vb_cable_family(info, "output")
        return cls(
            info["id"],
            info["name"],
            api_key(api),
            info["max_input_channels"],
            info["max_output_channels"],
            info["default_samplerate"],
            stable_device_key(api, info),
            device_tags(info["name"], playback is not None or recording is not None),
            playback,
            recording,
            info.get("container_id", "").casefold(),
        )

    @property
    def auto_input(self) -> bool:
        return (
            self.api == "wasapi"
            and self.inputs > 0
            and bool(self.tags & {"mic", "interface", "bluetooth", "headphones"})
            and not self.tags & {"virtual", "monitor", "dummy", "hdmi"}
        )

    @property
    def input_rank(self) -> tuple[int, int]:
        score = 40 * ("mic" in self.tags) + 20 * ("interface" in self.tags)
        if self.tags & {"headphones", "speakers", "bluetooth"}:
            score -= 25
        if self.inputs <= 2:
            score += 5
        if "primary sound capture driver" in self.name.casefold():
            score -= 30
        return -score, self.id


class AudioInventory:
    def __init__(self, devices: list[Device], hostapi_names: list[str], session=None):
        # Keep the PortAudio session alive from enumeration through stream open.
        self.session = session
        self.devices = devices
        self.apis = {api_key(name) for name in hostapi_names}
        self.wasapi = [d for d in devices if d.api == "wasapi"]
        self.renders = [d for d in self.wasapi if d.playback is not None]
        self.pairs: dict[int, str] = {}
        for render in self.renders:
            peers = [d for d in self.renders if d.playback == render.playback]
            captures = [d for d in self.wasapi if d.recording == render.playback]
            # A conflicting native identity must never fall back to a name match.
            if render.container and any(d.container for d in captures):
                peers = [d for d in peers if d.container == render.container]
                captures = [d for d in captures if d.container == render.container]
            if len(peers) == len(captures) == 1:
                self.pairs[render.id] = captures[0].name

    def pinned(self, device_id: int, role: str) -> Device:
        for device in self.devices:
            if device.id == device_id:
                if device.api != "wasapi":
                    raise ValueError(
                        f"Choose a WASAPI {role} device. ID {device_id} uses {device.api}."
                    )
                return device
        raise ValueError(
            f"{role.title()} device ID {device_id} is not available. Run `{CLI_NAME} devices` for current IDs."
        )


def query_audio_inventory() -> AudioInventory:
    from .. import _native_audio

    try:
        with silence_native_stderr():
            snapshot = _native_audio.query_audio_inventory()
    except Exception as exc:
        raise RuntimeError(
            "Could not query audio devices. Check Windows sound settings and VB-CABLE.\n"
            f"Details: {exc}"
        ) from exc
    apis = snapshot["hostapi_names"]
    return AudioInventory(
        [Device.from_info(apis[item["hostapi"]], item) for item in snapshot["devices"]],
        apis,
        snapshot["session"],
    )


@dataclass(frozen=True)
class Route:
    engine: AudioEngine
    microphone: Device
    playback: Device
    app_microphone_name: str
    block_size: int
    input_channels: int
    output_channels: int


def open_stream(mic: Device, render: Device, rate: int, latency: str, realtime: bool):
    from .. import _native_audio

    widths = list(
        product(
            channels(mic.inputs, output=False), channels(render.outputs, output=True)
        )
    )
    with silence_native_stderr():
        for ms in range(20, 101, 10):
            block = round(rate * ms / 1000)
            failures = []
            for ins, outs in widths:
                try:
                    # Keep the first successfully opened stream. It is idle
                    # until start(), including during model initialization.
                    engine = _native_audio.AudioEngine(
                        (mic.id, ins), (render.id, outs), rate, block, latency, realtime
                    )
                except RuntimeError as exc:
                    failures.append(f"{ins}ch in / {outs}ch out -> {exc}")
                else:
                    return engine, block, ins, outs
    raise RuntimeError(
        f"Could not open {mic.name} and {render.name} at {rate} Hz with up to 100 ms blocks.\n"
        + "\n".join(failures)
    )


def open_route(args: argparse.Namespace, inventory: AudioInventory) -> Route:
    if args.source is not None:
        inputs = [d for d in inventory.wasapi if d.inputs and d.key == args.source]
        if len(inputs) != 1:
            raise RuntimeError(
                "The selected microphone changed. Refresh the microphone list and retry."
            )
    elif args.input is not None:
        inputs = [inventory.pinned(args.input, "input")]
    else:
        inputs = sorted(
            (d for d in inventory.wasapi if d.auto_input), key=lambda d: d.input_rank
        )
    if not inputs:
        raise ValueError(
            f"No microphone was found automatically. Run `{CLI_NAME} devices` and select --input."
        )
    if not inputs[0].inputs or "monitor" in inputs[0].tags:
        raise ValueError(f"Select a microphone input instead of {inputs[0].name}.")

    if args.output is not None:
        render = inventory.pinned(args.output, "output")
        if render not in inventory.renders:
            raise ValueError(
                f"{render.name} is not the VB-CABLE render endpoint. Choose CABLE Input."
            )
        outputs = [render]
    else:
        outputs = inventory.renders
    if not outputs:
        raise ValueError(
            "No VB-CABLE render endpoint is available. Check CABLE Input in Windows sound settings, then Refresh."
        )

    failures = []
    for render in outputs:
        capture = inventory.pairs.get(render.id)
        if capture is None:
            error = f"VB-CABLE capture endpoint matching '{render.name}' is missing or ambiguous."
            if args.output is not None:
                raise ValueError(error)
            failures.append(error)
            continue
        for mic in inputs:
            try:
                engine, block, ins, outs = open_stream(
                    mic, render, SAMPLE_RATE, args.latency, args.realtime != "off"
                )
            except RuntimeError as exc:
                failures.append(str(exc))
                continue
            return Route(engine, mic, render, capture, block, ins, outs)
    raise RuntimeError(
        "No matching WASAPI VB-CABLE output could open a full-duplex stream.\n"
        + "\n".join(failures)
    )
