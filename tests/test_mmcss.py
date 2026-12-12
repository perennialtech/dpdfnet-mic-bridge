import ctypes
from ctypes import wintypes
from types import SimpleNamespace

import pytest

from dpdfnet_mic_bridge.realtime_env import threading as rt, windows
from dpdfnet_mic_bridge.realtime_env.types import RuntimeTuningRequest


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
    result = rt._configure_windows_mmcss(RuntimeTuningRequest(mode="auto"), "worker")
    assert result.ok
    assert library.AvSetMmThreadCharacteristicsW.restype == wintypes.HANDLE
    assert library.AvSetMmThreadPriority.argtypes == [wintypes.HANDLE, ctypes.c_int]
    assert library.AvSetMmThreadPriority.calls[0][0] == handle
    rt.close_thread_realtime_context()
    assert library.AvRevertMmThreadCharacteristics.argtypes == [wintypes.HANDLE]
    assert library.AvRevertMmThreadCharacteristics.calls == [(handle,)]


def test_duplicate_registration_on_the_enhancement_worker_is_still_a_failure(
    monkeypatch,
):
    def already_registered(*args):
        raise OSError(1552, "Thread already in a task")

    avrt = SimpleNamespace(AvSetMmThreadCharacteristicsW=already_registered)
    monkeypatch.setattr(rt, "_load_avrt", lambda: avrt)
    result = rt.configure_realtime_worker_thread(RuntimeTuningRequest(mode="strict"))
    with pytest.raises(RuntimeError, match="1552"):
        result.ensure("strict", "worker thread")
    result.ensure("auto", "worker thread")
    assert "1552" in result.warning_lines[0]


def test_process_priority_preserves_the_full_pseudo_handle(monkeypatch):
    handle = wintypes.HANDLE(-1).value
    library = SimpleNamespace(
        GetCurrentProcess=Function(handle), SetPriorityClass=Function(1)
    )
    monkeypatch.setattr(
        ctypes, "WinDLL", lambda *args, **kwargs: library, raising=False
    )
    result = windows.apply_process_priority()
    assert result.status == "applied"
    assert library.GetCurrentProcess.restype == wintypes.HANDLE
    assert library.SetPriorityClass.argtypes == [wintypes.HANDLE, wintypes.DWORD]
    assert library.SetPriorityClass.calls == [(handle, windows.HIGH_PRIORITY_CLASS)]
