"""Realtime diagnostics and opt-in persistent setup."""

from dataclasses import asdict, dataclass, field
import platform
from typing import Literal

DEFAULT_LINUX_NICE = -10
DEFAULT_LINUX_RTPRIO_LIMIT = 30
DEFAULT_LINUX_MEMLOCK_KB = 1_048_576


@dataclass(frozen=True)
class CheckResult:
    id: str
    title: str
    status: Literal["ok", "warning", "failed", "not_applicable"]
    severity: Literal["info", "warning", "critical"]
    detail: str
    fix: str | None = None
    evidence: dict = field(default_factory=dict)


@dataclass(frozen=True)
class AppliedAction:
    id: str
    title: str
    status: Literal["applied", "failed", "skipped", "not_applicable"]
    detail: str
    evidence: dict = field(default_factory=dict)


def warning_line(item: CheckResult | AppliedAction) -> str:
    fix = item.fix if isinstance(item, CheckResult) else None
    return f"{item.id}: {item.detail}" + (f"; {fix}" if fix else "")


@dataclass(frozen=True)
class TuningResult:
    checks: tuple[CheckResult, ...] = ()
    actions: tuple[AppliedAction, ...] = ()

    @property
    def warnings(self):
        return tuple(
            warning_line(item)
            for item in (*self.checks, *self.actions)
            if item.status in ("warning", "failed")
        )

    @property
    def failures(self):
        return tuple(
            item
            for item in (*self.checks, *self.actions)
            if item.status == "failed"
            and (isinstance(item, AppliedAction) or item.severity == "critical")
        )

    @property
    def ok(self):
        return not self.failures

    def ensure(self, mode: str, context: str):
        if mode == "strict" and (issues := self.failures):
            detail = "\n".join(f"  - {warning_line(item)}" for item in issues)
            raise RuntimeError(f"{context} failed in strict realtime mode.\n{detail}")


def command_evidence(result) -> dict:
    return {
        "returncode": result.returncode,
        "stdout": result.stdout.strip().partition("\n")[0],
        "stderr": result.stderr.strip().partition("\n")[0],
    }


def realtime_command(args) -> int:
    import json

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
        result = backend.apply_persistent_setup(args)
    else:
        title = "Realtime environment"
        mode = "auto"
        result = TuningResult(backend.checks())
        if system == "Windows" and args.input is not None and args.output is not None:
            from ..audio.inventory import query_audio_inventory
            from ..bridge.config import open_route

            args.realtime = "off"
            open_route(args, query_audio_inventory()).engine.stop()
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
