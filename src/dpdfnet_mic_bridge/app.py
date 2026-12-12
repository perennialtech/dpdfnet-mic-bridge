"""Application entry point and public command-line syntax."""

import argparse
import os
import platform
import sys

from . import CLI_NAME


def build_parser() -> argparse.ArgumentParser:
    from .models import DEFAULT_MODEL, MODEL_SAMPLE_RATES
    from .realtime_env.types import (
        DEFAULT_LINUX_MEMLOCK_KB,
        DEFAULT_LINUX_NICE,
        DEFAULT_LINUX_RTPRIO_LIMIT,
        REALTIME_MODE_CHOICES,
    )

    windows = platform.system() == "Windows"
    parser = argparse.ArgumentParser(
        prog=CLI_NAME,
        description="Reduce microphone background noise with DPDFNet. With no arguments, open the desktop window.",
        epilog=f"List microphones with '{CLI_NAME} devices', then select one with '{CLI_NAME} run --input ID'.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("desktop", help="open the desktop window")
    run = commands.add_parser(
        "run",
        help="stream processed audio to a virtual microphone",
        description="Stream processed audio until you press Ctrl+C. Use 'devices' to look up current IDs.",
    )
    devices = commands.add_parser(
        "devices",
        help="list microphones and audio devices",
        description=(
            "List WASAPI devices. Use --all-apis for the full PortAudio inventory."
            if windows
            else "List microphones in your PulseAudio or PipeWire-Pulse session."
        ),
    )
    realtime = commands.add_parser(
        "realtime", help="inspect or change OS realtime audio settings"
    )
    actions = realtime.add_subparsers(dest="realtime_command", required=True)
    status = actions.add_parser("status", help="inspect realtime readiness")
    apply = actions.add_parser(
        "apply",
        help="preview persistent system changes",
        description="Preview persistent system changes. Applying them may require administrator privileges.",
    )
    for action in (status, apply):
        action.add_argument("--json", action="store_true", help="print JSON")

    for command in ((run, devices, status) if windows else (run,)):
        command.add_argument(
            "--model",
            choices=sorted(MODEL_SAMPLE_RATES),
            default=DEFAULT_MODEL,
            help=f"choose dpdfnet2_48khz_hr for lower CPU use (default: {DEFAULT_MODEL})",
        )

    if windows:
        from .audio.inventory import HOST_APIS

        devices.add_argument(
            "--hostapi", choices=tuple(HOST_APIS), help="host API filter"
        )
        devices.add_argument(
            "--all-apis", action="store_true", help="show every PortAudio host API"
        )
        for command in (run, status):
            command.set_defaults(source=None)
            command.add_argument(
                "--input", type=int, help="WASAPI microphone ID from devices"
            )
            command.add_argument(
                "--output",
                type=int,
                help="WASAPI playback ID for VB-CABLE (CABLE Input)",
            )
            command.add_argument(
                "--latency",
                choices=("low", "high"),
                default="high",
                help="native PortAudio latency hint (default: high)",
            )
    else:
        inputs = run.add_mutually_exclusive_group()
        inputs.add_argument(
            "--input", type=int, help="PulseAudio source ID from devices"
        )
        inputs.add_argument("--source", help="PulseAudio source name")

    run.add_argument(
        "--realtime",
        choices=REALTIME_MODE_CHOICES,
        default="off",
        help=(
            "auto and strict request Pro Audio for WASAPI. Strict also requires "
            "process and enhancement worker tuning to succeed (default: off)"
            if windows
            else "try realtime scheduling with auto, require it with strict (default: off)"
        ),
    )
    run.add_argument(
        "--verbose", action="store_true", help="enable verbose DPDFNet model logging"
    )
    apply.add_argument(
        "--yes",
        action="store_true",
        help="apply the changes instead of previewing them",
    )
    for option, default in (
        ("rtprio", DEFAULT_LINUX_RTPRIO_LIMIT),
        ("nice", DEFAULT_LINUX_NICE),
        ("memlock-kb", DEFAULT_LINUX_MEMLOCK_KB),
    ):
        apply.add_argument(
            f"--{option}",
            type=int,
            default=default,
            help=(
                argparse.SUPPRESS
                if windows
                else f"{option} limit to write (default: {default})"
            ),
        )
    apply.add_argument(
        "--no-power",
        action="store_true",
        help="skip power plan changes" if windows else argparse.SUPPRESS,
    )
    apply.add_argument(
        "--no-services",
        action="store_true",
        help="skip service changes" if windows else argparse.SUPPRESS,
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    try:
        if not raw or raw == ["desktop"]:
            from .desktop import desktop_main

            return desktop_main()
        # DPDFNet owns its inference threads. Avoid starting a separate BLAS
        # pool when NumPy loads for the small, single-channel audio blocks.
        os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
        if raw[0].startswith("_desktop-"):
            from .desktop_process import internal_command

            return internal_command(raw)

        # Preserve the original commandless run and device shortcuts.
        if raw[0].startswith("-") and raw[0] not in ("-h", "--help"):
            listing = any(
                arg.partition("=")[0] in ("--hostapi", "--all-apis") for arg in raw
            )
            raw.insert(0, "devices" if listing else "run")
        args = build_parser().parse_args(raw)
        if args.command == "run":
            from .bridge.runner import run_bridge

            return run_bridge(args)
        if args.command == "devices":
            from .audio.devices import devices_command

            return devices_command(args)
        if args.command == "realtime":
            from .realtime_env.cli import realtime_command

            return realtime_command(args)
        raise ValueError("Run the desktop command without extra options.")
    except KeyboardInterrupt as exc:
        print(str(exc).strip() or "Interrupted.", file=sys.stderr)
        return 130
    except Exception as exc:
        print(f"error: {str(exc).strip() or 'command failed.'}", file=sys.stderr)
        return 2
