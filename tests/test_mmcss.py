import ctypes
from ctypes import wintypes
from types import SimpleNamespace

import pytest

from dpdfnet_mic_bridge.realtime_env import windows as rt


class Function:
    def __init__(self, result):
        self.result = result
        self.calls = []

    def __call__(self, *args):
        self.calls.append(args)
        return self.result


def test_pointer_sized_mmcss_handle_setup_and_cleanup(monkeypatch):
    handle = 0x123456789ABC
    library = SimpleNamespace(
        AvSetMmThreadCharacteristicsW=Function(handle),
        AvSetMmThreadPriority=Function(1),
        AvRevertMmThreadCharacteristics=Function(1),
    )
    monkeypatch.setattr(
        ctypes, "WinDLL", lambda *args, **kwargs: library, raising=False
    )
    monkeypatch.setattr(ctypes, "get_last_error", lambda: 0, raising=False)
    with rt.worker_tuning("auto") as result:
        assert result.ok
        assert not library.AvRevertMmThreadCharacteristics.calls
    assert library.AvSetMmThreadCharacteristicsW.restype == wintypes.HANDLE
    assert library.AvSetMmThreadPriority.argtypes == [wintypes.HANDLE, ctypes.c_int]
    assert library.AvSetMmThreadPriority.calls[0][0] == handle
    assert library.AvRevertMmThreadCharacteristics.argtypes == [wintypes.HANDLE]
    assert library.AvRevertMmThreadCharacteristics.calls == [(handle,)]


def test_worker_tuning_off_and_failed(monkeypatch):
    def unavailable(*args, **kwargs):
        raise OSError("no permission")

    monkeypatch.setattr(ctypes, "WinDLL", unavailable, raising=False)
    with rt.worker_tuning("off") as result:
        assert result.ok and not result.warnings
    with rt.worker_tuning("auto") as result:
        assert not result.ok
        assert result.warnings == (
            "windows.worker_mmcss: MMCSS setup failed for Pro Audio: no permission",
        )
    with pytest.raises(RuntimeError, match="strict realtime mode"):
        with rt.worker_tuning("strict"):
            pytest.fail("Should fail before starting the worker")


def test_strict_failure_releases_timer(monkeypatch):
    library = SimpleNamespace(
        GetCurrentProcess=Function(0x123456789ABC),
        SetPriorityClass=Function(0),
        timeBeginPeriod=Function(0),
        timeEndPeriod=Function(0),
    )
    monkeypatch.setattr(
        ctypes, "WinDLL", lambda *args, **kwargs: library, raising=False
    )
    monkeypatch.setattr(ctypes, "get_last_error", lambda: 5, raising=False)
    monkeypatch.setattr(rt, "checks", lambda: ())
    with pytest.raises(RuntimeError, match="SetPriorityClass failed with error 5"):
        with rt.process_tuning("strict"):
            pytest.fail("Strict mode requires process priority")
    assert library.SetPriorityClass.calls == [(0x123456789ABC, rt.HIGH_PRIORITY_CLASS)]
    assert library.timeBeginPeriod.calls == library.timeEndPeriod.calls == [(1,)]


def test_duplicate_registration_on_the_enhancement_worker_is_still_a_failure(
    monkeypatch,
):
    def already_registered(*args):
        raise OSError(1552, "Thread already in a task")

    avrt = SimpleNamespace(
        AvSetMmThreadCharacteristicsW=already_registered,
        AvSetMmThreadPriority=Function(1),
        AvRevertMmThreadCharacteristics=Function(1),
    )
    monkeypatch.setattr(ctypes, "WinDLL", lambda *args, **kwargs: avrt, raising=False)
    with pytest.raises(RuntimeError, match="1552"):
        with rt.worker_tuning("strict"):
            pytest.fail("Duplicate registration must fail in strict mode")
    with rt.worker_tuning("auto") as result:
        assert "1552" in result.warnings[0]
    assert not avrt.AvRevertMmThreadCharacteristics.calls


def test_process_priority_preserves_the_full_pseudo_handle(monkeypatch):
    handle = wintypes.HANDLE(-1).value
    library = SimpleNamespace(
        GetCurrentProcess=Function(handle),
        SetPriorityClass=Function(1),
        timeBeginPeriod=Function(0),
        timeEndPeriod=Function(0),
    )
    monkeypatch.setattr(
        ctypes, "WinDLL", lambda *args, **kwargs: library, raising=False
    )
    monkeypatch.setattr(rt, "checks", lambda: ())
    with rt.process_tuning("strict") as result:
        assert result.actions[0].status == "applied"
    assert library.GetCurrentProcess.restype == wintypes.HANDLE
    assert library.SetPriorityClass.argtypes == [wintypes.HANDLE, wintypes.DWORD]
    assert library.SetPriorityClass.restype == wintypes.BOOL
    assert library.SetPriorityClass.calls == [(handle, rt.HIGH_PRIORITY_CLASS)]
