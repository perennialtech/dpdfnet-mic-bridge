"""Play a test clip through the packaged worker and record both ends at 48 kHz.

On a signed-in Windows desktop, install sounddevice==0.5.6 in the test
environment and use two distinct virtual cables. The test fixture feeds Line 1
(Virtual Audio Cable) and listens on CABLE Output (VB-Audio Virtual Cable).
On Linux use an isolated null sink and the worker's public capture source.
Compare the result with independent DPDFNet inference on the recorded input.
Use evals/fixtures.py for paired clips and --clean for speech SI-SDR.
"""

from __future__ import annotations

import argparse
from contextlib import ExitStack, closing
import json
import math
from pathlib import Path
import subprocess
import sys
import time
import wave

import numpy as np

from audio_smoke import streaming, synthetic_input, terminate

RATE = 48000
MODEL = "dpdfnet8_48khz_hr"


def record(executable, samples, directory):
    with ExitStack() as stack:
        if sys.platform == "win32":
            import sounddevice as sd

            # Do not use a system default or fall back to physical hardware.
            def pin(name, direction):
                (index,) = [
                    d["index"]
                    for d in sd.query_devices()
                    if sd.query_hostapis(d["hostapi"])["name"] == "Windows WASAPI"
                    and d["name"] == name
                    and d[f"max_{direction}_channels"] == 2
                    and d["default_samplerate"] == RATE
                ]
                return index

            line = "Line 1 (Virtual Audio Cable)"
            send = pin(line, "output")
            mic = pin(line, "input")
            output = pin("CABLE Output (VB-Audio Virtual Cable)", "input")
            from dpdfnet_mic_bridge.audio.inventory import stable_device_key

            device = stable_device_key("Windows WASAPI", sd.query_devices(mic))
        else:
            name = synthetic_input(stack)
            device = name + "_input"

        capture = stack.enter_context(streaming(executable, device))
        if sys.platform == "win32":
            flags = []
            tracks = {}

            for label, index in (("mic", mic), ("output", output)):
                chunks = tracks[label] = []

                def receive(data, frames, timing, status, chunks=chunks):
                    if status:
                        flags.append(str(status))
                    chunks.append(data[:, 0].copy())

                stack.enter_context(
                    sd.InputStream(
                        device=index,
                        samplerate=RATE,
                        channels=2,
                        dtype="float32",
                        callback=receive,
                        latency="high",
                    )
                )
            time.sleep(0.4)
            with sd.OutputStream(
                device=send,
                samplerate=RATE,
                channels=2,
                dtype="float32",
                latency="high",
            ) as player:
                if player.write(np.repeat(samples[:, None], 2, axis=1)):
                    flags.append("playback underflow")
            time.sleep(0.8)
            for label, chunks in tracks.items():
                np.concatenate(chunks).tofile(directory / f"{label}.f32")
            if flags:
                raise RuntimeError(f"Test audio client faults: {flags}")
        else:
            if not capture:
                raise RuntimeError("Missing public capture source")
            fmt = [
                "--raw",
                "--format=float32le",
                "--rate=48000",
                "--channels=1",
                "--latency-msec=40",
            ]
            for label, source in (("mic", device), ("output", capture)):
                dest = stack.enter_context((directory / f"{label}.f32").open("wb"))
                recorder = subprocess.Popen(
                    ["parec", *fmt, f"--device={source}"], stdout=dest
                )
                stack.callback(terminate, recorder)
            time.sleep(0.4)
            subprocess.run(
                ["pacat", "--playback", *fmt, f"--device={name}"],
                input=samples.tobytes(),
                check=True,
                timeout=len(samples) / RATE + 5,
            )
            time.sleep(0.8)


def align(signal, template):
    # One integer delay for the entire clip. Never stretch or splice the capture.
    n = len(signal) - len(template) + 1
    if n < 1 or not np.isfinite(signal).all() or not np.any(signal):
        raise ValueError("Short, non-finite or silent recording")
    size = 1 << (len(signal) + len(template) - 2).bit_length()
    cross = np.fft.irfft(
        np.fft.rfft(signal, size) * np.fft.rfft(template, size).conj(), size
    )
    offset = int(np.argmax(cross[:n]))
    return offset, signal[offset : offset + len(template)]


