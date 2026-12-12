"""Realtime setup for the current Python worker thread."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import threading

from .types import AppliedAction, RuntimeTuningRequest, ThreadTuningResult

AVRT_PRIORITY_CRITICAL = 2

_thread_state = threading.local()


def _load_avrt():
    avrt = ctypes.WinDLL("avrt", use_last_error=True)
    avrt.AvSetMmThreadCharacteristicsW.argtypes = [
        wintypes.LPCWSTR,
        ctypes.POINTER(wintypes.DWORD),
    ]
    avrt.AvSetMmThreadCharacteristicsW.restype = wintypes.HANDLE
    avrt.AvSetMmThreadPriority.argtypes = [wintypes.HANDLE, ctypes.c_int]
    avrt.AvSetMmThreadPriority.restype = wintypes.BOOL
    avrt.AvRevertMmThreadCharacteristics.argtypes = [wintypes.HANDLE]
    avrt.AvRevertMmThreadCharacteristics.restype = wintypes.BOOL
    return avrt


def _configure_windows_mmcss(
    request: RuntimeTuningRequest, role: str
) -> ThreadTuningResult:
    task = request.windows_mmcss_task
    try:
        avrt = _load_avrt()
        task_index = wintypes.DWORD()
        handle = avrt.AvSetMmThreadCharacteristicsW(
            ctypes.c_wchar_p(task), ctypes.byref(task_index)
        )
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        _thread_state.mmcss_handle = handle
        if not avrt.AvSetMmThreadPriority(handle, AVRT_PRIORITY_CRITICAL):
            raise ctypes.WinError(ctypes.get_last_error())
    except OSError as exc:
        action = AppliedAction(
            "windows.worker_mmcss",
            "Windows worker MMCSS",
            "failed",
            f"MMCSS setup failed for {task}: {exc}",
        )
    else:
        action = AppliedAction(
            "windows.worker_mmcss",
            "Windows worker MMCSS",
            "applied",
            f"Configured MMCSS task {task}",
        )
    return ThreadTuningResult(True, role, actions=(action,))


def close_thread_realtime_context() -> None:
    handle = getattr(_thread_state, "mmcss_handle", None)
    if handle:
        try:
            _load_avrt().AvRevertMmThreadCharacteristics(handle)
        finally:
            _thread_state.mmcss_handle = None


def configure_realtime_worker_thread(
    request: RuntimeTuningRequest,
) -> ThreadTuningResult:
    if request.mode == "off":
        return ThreadTuningResult(False, "realtime_worker")
    return _configure_windows_mmcss(request, "realtime_worker")
