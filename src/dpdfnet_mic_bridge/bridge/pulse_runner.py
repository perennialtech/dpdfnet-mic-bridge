"""Linux desktop and command-line audio over PulseAudio or PipeWire-Pulse."""

from __future__ import annotations

import threading
import time
from typing import Callable

import numpy as np

from ..audio.pulse import pulse_stream, select_microphone
from ..audio.virtual_mic import virtual_mic
from ..models import load_enhancer, model_native_sample_rate
from .health import monitor
from . import sanitize


def run_pulse_bridge(
    args,
    stop: threading.Event,
    on_ready=None,
    on_endpoints=None,
    on_health: Callable[[str, float, int], None] | None = None,
) -> int:
    if args.input is not None and getattr(args, "source", None) is not None:
        raise ValueError("Choose either --input or --source, not both.")
    microphone = select_microphone(args.input, getattr(args, "source", None))
    rate = model_native_sample_rate(args.model)
    block_size = rate // 50
    print(f"Input: {microphone.get('description', microphone['name'])}", flush=True)
    print("Loading bundled model...", flush=True)
    if args.realtime != "off":
        from ..realtime_env import linux

        linux.apply_process_priority(args.realtime)
    enhancer = load_enhancer(args.model, verbose=args.verbose)
    if args.realtime != "off":
        linux.lock_memory_after_model_load(args.realtime)
    if stop.is_set():
        return 0
    with (
        virtual_mic(rate, on_endpoints) as sink,
        pulse_stream(microphone["name"], sink, rate, stop) as audio,
        monitor(block_size / rate, on_health) as health,
    ):
        ready = False
        block = np.empty(block_size, dtype="<f4")
        raw = memoryview(block).cast("B")
        while audio.read_into(raw):
            sanitize(block)
            if health:
                health.begin_inference()
                start = time.perf_counter()
            enhanced = enhancer.process(block, sample_rate=rate)
            if health:
                health.observe(time.perf_counter() - start)
            if not enhanced.size:
                continue
            sanitize(enhanced)
            audio.write(memoryview(enhanced).cast("B"))
            if not ready:
                print(
                    "Streaming. Select DPDFNet_Mic in your calling app.",
                    flush=True,
                )
                if on_ready:
                    on_ready()
                ready = True
        print("Stopped cleanly.", flush=True)
        return 0
