"""Select a paired WASAPI route and probe only the devices that could be used."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from itertools import product
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .._native_audio import AudioEngine

from .. import CLI_NAME
from ..audio.inventory import AudioInventory, Device
from ..audio.stderr import silence_native_stderr
from ..models import model_native_sample_rate


@dataclass(frozen=True)
class Route:
    engine: AudioEngine
    microphone: Device
    playback: Device
    app_microphone_name: str
    sample_rate: int
    block_size: int
    input_channels: int
    output_channels: int


def channels(maximum: int, *, output: bool) -> tuple[int, ...]:
    # Prefer mono capture, stereo playback, then the device's native width.
    preferred = (2, 1) if output else (1, 2)
    return tuple(dict.fromkeys(c for c in (*preferred, maximum) if 0 < c <= maximum))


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
                        mic.id, render.id, ins, outs, rate, block, latency, realtime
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
    rate = model_native_sample_rate(args.model)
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
                    mic, render, rate, args.latency, args.realtime != "off"
                )
            except RuntimeError as exc:
                failures.append(str(exc))
                continue
            return Route(engine, mic, render, capture, rate, block, ins, outs)
    raise RuntimeError(
        "No matching WASAPI VB-CABLE output could open a full-duplex stream.\n"
        + "\n".join(failures)
    )
