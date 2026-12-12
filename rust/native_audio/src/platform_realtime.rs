pub(crate) const THREAD_RT_NOT_REQUESTED: u8 = 0;
pub(crate) const THREAD_RT_PENDING: u8 = 1;
pub(crate) const THREAD_RT_CONFIGURED: u8 = 2;
pub(crate) const THREAD_RT_FAILED: u8 = 3;

pub(crate) struct ThreadRealtimeResult {
    pub(crate) status: u8,
    pub(crate) error_code: i32,
}

pub(crate) fn thread_realtime_status_name(status: u8) -> &'static str {
    match status {
        THREAD_RT_NOT_REQUESTED => "not_requested",
        THREAD_RT_PENDING => "pending",
        THREAD_RT_CONFIGURED => "configured",
        THREAD_RT_FAILED => "failed",
        _ => "unknown",
    }
}

pub(crate) fn configure_current_audio_thread() -> ThreadRealtimeResult {
    use windows_sys::Win32::Foundation::GetLastError;
    use windows_sys::Win32::System::Threading::{
        AvSetMmThreadCharacteristicsW, AvSetMmThreadPriority, AVRT_PRIORITY_CRITICAL,
    };

    let mut task_index: u32 = 0;
    let handle =
        unsafe { AvSetMmThreadCharacteristicsW(windows_sys::w!("Pro Audio"), &mut task_index) };
    if handle.is_null() {
        return ThreadRealtimeResult {
            status: THREAD_RT_FAILED,
            error_code: unsafe { GetLastError() as i32 },
        };
    }

    let ok = unsafe { AvSetMmThreadPriority(handle, AVRT_PRIORITY_CRITICAL) };
    if ok == 0 {
        return ThreadRealtimeResult {
            status: THREAD_RT_FAILED,
            error_code: unsafe { GetLastError() as i32 },
        };
    }

    ThreadRealtimeResult {
        status: THREAD_RT_CONFIGURED,
        error_code: 0,
    }
}
