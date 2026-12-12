"""Own exactly one PulseAudio sink and its remapped microphone."""

from contextlib import contextmanager
import re
import shlex
import time
import uuid

from .. import APP_NAME
from .pulse import pactl, pulse_list


def loaded_modules():
    # Some servers omit IDs in JSON. Ignore multiline PipeWire continuations
    # in the tab-separated listing.
    result = pactl(
        "list",
        "short",
        "modules",
        operation="Could not check virtual microphone module ownership",
    )
    modules = {}
    for line in result.splitlines():
        fields = line.split("\t", 3)
        if len(fields) >= 2 and fields[0].isdecimal():
            modules[fields[0]] = (fields[1], fields[2] if len(fields) > 2 else "")
    return modules


def cleanup_owned_endpoint(sink: str, module_ids) -> None:
    """A crashed worker's module IDs may have been reused by another client."""
    if not re.fullmatch(r"dpdfnet_mic_bridge_[0-9a-f]{32}", sink):
        raise ValueError("Invalid owned endpoint name")
    modules = loaded_modules()
    failures = []
    for module_id in reversed(module_ids):
        name, arguments = modules.get(str(module_id), ("", ""))
        if name == "module-null-sink":
            required = {f"sink_name={sink}"}
        elif name == "module-remap-source":
            required = {f"master={sink}.monitor", f"source_name={sink}_capture"}
        else:
            continue
        if required.issubset(shlex.split(arguments)):
            try:
                pactl(
                    "unload-module",
                    str(module_id),
                    operation=f"Could not remove owned audio module {module_id}",
                )
            except RuntimeError as exc:
                failures.append(str(exc))
    if failures:
        raise RuntimeError("\n".join(failures))


def wait_for_endpoints(sink: str):
    deadline = time.monotonic() + 5
    detail = ""
    while time.monotonic() < deadline:
        try:
            if any(item["name"] == sink for item in pulse_list("sinks")) and any(
                item["name"] == f"{sink}_capture" for item in pulse_list("sources")
            ):
                return
        except (RuntimeError, ValueError, KeyError) as exc:
            first_line = str(exc).partition("\n")[0]
            detail = f"\nLast inventory error: {first_line}"
        time.sleep(0.1)
    raise RuntimeError(
        "The audio server did not expose both virtual microphone endpoints within 5 seconds.\n"
        "A PulseAudio-compatible desktop audio session with remap-source support is required."
        f"{detail}"
    )


@contextmanager
def virtual_mic(sample_rate: int, on_created=None):
    sink = f"dpdfnet_mic_bridge_{uuid.uuid4().hex}"
    modules = []

    def load(module, label, *args):
        operation = f"Could not create the Linux virtual microphone {label}"
        module_id = pactl(
            "load-module",
            module,
            *args,
            "channels=1",
            "channel_map=mono",
            operation=operation,
        )
        if not module_id.isdecimal():
            raise RuntimeError(
                f"{operation}.\nDetails: unexpected pactl response: {module_id or 'no module ID'}"
            )
        modules.append(module_id)
        if on_created:
            on_created(sink, tuple(modules))

    try:
        # Server PCM defaults can quantize low-level enhanced audio to silence.
        load(
            "module-null-sink",
            "render sink",
            f"sink_name={sink}",
            f"sink_properties=device.description={APP_NAME}",
            "format=float32le",
            f"rate={sample_rate}",
        )
        load(
            "module-remap-source",
            "capture source",
            f"master={sink}.monitor",
            f"source_name={sink}_capture",
            "source_properties=device.description=DPDFNet_Mic",
        )
        wait_for_endpoints(sink)
        yield sink
    finally:
        if modules:
            cleanup_owned_endpoint(sink, modules)
