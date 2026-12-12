"""Linux scheduling, memory locking and persistent PAM limits."""

import ctypes
import getpass
import glob
import os
from pathlib import Path
import resource
import shutil
import subprocess
import tempfile

from . import (
    AppliedAction,
    CheckResult,
    TuningResult,
    command_evidence,
    DEFAULT_LINUX_NICE as NICE,
    DEFAULT_LINUX_MEMLOCK_KB,
)

LIMITS_PATH = Path("/etc/security/limits.d/95-dpdfnet-mic-bridge.conf")
LIMITS_FIX = (
    "run `dpdfnet-mic-bridge realtime apply --yes` and start a new login session"
)
MEMLOCK = DEFAULT_LINUX_MEMLOCK_KB * 1024
MCL_CURRENT = 1
GOVERNORS = "/sys/devices/system/cpu/cpu*/cpufreq/scaling_governor"
GOVERNOR = ("linux.cpu_governor", "Linux CPU governor")
PAM = ("linux.pam_limits", "Linux PAM realtime limits")


def check_nice_limit() -> CheckResult:
    label = ("linux.nice_limit", "Linux nice priority limit")
    try:
        current = os.getpriority(os.PRIO_PROCESS, 0)
    except OSError:
        current = None
    evidence = {"target_nice": NICE, "current_nice": current}
    try:
        soft, hard = resource.getrlimit(resource.RLIMIT_NICE)
    except OSError as exc:
        return CheckResult(
            *label,
            "warning",
            "warning",
            f"could not inspect RLIMIT_NICE: {exc}",
            "grant CAP_SYS_NICE or configure PAM limits if priority setup fails",
            evidence,
        )

    required = 20 - NICE
    ok = (
        soft == resource.RLIM_INFINITY
        or soft >= required
        or (current is not None and current <= NICE)
    )
    detail = (
        f"target nice {NICE}"
        if current is None
        else f"current nice {current}, target {NICE}"
    )
    return CheckResult(
        *label,
        "ok" if ok else "failed",
        "info" if ok else "critical",
        detail,
        None if ok else LIMITS_FIX,
        dict(evidence, soft=soft, hard=hard, required_rlimit=required),
    )


def ensure_runtime(mode, context, check, action_id, title, error):
    actions = (AppliedAction(action_id, title, "failed", error),) if error else ()
    TuningResult((check,), actions).ensure(mode, context)


def apply_process_priority(mode: str):
    if os.geteuid() == 0:
        if mode == "strict":
            raise RuntimeError("Use strict realtime mode as a normal user.")
        return

    check = check_nice_limit()
    current = check.evidence["current_nice"]
    error = None
    try:
        if current is None:
            current = os.getpriority(os.PRIO_PROCESS, 0)
        if current > NICE:
            os.setpriority(os.PRIO_PROCESS, 0, NICE)
            reached = os.getpriority(os.PRIO_PROCESS, 0)
            if reached > NICE:
                error = f"process nice is {reached}"
    except OSError as exc:
        if current is None:
            error = f"could not read current nice value: {exc}"
        elif isinstance(exc, PermissionError):
            error = f"permission denied while setting nice {NICE}"
        else:
            error = f"could not set nice {NICE}: {exc}"
    ensure_runtime(
        mode,
        "process realtime setup",
        check,
        "linux.process_priority",
        "Linux process priority",
        error,
    )


def check_memlock_limit() -> CheckResult:
    label = ("linux.memlock_limit", "Linux memory lock limit")
    try:
        soft, hard = resource.getrlimit(resource.RLIMIT_MEMLOCK)
    except OSError as exc:
        return CheckResult(
            *label,
            "failed",
            "critical",
            f"could not inspect RLIMIT_MEMLOCK: {exc}",
            "configure memlock through PAM limits or systemd user limits",
            {"required_bytes": MEMLOCK},
        )
    ok = soft == resource.RLIM_INFINITY or soft >= MEMLOCK
    return CheckResult(
        *label,
        "ok" if ok else "failed",
        "info" if ok else "critical",
        (
            "memlock soft limit is sufficient"
            if ok
            else f"memlock soft limit {soft} bytes is below required {MEMLOCK} bytes"
        ),
        None if ok else LIMITS_FIX,
        {
            "soft_bytes": None if soft == resource.RLIM_INFINITY else soft,
            "hard_bytes": None if hard == resource.RLIM_INFINITY else hard,
            "required_bytes": MEMLOCK,
        },
    )


def lock_memory_after_model_load(mode: str):
    if os.geteuid() == 0:
        return
    check = check_memlock_limit()
    error = None
    try:
        soft, hard = resource.getrlimit(resource.RLIMIT_MEMLOCK)
        target = MEMLOCK if hard == resource.RLIM_INFINITY else min(hard, MEMLOCK)
        if soft != resource.RLIM_INFINITY and soft < target:
            resource.setrlimit(resource.RLIMIT_MEMLOCK, (target, hard))
    except (ValueError, OSError) as exc:
        error = f"could not raise RLIMIT_MEMLOCK: {exc}"
    else:
        try:
            if ctypes.CDLL("libc.so.6", use_errno=True).mlockall(MCL_CURRENT):
                error = f"mlockall failed with errno {ctypes.get_errno()}"
        except (AttributeError, OSError) as exc:
            error = f"mlockall unavailable: {exc}"
    ensure_runtime(
        mode,
        "memory locking",
        check,
        "linux.memory_lock",
        "Linux memory locking",
        error,
    )


