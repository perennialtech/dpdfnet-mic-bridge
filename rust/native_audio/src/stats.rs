//! The callback only increments atomics. Python reads them off the audio thread.
use std::sync::atomic::{AtomicI32, AtomicU64, AtomicU8, Ordering};

use pyo3::prelude::*;
use pyo3::types::PyDict;

use crate::{platform_realtime, portaudio_ffi as ffi};

#[derive(Default)]
pub(crate) struct Loss {
    blocks: AtomicU64,
    frames: AtomicU64,
}

impl Loss {
    pub fn record(&self, frames: usize) {
        self.blocks.fetch_add(1, Ordering::Relaxed);
        self.frames.fetch_add(frames as u64, Ordering::Relaxed);
    }
}

const FLAGS: [(ffi::PaStreamCallbackFlags, &str); 5] = [
    (ffi::PA_INPUT_UNDERFLOW, "portaudio_input_underflow"),
    (ffi::PA_INPUT_OVERFLOW, "portaudio_input_overflow"),
    (ffi::PA_OUTPUT_UNDERFLOW, "portaudio_output_underflow"),
    (ffi::PA_OUTPUT_OVERFLOW, "portaudio_output_overflow"),
    (ffi::PA_PRIMING_OUTPUT, "portaudio_priming_output"),
];

#[derive(Default)]
pub(crate) struct EngineStats {
    pub input_drop: Loss,
    pub input_stale: Loss,
    pub output_drop: Loss,
    pub output_stale: Loss,
    pub underrun: Loss,
    flags: [AtomicU64; FLAGS.len()],
    pub oversized_callbacks: AtomicU64,
    pub null_callbacks: AtomicU64,
    pub realtime: AtomicU8,
    pub realtime_error: AtomicI32,
}

impl EngineStats {
    pub fn observe_flags(&self, flags: ffi::PaStreamCallbackFlags) {
        if flags != 0 {
            for ((mask, _), count) in FLAGS.iter().zip(&self.flags) {
                if flags & mask != 0 {
                    count.fetch_add(1, Ordering::Relaxed);
                }
            }
        }
    }

    pub fn snapshot(&self, py: Python<'_>) -> PyResult<Py<PyDict>> {
        let out = PyDict::new(py);
        for (name, loss) in [
            ("input_ring_dropped", &self.input_drop),
            ("input_stale_dropped", &self.input_stale),
            ("output_ring_dropped", &self.output_drop),
            ("output_stale_dropped", &self.output_stale),
            ("output_underrun", &self.underrun),
        ] {
            out.set_item(
                format!("{name}_blocks"),
                loss.blocks.load(Ordering::Relaxed),
            )?;
            out.set_item(
                format!("{name}_frames"),
                loss.frames.load(Ordering::Relaxed),
            )?;
        }
        for ((_, name), count) in FLAGS.iter().zip(&self.flags) {
            out.set_item(*name, count.load(Ordering::Relaxed))?;
        }
        out.set_item(
            "oversized_callback_count",
            self.oversized_callbacks.load(Ordering::Relaxed),
        )?;
        out.set_item(
            "null_callback_count",
            self.null_callbacks.load(Ordering::Relaxed),
        )?;
        out.set_item(
            "callback_realtime_status",
            platform_realtime::thread_realtime_status_name(self.realtime.load(Ordering::Acquire)),
        )?;
        out.set_item(
            "callback_realtime_error_code",
            self.realtime_error.load(Ordering::Relaxed),
        )?;
        Ok(out.unbind())
    }
}
