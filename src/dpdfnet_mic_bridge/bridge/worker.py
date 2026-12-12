"""Background DPDFNet enhancement worker for the native audio engine."""

from __future__ import annotations

import collections
import threading
import time
from typing import Any

import numpy as np

from ..realtime_env.windows import worker_tuning
from .health import InferenceHealth
from . import sanitize


class EnhancementWorker(threading.Thread):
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
        realtime: str = "off",
        health: InferenceHealth | None = None,
    ) -> None:
        super().__init__(name="dpdfnet-enhancer", daemon=True)
        self.engine = engine
        self.enhancer = enhancer
        self.rate = sample_rate
        self.block_size = block_size
        self._block_seconds = block_size / sample_rate
        self.realtime = realtime
        self.health = health
        self.block = np.empty(block_size, dtype=np.float32)
        self.scratch = np.zeros(block_size + 1, dtype=np.float32)
        self.stopping = threading.Event()
        self.failure = None
        self._warnings = ()

        self.input_blocks = 0
        self.input_frames = 0
        self.empty_output_blocks = 0
        self.output_frames = 0
        self.output_write_failures = 0
        self.deadline_misses = 0

        self.process_total_seconds = 0.0
        self.process_max_seconds = 0.0
        self.process_last_seconds = 0.0
        self._rolling_times = collections.deque(maxlen=100)

    def stop(self, *, timeout: float = 2.0) -> bool:
        self.stopping.set()
        self.join(timeout)
        return not self.is_alive()

    def warning_lines(self) -> list[str]:
        pairs = (
            ("worker_empty_outputs", self.empty_output_blocks),
            ("worker_output_write_failures", self.output_write_failures),
            ("worker_deadline_misses", self.deadline_misses),
        )
        lines = [f"{name}={count}" for name, count in pairs if count]
        lines.extend(
            f"realtime_worker=realtime_worker: {line}" for line in self._warnings
        )
        return lines

    def metrics_line(self) -> str:
        recent = tuple(self._rolling_times)
        avg = sum(recent) / max(1, len(recent))
        overall = self.process_total_seconds / max(1, self.input_blocks)
        return (
            f"DPDFNet block={self.process_last_seconds*1000:.2f}ms "
            f"avg={avg*1000:.2f}ms max={max(recent,default=0)*1000:.2f}ms "
            f"all_avg={overall*1000:.2f}ms all_max={self.process_max_seconds*1000:.2f}ms "
            f"deadline={self._block_seconds*1000:.2f}ms "
            f"miss={self.deadline_misses} rtf={avg/self._block_seconds:.2f}"
        )

    def run(self):
        try:
            with worker_tuning(self.realtime) as tuning:
                self._warnings = tuning.warnings
                self._stream()
        except Exception as exc:
            if not self.stopping.is_set():
                self.failure = exc

    def _stream(self):
        engine = self.engine
        size = self.block_size
        block, scratch = self.block, self.scratch
        target = engine.target_output_queue_frames()
        for offset in range(0, target, size):
            if self.stopping.is_set() or not engine.write_output(
                scratch[: min(size, target - offset)]
            ):
                break

        while not self.stopping.is_set():
            if not engine.read_input_into(block, 100):
                if not engine.is_active():
                    return
                continue

            sanitize(block)
            self.input_frames += size
            if self.health:
                self.health.begin_inference()
            start = time.perf_counter()
            output = self.enhancer.process(block, sample_rate=self.rate)
            self._record_process_time(time.perf_counter() - start)
            if not output.size:
                self.empty_output_blocks += 1
                continue

            # Supply the causal model's missing first hop once. Otherwise queue
            # correction stretches the first seconds of speech by one sample per block.
            if self.input_blocks == 1 and output.size < size:
                scratch[size - output.size : size] = output
                output = scratch[:size]

            # Correct clock drift by at most one sample per block. The native
            # callback clamps and sanitizes samples as it expands mono.
            depth = engine.output_queue_depth()
            if depth > target + size and output.size > 1:
                output = output[1:]
            elif depth + output.size < target:
                scratch[: output.size] = output
                scratch[output.size] = output[-1]
                output = scratch[: output.size + 1]

            self.output_frames += output.size
            if self.stopping.is_set():
                return
            if not engine.write_output(output):
                if not engine.is_active():
                    return
                self.output_write_failures += 1

    def _record_process_time(self, elapsed: float) -> None:
        self.input_blocks += 1
        self.process_total_seconds += elapsed
        self.process_last_seconds = elapsed
        self.process_max_seconds = max(self.process_max_seconds, elapsed)
        self._rolling_times.append(elapsed)
        if elapsed > self._block_seconds:
            self.deadline_misses += 1
        if self.health:
            self.health.observe(elapsed)
