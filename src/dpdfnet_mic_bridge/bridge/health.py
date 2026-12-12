"""One fixed block duration per stream. Only state changes reach the desktop."""

from collections import deque
from contextlib import contextmanager
import math
import queue
import threading
import time

WINDOW_SECONDS = 5.0
STALL_SECONDS = 5.0
RECOVERY_RTF = 0.95
DEADLINE_MISS_FRACTION = 0.25
RECOVERY_MISS_FRACTION = 0.10
MIN_OVERLOAD_SAMPLES = 5


class InferenceHealth:
    def __init__(self, block_seconds: float, publish):
        self._lock = threading.Lock()
        self._publish = publish
        self._block = block_seconds
        self._window = math.ceil(WINDOW_SECONDS / block_seconds)
        self._samples = deque()
        self._total = 0.0
        self._misses = 0
        self._started = None
        self._previous_faults = None
        self._first_fault = self._last_fault = None
        self._slow = self._starved = self._degraded = False
        self._sequence = 0
        self._rtf = 1.0

    def _update(self):
        degraded = self._slow or self._starved
        if degraded != self._degraded:
            self._degraded = degraded
            self._sequence += 1
            state = "degraded" if degraded else "healthy"
            self._publish((state, self._rtf, self._sequence))

    def begin_inference(self):
        with self._lock:
            self._started = time.monotonic()

    def observe(self, elapsed: float):
        with self._lock:
            self._started = None
            if len(self._samples) == self._window:
                old = self._samples.popleft()
                self._total -= old
                self._misses -= old > self._block
            self._samples.append(elapsed)
            self._total += elapsed
            self._misses += elapsed > self._block

            count = len(self._samples)
            self._rtf = self._total / (count * self._block)
            misses = self._misses / count
            # Severe overload can consume five seconds before the audio window
            # fills. A single cold-start spike is not repeated overload.
            if (
                count >= MIN_OVERLOAD_SAMPLES
                and self._total >= WINDOW_SECONDS
                and self._rtf > 1
            ) or (count == self._window and misses >= DEADLINE_MISS_FRACTION):
                self._slow = True
            elif (
                count == self._window
                and self._rtf < RECOVERY_RTF
                and misses < RECOVERY_MISS_FRACTION
            ):
                self._slow = False
            self._update()

    def observe_output_faults(self, total: int, *, now: float | None = None):
        if now is None:
            now = time.monotonic()
        with self._lock:
            previous = self._previous_faults
            self._previous_faults = total
            if previous is None or total < previous:
                # Include startup priming in the baseline.
                self._first_fault = self._last_fault = None
            elif total > previous:
                if self._last_fault is None or now - self._last_fault > 1:
                    self._first_fault = now
                self._last_fault = now
                if now - self._first_fault >= WINDOW_SECONDS:
                    self._starved = True
            elif (
                self._last_fault is not None
                and now - self._last_fault >= WINDOW_SECONDS
            ):
                self._starved = False
                self._first_fault = self._last_fault = None
            self._update()

    def check_stall(self):
        with self._lock:
            if (
                self._started is not None
                and not self._slow
                and time.monotonic() - self._started >= STALL_SECONDS
            ):
                self._slow = True
                audio = len(self._samples) * self._block
                self._rtf = max(1.0, STALL_SECONDS / max(audio, 0.02))
                self._update()


@contextmanager
def monitor(block_seconds, on_health):
    if on_health is None:
        yield None
        return

    # The same thread reports transitions and detects hung inference. Neither
    # the inference worker nor the engine supervisor writes to the desktop pipe.
    events = queue.SimpleQueue()
    health = InferenceHealth(block_seconds, events.put)

    def forward():
        while True:
            try:
                event = events.get(timeout=0.1)
            except queue.Empty:
                health.check_stall()
                continue
            if event is None:
                return
            on_health(*event)

    thread = threading.Thread(target=forward, name="desktop-health", daemon=True)
    thread.start()
    try:
        yield health
    finally:
        events.put(None)
        thread.join(timeout=1)
