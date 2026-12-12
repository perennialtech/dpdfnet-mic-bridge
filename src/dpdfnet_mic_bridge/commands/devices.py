"""List PulseAudio sources or the Windows PortAudio diagnostic inventory."""

import argparse
import platform

from ..models.registry import DEFAULT_MODEL, model_native_sample_rate


def devices_command(args: argparse.Namespace) -> int:
    if platform.system() == "Linux":
        from ..audio.pulse import microphones

        print("PulseAudio-compatible microphone sources")
        for item in microphones():
            print(f"  [{item['index']}] {item.get('description', item['name'])}")
        print("Use --input <id>, or choose a microphone in the desktop window.")
        print("The bridge creates DPDFNet_Mic automatically.")
        return 0
    if platform.system() != "Windows":
        raise RuntimeError("The bridge supports Windows and Linux.")

    from .. import _native_audio
    from ..audio.inventory import HOST_APIS, query_audio_inventory
    from ..audio.stderr import silence_native_stderr
    from ..bridge.config import channels

    if args.all_apis and args.hostapi not in (None, "all"):
        raise ValueError("Use either --all-apis or --hostapi, not both.")
    inventory = query_audio_inventory()
    api = "all" if args.all_apis else args.hostapi
    api = api or ("wasapi" if "wasapi" in inventory.apis else "all")
    devices = [d for d in inventory.devices if api == "all" or d.api == api]
    rate = model_native_sample_rate(args.model)
    command = "dpdfnet-mic-bridge"
    if args.model != DEFAULT_MODEL:
        command += f" --model {args.model}"
    print(f"Devices ({args.model}, {rate} Hz)")
    print(f"Showing: {HOST_APIS[api]}")
    print(f"Start  : {command}")
    if api != "all":
        print("More   : dpdfnet-mic-bridge devices --all-apis")
    print(
        "Auto   : chooses devices marked auto; pin-only devices require --input/--output"
    )

    suggestions = []
    for output, label in ((False, "Input"), (True, "Output")):
        rows = []
        for device in devices:
            maximum = device.outputs if output else device.inputs
            if not maximum:
                continue
            width = None
            with silence_native_stderr():
                for count in channels(maximum, output=output):
                    try:
                        _native_audio.check_settings(device.id, count, rate, output)
                    except RuntimeError:
                        continue
                    width = count
                    break
            auto = device.id in inventory.pairs if output else device.auto_input
            details = [
                f"{width}ch" if width else "closed",
                HOST_APIS.get(device.api, device.api).removeprefix("Windows "),
            ]
            if width:
                details.append("auto" if auto else "pin-only")
                if auto and output:
                    details.append("bridge")
            for tag in ("mic", "interface", "dummy", "hdmi", "monitor", "headphones"):
                if tag in device.tags:
                    details.append(tag)
            rank = device.id if output else device.input_rank
            line = f"  [{device.id}]  {device.name}  ({', '.join(details)})"
            rows.append(
                (
                    (not width, not auto, rank),
                    line,
                    device.id if width and auto else None,
                )
            )

        print(f"\n{label} candidates")
        if not rows:
            print("  (none)")
        rows.sort()
        for _, line, _ in rows:
            print(line)
        suggestions.append(rows[0][2] if rows else None)

    if not devices:
        print(
            f"\nNo devices matched '{api}'. Check Windows sound settings and VB-CABLE."
        )
    mic, render = suggestions
    print("\nUse:")
    if mic is not None and render is not None:
        print(f"  {command} --input {mic} --output {render}")
    else:
        print("  dpdfnet-mic-bridge --input <id> --output <id>")
    print("\nIf a pinned ID stops working, run `dpdfnet-mic-bridge devices` again.")
    return 0