def similarity(actual, expected):
    a = actual.astype(np.float64)
    b = expected.astype(np.float64)
    return float(np.sum(a * b) / math.sqrt(np.sum(a * a) * np.sum(b * b)))


def speech_si_sdr(recording, clean):
    # The clean speech has no device latency. Find it independently in each
    # recording, including in the unprocessed microphone control.
    _, audio = align(recording, clean)
    x = audio.astype(np.float64)
    x -= x.mean()
    target = clean.astype(np.float64)
    target -= target.mean()
    target *= np.sum(x * target) / np.sum(target**2)
    return 10 * math.log10(np.sum(target**2) / np.sum((x - target) ** 2))


def read_clip(path):
    with wave.open(str(path)) as src:
        if (src.getnchannels(), src.getsampwidth(), src.getframerate()) != (1, 2, RATE):
            raise ValueError("Expected 48 kHz mono 16-bit PCM")
        return (
            np.frombuffer(src.readframes(src.getnframes()), "<i2").astype("f") / 32768
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("clip", type=Path, help="48 kHz mono 16-bit PCM WAV")
    parser.add_argument(
        "directory",
        type=Path,
        help="new recording folder or saved mic.f32 and output.f32 folder",
    )
    parser.add_argument(
        "--clean", type=Path, help="matching speech before adding noise"
    )
    parser.add_argument(
        "--executable", type=Path, help="omit to rescore an existing capture"
    )
    args = parser.parse_args()
    samples = read_clip(args.clip)
    clean = read_clip(args.clean) if args.clean else None
    if clean is not None and clean.size != samples.size:
        raise ValueError("Clean and noisy clips must have the same duration")
    folder = args.directory
    if args.executable:
        folder.mkdir(parents=True, exist_ok=False)
        record(args.executable, samples, folder)

    from dpdfnet_native.stream import StreamEnhancer

    mic = np.fromfile(folder / "mic.f32", "<f4")
    output = np.fromfile(folder / "output.f32", "<f4")
    start, received = align(mic, samples)
    # The reference processes the recorded input independently, with real
    # pre-roll and tail, using the same causal 20 ms streaming contract.
    with closing(StreamEnhancer(model=MODEL)) as model:
        ref = np.concatenate(
            [
                model.process(mic[i : i + 960], sample_rate=RATE)
                for i in range(0, len(mic), 960)
            ]
        )
    reference = ref[start : start + len(samples)]
    if len(reference) != len(samples):
        raise RuntimeError("Capture ended before the full reference clip")
    offset, actual = align(output, reference)
    raw_offset, raw_aligned = align(output, received)
    for name, data in (
        ("input", received),
        ("bridge", actual),
        ("reference", reference),
    ):
        with wave.open(str(folder / f"{name}.wav"), "wb") as dst:
            dst.setparams((1, 2, RATE, 0, "NONE", "NONE"))
            dst.writeframes(
                np.rint(np.clip(data * 32768, -32768, 32767)).astype("<i2").tobytes()
            )
    result = {
        "model": MODEL,
        "frames": len(samples),
        "mic_offset": start,
        "reference_offset": offset,
        "raw_offset": raw_offset,
        "input_correlation": similarity(received, samples),
        "reference_correlation": similarity(actual, reference),
        "passthrough_correlation": similarity(raw_aligned, received),
        "gain_db": 10 * math.log10(float(np.mean(actual**2) / np.mean(reference**2))),
        "relative_error_db": 10
        * math.log10(
            max(
                1e-15, float(np.mean((actual - reference) ** 2) / np.mean(reference**2))
            )
        ),
    }
    if clean is not None:
        result["input_si_sdr_db"] = speech_si_sdr(mic, clean)
        result["output_si_sdr_db"] = speech_si_sdr(output, clean)
    report = json.dumps(result, indent=2, allow_nan=False)
    (folder / "metrics.json").write_text(report + "\n")
    print(report)
    if result["input_correlation"] < 0.99:
        raise RuntimeError("Test input did not reach the microphone intact")
    if result["reference_correlation"] <= result["passthrough_correlation"]:
        raise RuntimeError("Output is no closer to DPDFNet than unprocessed input")
    if result["reference_correlation"] < 0.95 or abs(result["gain_db"]) > 1:
        raise RuntimeError(
            "The virtual microphone diverged from the streaming reference"
        )


if __name__ == "__main__":
    main()
