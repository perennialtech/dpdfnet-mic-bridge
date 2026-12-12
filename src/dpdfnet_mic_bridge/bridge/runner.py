"""Stream through PulseAudio on Linux or the native WASAPI engine on Windows."""

from __future__ import annotations

import argparse
import platform
import threading
import time
from typing import Callable

from ..models.loading import load_enhancer
from ..realtime_env.runtime import RealtimeRuntimeManager
from ..realtime_env.types import RuntimeTuningRequest


def _check_callback(stats: dict, mode: str):
    if stats["null_callback_count"]:
        raise RuntimeError("Native audio callback received a null buffer.")
    if stats["oversized_callback_count"]:
        raise RuntimeError("Native audio callback received an oversized buffer.")
    if mode == "strict" and stats["callback_realtime_status"] == "failed":
        raise RuntimeError(
            f"Native callback realtime setup failed (error {stats['callback_realtime_error_code']})."
        )


def run_bridge(
    args: argparse.Namespace,
    stop_event=None,
    on_ready=None,
    on_endpoints=None,
    on_health: Callable[[str, float, int], None] | None = None,
) -> int:
    stop_event = stop_event or threading.Event()
    system = platform.system()
    if system == "Linux":
        if getattr(args, "output", None) is not None:
            raise ValueError(
                "Linux creates DPDFNet_Mic automatically. Remove --output and use the input ID from devices."
            )
        from .pulse_runner import run_pulse_bridge

        return run_pulse_bridge(args, stop_event, on_ready, on_endpoints, on_health)
    if system != "Windows":
        raise RuntimeError("The bridge supports Windows and Linux.")

    from ..audio.inventory import query_audio_inventory
    from ..audio.stderr import silence_native_stderr
    from .config import open_route
    from .worker import EnhancementWorker

    request = RuntimeTuningRequest(mode=args.realtime)
    with RealtimeRuntimeManager(request) as realtime:
        tuning = realtime.apply_process_tuning()
        realtime.strict_raise_if_needed(tuning, "process realtime setup")
        print("Checking microphone and virtual cable route...", flush=True)
        route = open_route(args, query_audio_inventory())
        engine = route.engine
        mic, playback = route.microphone, route.playback
        input_auto = args.input is None and args.source is None
        block_ms = route.block_size * 1000 / route.sample_rate
        print(f"\nMic bridge\n  model  {args.model} @ {route.sample_rate} Hz")
        print(
            f"  audio  Windows WASAPI, {route.block_size} frames / {block_ms:.3f} ms (auto), latency {args.latency}"
        )
        print(
            f"  in     {mic.name} (id {mic.id}, {route.input_channels}ch, {'auto' if input_auto else 'manual'})"
        )
        print(
            f"  out    {playback.name} (id {playback.id}, {route.output_channels}ch, {'auto' if args.output is None else 'manual'})"
        )
        print(f"  rt     {args.realtime}")
        for action in tuning.actions:
            if action.status in ("applied", "failed"):
                print(f"         {action.id} {action.status}")
        print(f"  app    select '{route.app_microphone_name}' as the microphone")
        if mic.recording is not None or mic.playback is not None:
            print("  warn   input looks like a VB-CABLE endpoint")
        for warning in tuning.warnings:
            print(f"  warn   {warning}")

        try:
            print("Loading model...", flush=True)
            start = time.perf_counter()
            try:
                enhancer = load_enhancer(args.model, verbose=args.verbose)
            except Exception as exc:
                raise RuntimeError(
                    f"Could not load DPDFNet model '{args.model}'.\nDetails: {exc}"
                ) from exc
            print(f"Model ready ({time.perf_counter()-start:.2f}s).")
            if stop_event.is_set():
                return 0

            worker = EnhancementWorker(
                engine,
                enhancer,
                sample_rate=route.sample_rate,
                block_size=route.block_size,
                realtime_request=request,
                on_health=on_health,
            )
            print("Starting native audio...", flush=True)
            with silence_native_stderr():
                engine.start()
            worker.start()
            try:
                print("Streaming." if on_ready else "Streaming. Ctrl+C stops.")
                if on_ready:
                    on_ready(route.app_microphone_name)
                next_metrics = 0.0
                while not stop_event.is_set():
                    if worker.failure is not None:
                        break
                    active = engine.is_active()
                    stats = engine.stats()
                    _check_callback(stats, args.realtime)
                    if not active:
                        raise RuntimeError(
                            "The audio stream stopped unexpectedly. Check devices and retry."
                        )
                    worker.observe_output_faults(stats)
                    if on_ready is None and time.perf_counter() >= next_metrics:
                        print("\r" + worker.metrics_line(), end="", flush=True)
                        next_metrics = time.perf_counter() + 0.25
                    stop_event.wait(0.1)
            except KeyboardInterrupt:
                print("\nStopping...")
            finally:
                stopped = worker.stop()
        finally:
            engine.stop()

        if not stopped:
            raise RuntimeError("The enhancement worker did not stop within 2 seconds.")
        if worker.failure is not None:
            raise RuntimeError(
                f"The enhancement worker stopped unexpectedly.\nDetails: {worker.failure}"
            ) from worker.failure

        stats = engine.stats()
        _check_callback(stats, args.realtime)
        callback = stats.pop("callback_realtime_status")
        error = stats.pop("callback_realtime_error_code")
        warnings = [f"{name}={count}" for name, count in stats.items() if count]
        if callback in ("failed", "pending"):
            warnings.append(f"native_callback_realtime={callback} error_code={error}")
        warnings.extend(worker.warning_lines())
        warnings.extend(tuning.warnings)
        if warnings:
            print("\nAudio warnings: " + ", ".join(warnings))
            command = f"dpdfnet-mic-bridge run --model {args.model} --input {mic.id} --latency {args.latency}"
            if args.output is not None:
                command += f" --output {playback.id}"
            print(
                f"Block sizing is automatic ({route.block_size} frames / {block_ms:.3f} ms). Retry with:\n  {command}"
            )
        else:
            print("\nStopped cleanly.")
        return 0
