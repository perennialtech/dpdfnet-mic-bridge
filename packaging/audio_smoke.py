"""Exercise Linux routing with synthetic endpoints, never a physical microphone."""

from __future__ import annotations

import argparse
from contextlib import ExitStack, contextmanager
import json
import os
from pathlib import Path
import select
import subprocess
import threading
import time
import uuid

import numpy as np


def pactl(*arguments):
    return subprocess.check_output(["pactl", *arguments], text=True, timeout=5).strip()


def terminate(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


def synthetic_input(cleanup):
    name = "mic_bridge_test_" + uuid.uuid4().hex
    for module, arguments in [
        ("module-null-sink", [f"sink_name={name}", "channels=1", "rate=48000"]),
        (
            "module-remap-source",
            [f"master={name}.monitor", f"source_name={name}_input", "channels=1"],
        ),
    ]:
        module_id = pactl("load-module", module, *arguments)
        if not module_id.isdecimal():
            raise RuntimeError("Synthetic source creation failed")
        cleanup.callback(pactl, "unload-module", module_id)
    return name


@contextmanager
def streaming(executable, device, timeout=30):
    """Use the desktop protocol, including recovery after a killed worker."""
    executable = str(executable.resolve())
    child = subprocess.Popen(
        [executable, "_desktop-worker", "--device", device],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    )
    endpoint = None
    deadline = threading.Timer(timeout, child.kill)
    deadline.start()
    try:
        for raw in child.stdout:
            message = json.loads(raw)
            if message["event"] == "endpoints":
                endpoint = message
            elif message["event"] == "ready":
                deadline.cancel()
                print(json.dumps(message), flush=True)
                break
        else:
            raise RuntimeError("Bridge exited or timed out before streaming")

        capture = None
        if endpoint:
            capture = endpoint["sink"] + "_capture"
            sources = json.loads(pactl("--format=json", "list", "sources"))
            source = next(item for item in sources if item["name"] == capture)
            if source.get("description") != "DPDFNet_Mic":
                raise RuntimeError("Virtual microphone has the wrong public name")
            print(f"Capture format: {source.get('sample_specification')}", flush=True)
        yield capture
        child.stdin.write(b"stop\n")
        child.stdin.close()
        if child.wait(timeout=10):
            raise RuntimeError(f"Bridge shutdown failed: {child.returncode}")
        if endpoint:
            remaining = json.loads(pactl("--format=json", "list", "sources"))
            if any(item["name"].startswith(endpoint["sink"]) for item in remaining):
                raise RuntimeError(
                    "Bridge left an owned endpoint after normal shutdown"
                )
    finally:
        deadline.cancel()
        terminate(child)
        if endpoint:
            subprocess.run(
                [
                    executable,
                    "_desktop-cleanup",
                    endpoint["sink"],
                    json.dumps(endpoint["modules"]),
                ],
                check=True,
                timeout=15,
            )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("executable", type=Path)
    args = parser.parse_args()
    with ExitStack() as cleanup:
        name = synthetic_input(cleanup)
        feed = subprocess.Popen(
            [
                "pacat",
                "--playback",
                "--raw",
                "--format=float32le",
                "--rate=48000",
                "--channels=1",
                f"--device={name}",
            ],
            stdin=subprocess.PIPE,
        )
        cleanup.callback(terminate, feed)
        stopped = threading.Event()
        cleanup.callback(stopped.set)
        samples = (
            (0.05 * np.sin(2 * np.pi * 440 * np.arange(4800) / 48000))
            .astype("<f4")
            .tobytes()
        )

        def generate():
            try:
                while not stopped.is_set():
                    feed.stdin.write(samples)
                    feed.stdin.flush()
            except (BrokenPipeError, OSError):
                pass

        threading.Thread(target=generate, daemon=True).start()
        with streaming(args.executable, name + "_input", timeout=90) as source:
            if not source:
                raise RuntimeError("Missing public capture source")
            capture = subprocess.Popen(
                [
                    "parec",
                    "--raw",
                    "--format=float32le",
                    "--rate=48000",
                    "--channels=1",
                    f"--device={source}",
                ],
                stdout=subprocess.PIPE,
            )
            cleanup.callback(terminate, capture)
            os.set_blocking(capture.stdout.fileno(), False)
            audio = bytearray()
            deadline = time.monotonic() + 10
            while len(audio) < 48000 * 4 and time.monotonic() < deadline:
                if select.select([capture.stdout], [], [], 0.1)[0]:
                    chunk = os.read(capture.stdout.fileno(), 16384)
                    if not chunk:
                        break
                    audio.extend(chunk)
            output = np.frombuffer(audio[: len(audio) // 4 * 4], dtype="<f4")
            if (
                output.size < 24000
                or not np.isfinite(output).all()
                or not np.any(output)
            ):
                raise RuntimeError(
                    "Virtual capture endpoint did not deliver finite, non-silent synthetic audio "
                    f"(samples={output.size}, finite={bool(np.isfinite(output).all())}, "
                    f"peak={float(np.max(np.abs(output))) if output.size else 0.0:.6g})"
                )
    print(
        f"Synthetic audio routing passed: {output.size} samples; owned endpoints removed."
    )


if __name__ == "__main__":
    main()
