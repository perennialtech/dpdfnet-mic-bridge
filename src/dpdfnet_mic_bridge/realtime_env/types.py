"""Structured data shared by realtime environment helpers."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

REALTIME_MODE_CHOICES = ("auto", "strict", "off")

DEFAULT_LINUX_NICE = -10
DEFAULT_LINUX_RTPRIO_LIMIT = 30
DEFAULT_LINUX_MEMLOCK_KB = 1_048_576

DEFAULT_WINDOWS_TIMER_MS = 1
DEFAULT_WINDOWS_MMCSS_TASK = "Pro Audio"

RealtimeMode = Literal["auto", "strict", "off"]
CheckStatus = Literal["ok", "warning", "failed", "skipped", "not_applicable"]
Severity = Literal["info", "warning", "critical"]
ActionStatus = Literal["applied", "failed", "skipped", "not_applicable"]


@dataclass(frozen=True)
class CheckResult:
    id: str
    title: str
    status: CheckStatus
    severity: Severity
    detail: str
    fix: str | None = None
    evidence: dict[str, object] = field(default_factory=dict)

    @property
    def is_problem(self) -> bool:
        return self.status in {"warning", "failed"}

    @property
    def is_critical_failure(self) -> bool:
        return self.status == "failed" and self.severity == "critical"

    @property
    def warning_line(self) -> str | None:
        if not self.is_problem:
            return None
        suffix = f"; {self.fix}" if self.fix else ""
        return f"{self.id}: {self.detail}{suffix}"


@dataclass(frozen=True)
class AppliedAction:
    id: str
    title: str
    status: ActionStatus
    detail: str
    evidence: dict[str, object] = field(default_factory=dict)

    @property
    def failed(self) -> bool:
        return self.status == "failed"

    @property
    def warning_line(self) -> str | None:
        if self.status != "failed":
            return None
        return f"{self.id}: {self.detail}"


@dataclass(frozen=True)
class RuntimeTuningRequest:
    mode: RealtimeMode
    linux_nice: int = DEFAULT_LINUX_NICE
    linux_memlock_kb: int = DEFAULT_LINUX_MEMLOCK_KB
    windows_timer_ms: int = DEFAULT_WINDOWS_TIMER_MS
    windows_mmcss_task: str = DEFAULT_WINDOWS_MMCSS_TASK


@dataclass(frozen=True, kw_only=True)
class TuningResult:
    checks: tuple[CheckResult, ...] = ()
    actions: tuple[AppliedAction, ...] = ()

    @property
    def warnings(self) -> tuple[str, ...]:
        return tuple(
            line
            for item in (*self.checks, *self.actions)
            if (line := item.warning_line) is not None
        )

    @property
    def critical_failures(self) -> tuple[CheckResult, ...]:
        return tuple(check for check in self.checks if check.is_critical_failure)

    @property
    def failed_actions(self) -> tuple[AppliedAction, ...]:
        return tuple(action for action in self.actions if action.failed)

    @property
    def ok(self) -> bool:
        return not self.critical_failures and not self.failed_actions

    def ensure(self, mode: RealtimeMode, context: str):
        if mode == "strict" and not self.ok:
            issues = (*self.critical_failures, *self.failed_actions)
            detail = "\n".join(f"  - {item.warning_line}" for item in issues)
            raise RuntimeError(f"{context} failed in strict realtime mode.\n{detail}")


@dataclass(frozen=True)
class ThreadTuningResult(TuningResult):
    requested: bool
    thread_role: str

    @property
    def ok(self) -> bool:
        return not self.requested or super().ok

    @property
    def warning_lines(self) -> tuple[str, ...]:
        return tuple(f"{self.thread_role}: {line}" for line in self.warnings)


@dataclass(frozen=True)
class PersistentApplyRequest:
    yes: bool
    linux_rtprio: int = DEFAULT_LINUX_RTPRIO_LIMIT
    linux_nice: int = DEFAULT_LINUX_NICE
    linux_memlock_kb: int = DEFAULT_LINUX_MEMLOCK_KB
    windows_power: bool = True
    windows_services: bool = True
