import pytest

from dpdfnet_mic_bridge.realtime_env import (
    AppliedAction,
    CheckResult,
    TuningResult,
)


def test_runtime_result_computed_properties():
    warning = CheckResult(
        id="warn",
        title="Warning",
        status="warning",
        severity="warning",
        detail="soft problem",
    )
    critical = CheckResult(
        id="crit",
        title="Critical",
        status="failed",
        severity="critical",
        detail="hard problem",
        fix="fix it",
    )
    failed_action = AppliedAction(
        id="action",
        title="Action",
        status="failed",
        detail="action failed",
    )

    result = TuningResult(
        checks=(warning, critical),
        actions=(failed_action,),
    )

    assert result.failures == (critical, failed_action)
    assert not result.ok
    with pytest.raises(RuntimeError, match="strict realtime mode"):
        result.ensure("strict", "process tuning")
    result.ensure("auto", "process tuning")
    assert "warn: soft problem" in result.warnings
    assert "crit: hard problem; fix it" in result.warnings
    assert "action: action failed" in result.warnings
