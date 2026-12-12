"""Windows process, worker and persistent realtime settings."""

from contextlib import contextmanager
import ctypes
from ctypes import wintypes
import subprocess

from .. import CLI_NAME
from . import AppliedAction, CheckResult, TuningResult, command_evidence

HIGH_PRIORITY_CLASS = 0x80
AVRT_PRIORITY_CRITICAL = 2
SERVICES = ("MMCSS", "Audiosrv")
ADMIN_FIX = f"run `{CLI_NAME} realtime apply --yes` as Administrator"
COMMAND = ("windows.persistent_command", "Windows persistent realtime command")


def service_check(name: str) -> CheckResult:
    evidence = {"service": name}
    try:
        result = subprocess.run(
            ["sc", "query", name], capture_output=True, text=True, timeout=5
        )
    except (OSError, subprocess.SubprocessError) as exc:
        running = False
        detail = f"could not query service {name}: {exc}"
    else:
        evidence.update(command_evidence(result))
        running = (
            result.returncode == 0
            and "STATE" in result.stdout
            and "RUNNING" in result.stdout
        )
        detail = f"{name} is running" if running else f"{name} is not running"
    return CheckResult(
        f"windows.service.{name.casefold()}",
        f"Windows {name} service",
        "ok" if running else "failed",
        "info" if running else "critical",
        detail,
        None if running else ADMIN_FIX,
        evidence,
    )


def check_power_plan() -> CheckResult:
    label = ("windows.power_plan", "Windows power plan")
    try:
        result = subprocess.run(
            ["powercfg", "/getactivescheme"], capture_output=True, text=True, timeout=5
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return CheckResult(
            *label,
            "warning",
            "warning",
            f"could not query active power scheme: {exc}",
            "use High Performance or an equivalent low-latency power profile",
        )
    high = "High performance" in result.stdout or "SCHEME_MIN" in result.stdout
    return CheckResult(
        *label,
        "ok" if high else "warning",
        "info" if high else "warning",
        (
            "High Performance power plan is active"
            if high
            else "active power plan may throttle audio processing"
        ),
        None if high else ADMIN_FIX,
        command_evidence(result),
    )


def checks():
    return (*(service_check(name) for name in SERVICES), check_power_plan())


@contextmanager
def process_tuning(mode: str):
    if mode == "off":
        yield TuningResult()
        return

    status = checks()
    try:
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.GetCurrentProcess.restype = wintypes.HANDLE
        kernel.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel.SetPriorityClass.restype = wintypes.BOOL
        ok = kernel.SetPriorityClass(kernel.GetCurrentProcess(), HIGH_PRIORITY_CLASS)
        detail = (
            "set HIGH_PRIORITY_CLASS"
            if ok
            else f"SetPriorityClass failed with error {ctypes.get_last_error()}"
        )
    except (OSError, AttributeError) as exc:
        ok = False
        detail = f"SetPriorityClass unavailable: {exc}"
    priority = AppliedAction(
        "windows.process_priority",
        "Windows process priority",
        "applied" if ok else "failed",
        detail,
    )
    active = False
    try:
        try:
            winmm = ctypes.WinDLL("winmm")
            rc = winmm.timeBeginPeriod(1)
            active = rc == 0
            detail = (
                "requested 1 ms timer resolution"
                if active
                else f"timeBeginPeriod failed with code {rc}"
            )
        except (OSError, AttributeError) as exc:
            detail = f"timeBeginPeriod unavailable: {exc}"
        timer = AppliedAction(
            "windows.timer_resolution",
            "Windows timer resolution",
            "applied" if active else "failed",
            detail,
        )
        result = TuningResult(status, (priority, timer))
        result.ensure(mode, "process realtime setup")
        yield result
    finally:
        if active:
            winmm.timeEndPeriod(1)


@contextmanager
def worker_tuning(mode: str):
    if mode == "off":
        yield TuningResult()
        return

    handle = None
    try:
        try:
            avrt = ctypes.WinDLL("avrt", use_last_error=True)
            avrt.AvSetMmThreadCharacteristicsW.argtypes = [
                wintypes.LPCWSTR,
                ctypes.POINTER(wintypes.DWORD),
            ]
            avrt.AvSetMmThreadCharacteristicsW.restype = wintypes.HANDLE
            avrt.AvSetMmThreadPriority.argtypes = [wintypes.HANDLE, ctypes.c_int]
            avrt.AvRevertMmThreadCharacteristics.argtypes = [wintypes.HANDLE]
            handle = avrt.AvSetMmThreadCharacteristicsW(
                "Pro Audio", ctypes.byref(wintypes.DWORD())
            )
            if not handle or not avrt.AvSetMmThreadPriority(
                handle, AVRT_PRIORITY_CRITICAL
            ):
                raise ctypes.WinError(ctypes.get_last_error())
        except OSError as exc:
            action = AppliedAction(
                "windows.worker_mmcss",
                "Windows worker MMCSS",
                "failed",
                f"MMCSS setup failed for Pro Audio: {exc}",
            )
            result = TuningResult(actions=(action,))
            result.ensure(mode, "worker thread realtime setup")
        else:
            result = TuningResult()
        yield result
    finally:
        if handle:
            avrt.AvRevertMmThreadCharacteristics(handle)


def build_persistent_command_plan(
    *, power: bool, services: bool
) -> list[tuple[str, ...]]:
    commands = []
    if services:
        for service in SERVICES:
            commands.append(("sc", "config", service, "start=", "auto"))
            commands.append(("sc", "start", service))
    if power:
        commands.append(("powercfg", "/setactive", "SCHEME_MIN"))
        set_ac = ("powercfg", "/setacvalueindex", "SCHEME_CURRENT")
        for limit in ("PROCTHROTTLEMIN", "PROCTHROTTLEMAX"):
            commands.append((*set_ac, "SUB_PROCESSOR", limit, "100"))
        commands.append((*set_ac, "SUB_USB", "USBSELECTIVE", "0"))
        commands.append(("powercfg", "/S", "SCHEME_CURRENT"))
    return commands


def persistent_command(command, yes: bool) -> AppliedAction:
    text = " ".join(command)
    evidence = {"command": list(command)}
    if not yes:
        return AppliedAction(*COMMAND, "skipped", f"would run {text}", evidence)
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.SubprocessError) as exc:
        return AppliedAction(*COMMAND, "failed", f"{text} failed: {exc}", evidence)

    ok = result.returncode == 0 or any(
        "already" in s.casefold() for s in (result.stdout, result.stderr)
    )
    return AppliedAction(
        *COMMAND,
        "applied" if ok else "failed",
        f"ran {text}" if ok else f"{text} failed with {result.returncode}",
        {**evidence, **command_evidence(result)},
    )


def apply_persistent_setup(args) -> TuningResult:
    status = checks()
    if args.yes:
        try:
            admin = ctypes.windll.shell32.IsUserAnAdmin()
        except (OSError, AttributeError):
            admin = False
        if not admin:
            error = AppliedAction(
                "windows.administrator",
                "Windows Administrator privileges",
                "failed",
                "Persistent Windows setup requires Administrator.",
            )
            return TuningResult(status, (error,))

    commands = build_persistent_command_plan(
        power=not args.no_power, services=not args.no_services
    )
    return TuningResult(
        status, tuple(persistent_command(command, args.yes) for command in commands)
    )