def check_cpu_governor() -> CheckResult:
    governors = {}
    for path in glob.glob(GOVERNORS):
        try:
            governors[path] = Path(path).read_text(encoding="utf-8").strip()
        except OSError:
            governors[path] = "<unreadable>"
    if not governors:
        return CheckResult(
            *GOVERNOR, "not_applicable", "info", "CPU governor files are not visible"
        )
    ok = all(value == "performance" for value in governors.values())
    return CheckResult(
        *GOVERNOR,
        "ok" if ok else "warning",
        "info" if ok else "warning",
        (
            "CPU governor is performance"
            if ok
            else "some CPUs are not using performance governor"
        ),
        None if ok else "run `dpdfnet-mic-bridge realtime apply --yes` as root",
        {"governors": governors},
    )


def checks():
    return check_nice_limit(), check_memlock_limit(), check_cpu_governor()


def apply_cpu_governor_performance() -> AppliedAction:
    if shutil.which("powerprofilesctl"):
        command = ["powerprofilesctl", "set", "performance"]
        try:
            result = subprocess.run(command, capture_output=True, text=True, timeout=5)
        except (OSError, subprocess.SubprocessError) as exc:
            return AppliedAction(*GOVERNOR, "failed", f"powerprofilesctl failed: {exc}")
        return AppliedAction(
            *GOVERNOR,
            "failed" if result.returncode else "applied",
            (
                "powerprofilesctl failed"
                if result.returncode
                else "requested performance power profile"
            ),
            {"command": " ".join(command), **command_evidence(result)},
        )

    paths = glob.glob(GOVERNORS)
    if not paths:
        return AppliedAction(
            *GOVERNOR, "not_applicable", "CPU governor files are not visible"
        )
    failures = []
    for path in paths:
        try:
            Path(path).write_text("performance\n", encoding="utf-8")
        except OSError as exc:
            failures.append(f"{path}: {exc}")
    return AppliedAction(
        *GOVERNOR,
        "failed" if failures else "applied",
        "; ".join(failures[:3]) if failures else "set CPU governors to performance",
        {"paths": paths, "failure_count": len(failures)},
    )


def render_pam_limits_content(
    username: str, *, rtprio: int, nice: int, memlock_kb: int
) -> str:
    return (
        "# Managed by dpdfnet-mic-bridge.\n"
        "# Grants the current user enough scheduling and memory-lock budget for low-latency audio.\n"
        f"{username} - rtprio {rtprio}\n"
        f"{username} - nice {nice}\n"
        f"{username} - memlock {memlock_kb}\n"
    )


def write_limits(content: str) -> AppliedAction:
    evidence = {"path": str(LIMITS_PATH)}
    try:
        LIMITS_PATH.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w", dir=LIMITS_PATH.parent, encoding="utf-8", delete_on_close=False
        ) as handle:
            handle.write(content)
            handle.close()
            os.chmod(handle.name, 0o644)
            os.replace(handle.name, LIMITS_PATH)
        if LIMITS_PATH.read_text(encoding="utf-8") != content:
            return AppliedAction(
                *PAM,
                "failed",
                f"verification readback differed for {LIMITS_PATH}",
                evidence,
            )
    except OSError as exc:
        return AppliedAction(
            *PAM,
            "failed",
            f"could not write {LIMITS_PATH}: {exc}",
            dict(evidence, errno=exc.errno),
        )
    return AppliedAction(
        *PAM,
        "applied",
        f"wrote {LIMITS_PATH}; start a new login session for limits to apply",
        evidence,
    )


def apply_persistent_setup(args) -> TuningResult:
    content = render_pam_limits_content(
        os.environ.get("SUDO_USER") or getpass.getuser(),
        rtprio=args.rtprio,
        nice=args.nice,
        memlock_kb=args.memlock_kb,
    )
    governor = check_cpu_governor()
    if not args.yes:
        actions = (
            AppliedAction(
                *PAM,
                "skipped",
                f"would write {LIMITS_PATH}",
                {"path": str(LIMITS_PATH), "content": content},
            ),
            AppliedAction(
                *GOVERNOR, "skipped", "would request performance CPU governor"
            ),
        )
    elif os.geteuid() != 0:
        actions = (
            AppliedAction(
                *PAM,
                "failed",
                "Persistent Linux setup requires root. Re-run with sudo.",
                {"effective_uid": os.geteuid()},
            ),
        )
    else:
        actions = (write_limits(content), apply_cpu_governor_performance())
    return TuningResult((governor,), actions)
