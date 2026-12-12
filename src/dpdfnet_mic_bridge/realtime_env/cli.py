"""Realtime diagnostics and opt-in persistent setup."""

import argparse
from dataclasses import asdict
import json
import platform

from .types import PersistentApplyRequest, RuntimeTuningRequest, TuningResult


def realtime_command(args: argparse.Namespace) -> int:
    system = platform.system()
    if system == "Windows":
        from . import windows as backend
    elif system == "Linux":
        from . import linux as backend
    else:
        raise RuntimeError("Realtime setup supports Windows and Linux.")

    if args.realtime_command == "apply":
        title = "Realtime persistent setup"
        mode = "apply"
        result = backend.apply_persistent_setup(
            PersistentApplyRequest(
                yes=args.yes,
                linux_rtprio=args.rtprio,
                linux_nice=args.nice,
                linux_memlock_kb=args.memlock_kb,
                windows_power=not args.no_power,
                windows_services=not args.no_services,
            )
        )
    else:
        title = "Realtime environment"
        mode = "auto"
        request = RuntimeTuningRequest(mode=mode)
        if system == "Linux":
            checks = (
                backend.check_nice_limit(request.linux_nice),
                backend.check_memlock_limit(request.linux_memlock_kb),
                backend.check_cpu_governor(),
            )
        else:
            checks = (
                backend.check_mmcss_service(),
                backend.check_audio_service(),
                backend.check_power_plan(),
            )
            if args.input is not None and args.output is not None:
                from ..audio.inventory import query_audio_inventory
                from ..bridge.config import open_route

                args.realtime = "off"
                open_route(args, query_audio_inventory()).engine.stop()
        result = TuningResult(checks=checks)

    if args.json:
        print(
            json.dumps(
                {"system": system, "mode": mode, **asdict(result)},
                indent=2,
                sort_keys=True,
            )
        )
    else:
        print(title)
        for label, items in (("Checks", result.checks), ("Actions", result.actions)):
            print(f"\n{label}")
            if not items:
                print("  (none)")
            for item in items:
                print(f"  {item.status:<14} {item.id:<34} {item.detail}")
                if fix := getattr(item, "fix", None):
                    print(f"  {'':<14} {'':<34} fix: {fix}")
    return 0 if result.ok else 2
