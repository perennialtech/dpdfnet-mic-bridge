"""PulseAudio-protocol transport through the native parec/pacat clients."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import json
import os
import select
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time

from .. import APP_NAME


def client_path(name: str) -> str:
    if name not in {"pactl", "parec", "pacat"}:
        raise ValueError(f"Unknown audio client: {name}")
    if getattr(sys, "frozen", False):
        path = Path(sys._MEIPASS) / "pulse" / "bin" / name
        if not path.is_file():
            raise RuntimeError(
                f"The package is missing its {name} audio client. Reinstall the application."
            )
        return str(path)
    path = shutil.which(name)
    if path is None:
        raise RuntimeError(
            f"Source builds need the PulseAudio client utility '{name}'. Install pulseaudio-utils."
        )
    return path


def client_environment() -> dict[str, str]:
    env = dict(os.environ)
    env["LC_ALL"] = "C"
    if getattr(sys, "frozen", False):
        # Audio helpers use their own dependency tree, not PyInstaller's Qt and
        # Python libraries. Keep any pre-existing host library search path.
        private = Path(sys._MEIPASS) / "pulse" / "lib"
        original = env.get("LD_LIBRARY_PATH_ORIG", "")
        env["LD_LIBRARY_PATH"] = str(private) + (f":{original}" if original else "")
    return env


def pactl(*args: str, operation: str) -> str:
    try:
        result = subprocess.run(
            (client_path("pactl"), *args),
            capture_output=True,
            text=True,
            timeout=3,
            env=client_environment(),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError(f"{operation}.\nDetails: {exc}") from exc
    if result.returncode:
        detail = (result.stderr.strip() or result.stdout.strip()).partition("\n")[0]
        if not detail:
            detail = f"command exited with status {result.returncode}"
        raise RuntimeError(f"{operation}.\nDetails: {detail}")
    return result.stdout.strip()


def pulse_list(kind: str) -> list[dict]:
    result = pactl(
        "--format=json",
        "list",
        kind,
        operation="Could not query the desktop audio session. Start PulseAudio or PipeWire's PulseAudio service",
    )
    items = json.loads(result)
    if not isinstance(items, list):
        raise RuntimeError("The audio server returned an invalid endpoint list.")
    return items


def microphones() -> list[dict]:
    return [
        item
        for item in pulse_list("sources")
        if not str(item["name"]).endswith(".monitor")
        and item.get("monitor_of_sink") in (None, "n/a", 4294967295)
        and not str(item["name"]).startswith("dpdfnet_mic_bridge_")
    ]


def select_microphone(device_id: int | None, source: str | None = None) -> dict:
    items = microphones()
    if source is not None:
        matches = [item for item in items if item["name"] == source]
    elif device_id is not None:
        matches = [item for item in items if int(item["index"]) == device_id]
    else:
        default = pactl(
            "get-default-source",
            operation="Could not find the default microphone",
        )
        matches = [item for item in items if item["name"] == default]
        if not matches and len(items) == 1:
            matches = items
    if len(matches) != 1:
        raise RuntimeError(
            "Choose a physical microphone in the window, or run `dpdfnet-mic-bridge devices` and use --input."
        )
    return matches[0]


@contextmanager
def _client(name, device, rate, latency):
    capture = name == "parec"
    process = subprocess.Popen(
        [
            client_path(name),
            "--record" if capture else "--playback",
            "--raw",
            "--format=float32le",
            f"--rate={rate}",
            "--channels=1",
            f"--client-name={APP_NAME}",
            f"--latency-msec={latency}",
            f"--device={device}",
        ],
        stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
        stdin=subprocess.DEVNULL if capture else subprocess.PIPE,
        env=client_environment(),
        bufsize=0,
    )
    pipe = process.stdout if capture else process.stdin
    try:
        os.set_blocking(pipe.fileno(), False)
        yield process
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=2)
        pipe.close()


@contextmanager
def pulse_stream(source, sink, rate, stop):
    # Record in 10 ms hops. Keep three 20 ms blocks of playback headroom.
    with (
        _client("parec", source, rate, 10) as record,
        _client("pacat", sink, rate, 60) as play,
    ):
        yield PulseTransport(record, play, stop)


@dataclass
class PulseTransport:
    record: subprocess.Popen
    play: subprocess.Popen
    stop: threading.Event

    def _check_clients(self):
        if self.record.poll() is not None or self.play.poll() is not None:
            raise RuntimeError(
                "A PulseAudio client disconnected. Check the microphone and desktop audio session."
            )

    def read_into(self, remaining: memoryview) -> bool:
        deadline = time.monotonic() + 5
        while remaining and not self.stop.is_set():
            self._check_clients()
            if time.monotonic() >= deadline:
                raise RuntimeError(
                    "The microphone did not deliver audio for 5 seconds."
                )
            if select.select([self.record.stdout], [], [], 0.1)[0]:
                count = self.record.stdout.readinto(remaining)
                if count == 0:
                    raise RuntimeError("The microphone audio stream closed.")
                if count:
                    remaining = remaining[count:]
        return not remaining

    def write(self, remaining: memoryview) -> None:
        deadline = time.monotonic() + 3
        while remaining and not self.stop.is_set():
            self._check_clients()
            if time.monotonic() >= deadline:
                raise RuntimeError("The virtual microphone stopped accepting audio.")
            if select.select([], [self.play.stdin], [], 0.1)[1]:
                count = self.play.stdin.write(remaining)
                if count:
                    remaining = remaining[count:]
