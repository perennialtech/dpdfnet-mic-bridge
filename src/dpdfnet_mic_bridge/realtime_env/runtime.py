"""Apply only the requested process settings, scoped to one bridge run."""

from contextlib import contextmanager
import os
import platform

from .types import RuntimeTuningRequest, TuningResult


@contextmanager
def process_tuning(request: RuntimeTuningRequest):
    if request.mode == "off":
        yield TuningResult()
        return

    if platform.system() == "Windows":
        from . import windows

        checks = (
            windows.check_mmcss_service(),
            windows.check_audio_service(),
            windows.check_power_plan(),
        )
        timer = windows.WindowsTimerResolution(request.windows_timer_ms)
        try:
            result = TuningResult(
                checks=checks, actions=(windows.apply_process_priority(), timer.begin())
            )
            result.ensure(request.mode, "process realtime setup")
            yield result
        finally:
            timer.end()
    else:
        from . import linux

        if os.geteuid() == 0:
            if request.mode == "strict":
                raise RuntimeError("Use strict realtime mode as a normal user.")
            yield TuningResult()
            return
        result = TuningResult(
            checks=(linux.check_nice_limit(request.linux_nice),),
            actions=(linux.apply_process_priority(request.linux_nice),),
        )
        result.ensure(request.mode, "process realtime setup")
        yield result


def lock_memory_after_model_load(request: RuntimeTuningRequest):
    if request.mode == "off":
        return
    from . import linux

    size = request.linux_memlock_kb
    result = TuningResult(
        checks=(linux.check_memlock_limit(size),),
        actions=(linux.lock_current_process_memory(size),),
    )
    result.ensure(request.mode, "memory locking")
