from types import SimpleNamespace
from contextlib import nullcontext
import threading

import numpy as np

from dpdfnet_mic_bridge.bridge.health import InferenceHealth
from dpdfnet_mic_bridge.bridge.worker import EnhancementWorker


def test_overload_notifies_once_until_sustained_recovery():
    events = []
    monitor = InferenceHealth(0.02, events.append)
    expected = []
    for elapsed, state in [(0.03, "degraded"), (0.005, "healthy"), (0.03, "degraded")]:
        for _ in range(320):
            monitor.observe(elapsed)
        expected.append(state)
        assert [event[0] for event in events] == expected


def test_severe_overload_does_not_wait_for_five_seconds_of_processed_audio():
    events = []
    monitor = InferenceHealth(0.02, events.append)
    for _ in range(30):
        monitor.observe(0.2)
    assert [event[0] for event in events] == ["degraded"]


def test_occasional_spikes_do_not_trigger_overload():
    events = []
    monitor = InferenceHealth(0.02, events.append)
    for i in range(1000):
        monitor.observe(0.035 if i % 10 == 0 else 0.007)
    assert not events


def test_worker_reports_health_without_changing_existing_deadline_metrics():
    events = []
    worker = EnhancementWorker(
        engine=None,
        enhancer=None,
        sample_rate=48000,
        block_size=960,
        health=InferenceHealth(0.02, events.append),
    )
    for _ in range(320):
        worker._record_process_time(0.030)
    assert worker.deadline_misses == 320
    assert len(events) == 1
    assert events[0][0] == "degraded"
    assert events[0][1] > 1


def test_default_linux_route_emits_health_transitions(monkeypatch):
    from dpdfnet_mic_bridge.bridge import pulse_runner

    stop = threading.Event()
    audio = bytearray(960 * 4)

    class Transport:
        count = 0

        def read_into(self, buffer):
            assert len(buffer) == len(audio)
            self.count += 1
            if self.count > 640:
                stop.set()
                return None
            buffer[:] = audio
            return True

        def write(self, data):
            assert len(data) == len(audio)

    transport = Transport()
    durations = [0.030] * 320 + [0.005] * 320
    calls = iter(value for duration in durations for value in (0, duration))
    monkeypatch.setattr(
        pulse_runner, "time", SimpleNamespace(perf_counter=lambda: next(calls))
    )
    monkeypatch.setattr(pulse_runner, "select_microphone", lambda *_: {"name": "test"})
    monkeypatch.setattr(pulse_runner, "model_native_sample_rate", lambda _: 48000)
    monkeypatch.setattr(
        pulse_runner,
        "load_enhancer",
        lambda *_, **__: SimpleNamespace(process=lambda block, **__: block),
    )
    monkeypatch.setattr(
        pulse_runner,
        "virtual_mic",
        lambda *_: nullcontext("virtual"),
    )
    monkeypatch.setattr(pulse_runner, "pulse_stream", lambda *_: nullcontext(transport))
    transitions = []
    result = pulse_runner.run_pulse_bridge(
        SimpleNamespace(
            input=None, source="test", model="test", realtime="off", verbose=False
        ),
        stop,
        on_health=lambda state, rtf, sequence: transitions.append(state),
    )
    assert result == 0
    assert transitions == ["degraded", "healthy"]


def test_repeated_deadline_misses_detected_even_when_average_rtf_is_low():
    events = []
    monitor = InferenceHealth(0.02, events.append)
    for _ in range(500):
        for duration in (0.030, 0.005, 0.005):
            monitor.observe(duration)
    assert [event[0] for event in events] == ["degraded"]
    assert events[0][1] < 1


def test_single_completed_cold_start_is_not_repeated_overload():
    events = []
    InferenceHealth(0.02, events.append).observe(5.1)
    assert not events


def test_stalled_native_enhancer_is_detected_before_process_returns(monkeypatch):
    import time
    from dpdfnet_mic_bridge.bridge import health

    monkeypatch.setattr(health, "STALL_SECONDS", 0.06)
    entered = threading.Event()
    release = threading.Event()
    reported = threading.Event()
    events = []

    class Engine:
        def target_output_queue_frames(self):
            return 0

        def read_input_into(self, block, timeout_ms):
            block.fill(0)
            return True

        def output_queue_depth(self):
            return 0

        def write_output(self, block):
            return True

    class Enhancer:
        def process(self, block, sample_rate):
            entered.set()
            release.wait(timeout=3)
            return block.copy()

    def on_health(state, rtf, sequence):
        events.append(state)
        reported.set()

    with health.monitor(0.02, on_health) as watcher:
        native = EnhancementWorker(
            Engine(), Enhancer(), sample_rate=48000, block_size=960, health=watcher
        )
        try:
            native.start()
            assert entered.wait(1)
            assert reported.wait(
                1
            ), "Watchdog must report while process() remains blocked"
            assert events == ["degraded"]
            time.sleep(0.2)
            assert events == ["degraded"], "Stall must produce only one notification"
        finally:
            release.set()
            assert native.stop(timeout=2)


def test_sustained_native_output_starvation_and_recovery():
    events = []
    monitor = InferenceHealth(0.02, events.append)
    monitor.observe_output_faults(100, now=0)
    assert not events
    for i in range(1, 66):
        monitor.observe_output_faults(100 + i, now=i * 0.1)
    assert [event[0] for event in events] == ["degraded"]
    for i in range(66, 130):
        monitor.observe_output_faults(165, now=i * 0.1)
    assert [event[0] for event in events] == ["degraded", "healthy"]


