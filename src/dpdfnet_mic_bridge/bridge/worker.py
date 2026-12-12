"""Background DPDFNet enhancement worker for the native audio engine."""

from __future__ import annotations

import collections
import threading
import time
from typing import Any, Callable

import numpy as np

from ..realtime_env.errors import RealtimeSetupError
from ..realtime_env.threading import (
    close_thread_realtime_context,
    configure_realtime_worker_thread,
)
from ..realtime_env.types import RuntimeTuningRequest, ThreadTuningResult
from .health import HealthWatchdog, InferenceHealth


class EnhancementWorker:
    """
    Pull complete mono input blocks from the native engine, run DPDFNet, and
    push enhanced mono samples back to the native engine.
    """

    def __init__(
        self,
        engine: Any,
        enhancer: Any,
        *,
        sample_rate: int,
        block_size: int,
        realtime_request: RuntimeTuningRequest | None = None,
        read_timeout_ms: int = 100,
        on_health: Callable[[str, float, int], None] | None = None,
    ) -> None:
        self._engine = engine
        self._enhancer = enhancer
        self._sample_rate = sample_rate
        self._block_size = block_size
        self._read_timeout_ms = read_timeout_ms
        self._block_seconds = float(block_size) / float(sample_rate)
        self._realtime_request = realtime_request or RuntimeTuningRequest(mode="off")
        self._health = InferenceHealth() if on_health is not None else None
        self._on_health = on_health
        self._watchdog = HealthWatchdog(self._health, on_health)

        self._input_buffer = np.empty(block_size, dtype=np.float32)
        self._scratch = np.zeros(block_size + 1, dtype=np.float32)

        self._stop = threading.Event()
        self.failure: BaseException | None = None
        self._thread: threading.Thread | None = None
        self._thread_tuning_result: ThreadTuningResult | None = None

        self.input_blocks = 0
        self.input_frames = 0
        self.empty_output_blocks = 0
        self.output_frames = 0
        self.output_write_failures = 0
        self.deadline_misses = 0

        self.process_blocks = 0
        self.process_total_seconds = 0.0
        self.process_max_seconds = 0.0
        self.process_last_seconds = 0.0
        self._rolling_times = collections.deque(maxlen=100)

    def start(self) -> None:
        if self._thread is not None:
            raise RuntimeError("EnhancementWorker.start() called more than once.")

        self._watchdog.start()
        self._thread = threading.Thread(
            target=self._run,
            name="dpdfnet-enhancer",
            daemon=True,
        )
        self._thread.start()

    def stop(self, *, timeout: float = 2.0) -> bool:
        self._stop.set()
        thread = self._thread
        try:
            if thread is not None:
                thread.join(timeout=timeout)
                return not thread.is_alive()
            return True
        finally:
            self._watchdog.stop()

    def observe_output_faults(self, stats: dict) -> None:
        if self._health is None or self._on_health is None:
            return
        total = (
            stats["output_underrun_blocks"]
            + stats["output_ring_dropped_blocks"]
            + stats["output_stale_dropped_blocks"]
        )
        transition = self._health.observe_output_faults(total)
        if transition is not None:
            self._on_health(*transition)

    def warning_lines(self) -> list[str]:
        pairs = (
            ("worker_empty_outputs", self.empty_output_blocks),
            ("worker_output_write_failures", self.output_write_failures),
            ("worker_deadline_misses", self.deadline_misses),
        )
        lines = [f"{name}={count}" for name, count in pairs if count]
        if self._thread_tuning_result is not None:
            lines.extend(
                f"realtime_worker={line}"
                for line in self._thread_tuning_result.warning_lines
            )
        return lines

    def metrics_line(self) -> str:
        recent = tuple(self._rolling_times)
        avg = sum(recent) / max(1, len(recent))
        overall = self.process_total_seconds / max(1, self.process_blocks)
        return (
            f"DPDFNet block={self.process_last_seconds*1000:.2f}ms "
            f"avg={avg*1000:.2f}ms max={max(recent,default=0)*1000:.2f}ms "
            f"all_avg={overall*1000:.2f}ms all_max={self.process_max_seconds*1000:.2f}ms "
            f"deadline={self._block_seconds*1000:.2f}ms "
            f"miss={self.deadline_misses} rtf={avg/self._block_seconds:.2f}"
        )

    def _run(self) -> None:
        try:
            self._thread_tuning_result = configure_realtime_worker_thread(
                self._realtime_request
            )
            if (
                self._realtime_request.mode == "strict"
                and not self._thread_tuning_result.ok
            ):
                detail = "\n".join(
                    f"  - {line}" for line in self._thread_tuning_result.warning_lines
                )
                raise RealtimeSetupError(
                    "worker thread realtime setup failed in strict realtime mode."
                    + (f"\n{detail}" if detail else "")
                )

            target = self._engine.target_output_queue_frames()
            for start in range(0, target, self._block_size):
                if self._stop.is_set() or not self._engine.write_output(
                    self._scratch[: min(self._block_size, target - start)]
                ):
                    break

            while not self._stop.is_set():
                have_input = self._engine.read_input_into(
                    self._input_buffer,
                    self._read_timeout_ms,
                )

                if not have_input:
                    if self._stop.is_set() or not self._engine.is_active():
                        return
                    continue

                np.nan_to_num(
                    self._input_buffer, copy=False, nan=0.0, posinf=0.0, neginf=0.0
                )
                np.clip(self._input_buffer, -1.0, 1.0, out=self._input_buffer)

                self.input_blocks += 1
                self.input_frames += int(self._input_buffer.size)

                if self._health is not None:
                    self._health.begin_inference()
                start = time.perf_counter()
                enhanced = self._enhancer.process(
                    self._input_buffer,
                    sample_rate=self._sample_rate,
                )
                elapsed = time.perf_counter() - start
                self._record_process_time(elapsed)

                output_block = np.ascontiguousarray(enhanced, dtype=np.float32).reshape(
                    -1
                )
                if output_block.size == 0:
                    self.empty_output_blocks += 1
                    continue

                if self.input_blocks == 1 and output_block.size < self._block_size:
                    # The causal model buffers one hop. Supply that initial
                    # silence once so queue correction doesn't duplicate a
                    # sample in every block for the first 9.6 seconds.
                    self._scratch[
                        self._block_size - output_block.size : self._block_size
                    ] = output_block
                    output_block = self._scratch[: self._block_size]

                # The callback clamps and sanitizes output as it expands mono.
                # A ring write accepts the full corrected block atomically.
                depth = self._engine.output_queue_depth()
                if depth > target + self._block_size and output_block.size > 1:
                    output_block = output_block[1:]
                elif depth + output_block.size < target:
                    size = output_block.size
                    self._scratch[:size] = output_block
                    self._scratch[size] = output_block[-1]
                    output_block = self._scratch[: size + 1]

                self.output_frames += output_block.size
                if self._stop.is_set():
                    return
                if not self._engine.write_output(output_block):
                    if not self._engine.is_active():
                        return
                    self.output_write_failures += 1

        except Exception as exc:
            if not self._stop.is_set():
                self.failure = exc
        finally:
            close_thread_realtime_context()

    def _record_process_time(self, elapsed: float) -> None:
        self.process_blocks += 1
        self.process_total_seconds += elapsed
        self.process_last_seconds = elapsed
        self.process_max_seconds = max(self.process_max_seconds, elapsed)
        self._rolling_times.append(elapsed)
        if elapsed > self._block_seconds:
            self.deadline_misses += 1
        if self._health is not None:
            transition = self._health.finish_inference(elapsed, self._block_seconds)
            if transition is not None and self._on_health is not None:
                self._on_health(*transition)