def test_isolated_native_output_faults_do_not_notify():
    events = []
    monitor = InferenceHealth(0.02, events.append)
    for i in range(8):
        monitor.observe_output_faults(i, now=i * 2.0)
    assert not events


def test_stalled_inference_cannot_recover_while_output_faults_clear(monkeypatch):
    from dpdfnet_mic_bridge.bridge import health

    events = []
    monitor = InferenceHealth(0.02, events.append)
    for i in range(66):
        monitor.observe_output_faults(i, now=i * 0.1)
    assert [event[0] for event in events] == ["degraded"]
    monkeypatch.setattr(health.time, "monotonic", lambda: 10.0)
    monitor.begin_inference()
    monkeypatch.setattr(health.time, "monotonic", lambda: 16.0)
    monitor.check_stall()
    monitor.observe_output_faults(65, now=16.0)
    monitor.check_stall()
    assert [event[0] for event in events] == ["degraded"]


def test_stalled_pulse_inference_is_detected_before_process_returns(monkeypatch):
    from dpdfnet_mic_bridge.bridge import health, pulse_runner

    monkeypatch.setattr(health, "STALL_SECONDS", 0.06)
    entered = threading.Event()
    release = threading.Event()
    reported = threading.Event()
    stop = threading.Event()
    events = []
    errors = []

    audio = bytearray(960 * 4)

    class Transport:
        count = 0

        def read_into(self, buffer):
            self.count += 1
            if self.count == 1:
                buffer[:] = audio
                return True
            stop.set()
            return None

        def write(self, data):
            pass

    class Enhancer:
        def process(self, block, sample_rate):
            entered.set()
            release.wait(timeout=3)
            return block

    monkeypatch.setattr(pulse_runner, "select_microphone", lambda *_: {"name": "test"})
    monkeypatch.setattr(pulse_runner, "model_native_sample_rate", lambda _: 48000)
    monkeypatch.setattr(pulse_runner, "load_enhancer", lambda *_, **__: Enhancer())
    monkeypatch.setattr(
        pulse_runner,
        "virtual_mic",
        lambda *_: nullcontext("virtual"),
    )
    monkeypatch.setattr(
        pulse_runner, "pulse_stream", lambda *_: nullcontext(Transport())
    )

    def on_health(state, rtf, sequence):
        events.append(state)
        reported.set()

    def run():
        try:
            pulse_runner.run_pulse_bridge(
                SimpleNamespace(
                    input=None,
                    source="test",
                    model="test",
                    realtime="off",
                    verbose=False,
                ),
                stop,
                on_health=on_health,
            )
        except Exception as exc:
            errors.append(exc)

    thread = threading.Thread(target=run, daemon=True)
    try:
        thread.start()
        assert entered.wait(1)
        assert reported.wait(1), "Pulse watchdog must report during blocked process()"
        assert events == ["degraded"]
    finally:
        release.set()
        thread.join(timeout=2)
    assert not thread.is_alive()
    assert not errors


def test_health_transitions_have_monotonic_sequence_numbers():
    emitted = []
    monitor = InferenceHealth(0.02, emitted.append)
    for index in range(66):
        monitor.observe_output_faults(index, now=index * 0.1)
    monitor.observe_output_faults(65, now=12)
    assert [event[0] for event in emitted] == ["degraded", "healthy"]
    for _ in range(30):
        monitor.observe(0.2)
    assert [event[0] for event in emitted] == ["degraded", "healthy", "degraded"]
    assert [event[2] for event in emitted] == [1, 2, 3]


def test_native_stream_reserves_first_model_hop_without_stretching_speech():
    from contextlib import closing

    from dpdfnet_native.stream import StreamEnhancer

    # One full-duplex callback consumes a block for each block it delivers.
    block_size = 960
    blocks = np.random.default_rng(64).normal(0, 0.05, (8, block_size)).astype("f")

    class Engine:
        depth = 0

        def __init__(self):
            self.input = iter(blocks)
            self.output = []

        def target_output_queue_frames(self):
            return 2 * block_size

        def output_queue_depth(self):
            return self.depth

        def read_input_into(self, dest, timeout_ms):
            block = next(self.input, None)
            if block is None:
                return False
            self.depth -= block_size
            dest[:] = block
            return True

        def write_output(self, block):
            self.depth += block.size
            self.output.append(block.copy())
            return True

        def is_active(self):
            return False

    engine = Engine()
    with closing(StreamEnhancer(model="dpdfnet8_48khz_hr")) as enhancer:
        expected = enhancer.process(blocks.ravel(), sample_rate=48000)
        assert len(expected) == blocks.size - enhancer.hop_size
        enhancer.reset()
        worker = EnhancementWorker(
            engine, enhancer, sample_rate=48000, block_size=block_size
        )
        worker.run()
        assert worker.failure is None
        assert worker.output_frames == worker.input_frames == blocks.size
        prefix = engine.target_output_queue_frames() + enhancer.hop_size
        np.testing.assert_array_equal(
            np.concatenate(engine.output), np.pad(expected, (prefix, 0))
        )


def test_slow_desktop_pipe_does_not_block_audio():
    from dpdfnet_mic_bridge.bridge.health import monitor

    entered = threading.Event()
    release = threading.Event()
    states = []

    def forward(state, rtf, sequence):
        states.append(state)
        entered.set()
        release.wait(timeout=2)

    with monitor(0.02, forward) as health:
        try:
            for _ in range(320):
                health.observe(0.03)
            assert entered.wait(1)
            for _ in range(320):
                health.observe(0.005)
            assert states == ["degraded"]
        finally:
            release.set()
    assert states == ["degraded", "healthy"]
