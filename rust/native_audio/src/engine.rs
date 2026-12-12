//! One open WASAPI stream. Only the callback touches its scratch buffer.
//! Capture and enhancement exchange samples through two bounded SPSC rings.

use std::os::raw::{c_ulong, c_void};
use std::ptr;
use std::sync::atomic::{AtomicU8, Ordering};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant};

use numpy::{PyReadonlyArray1, PyReadwriteArray1};
use pyo3::prelude::*;
use pyo3::types::PyDict;

use crate::device::{build_stream_parameters, StreamDirection};
use crate::portaudio_ffi as ffi;
use crate::portaudio_ffi::PortAudioRuntime;
use crate::ring::{Read, SpscSampleRing};
use crate::stats::EngineStats;
use pyo3::exceptions::PyRuntimeError;

const RING_BLOCKS: usize = 8;
const INPUT_KEEP_BLOCKS: usize = 2;
const OUTPUT_TARGET_BLOCKS: usize = 2;
const OUTPUT_MAX_BLOCKS: usize = 3;

const OPEN: u8 = 0;
const STARTED: u8 = 1;
const STOPPED: u8 = 2;
const FAILED: u8 = 3;

struct Shared {
    block: usize,
    input: SpscSampleRing,
    output: SpscSampleRing,
    state: AtomicU8,
    stats: EngineStats,
}

struct Callback {
    shared: Arc<Shared>,
    input_channels: usize,
    output_channels: usize,
    mono: Box<[f32]>,
}

struct Stream {
    raw: *mut ffi::PaStream,
    // PortAudio borrows this stable address until Pa_CloseStream returns.
    _callback: Box<Callback>,
}

// PortAudio control calls are serialized by the stream mutex. The callback
// never takes this lock, even while another thread is stopping the stream.
unsafe impl Send for Stream {}

#[pyclass]
pub struct AudioEngine {
    shared: Arc<Shared>,
    stream: Mutex<Stream>,
    // Preserve a single reader and writer even during GIL-free Python calls.
    reader: Mutex<()>,
    writer: Mutex<()>,
    _runtime: PortAudioRuntime,
}

#[pymethods]
impl AudioEngine {
    #[new]
    fn new(
        capture: (i32, i32),
        playback: (i32, i32),
        rate: i32,
        block_size: i32,
        latency: &str,
        realtime: bool,
    ) -> PyResult<Self> {
        let runtime = PortAudioRuntime::acquire()?;
        if rate <= 0 || block_size <= 0 {
            return Err(PyRuntimeError::new_err(
                "Sample rate and block size must be positive.",
            ));
        }
        let low = match latency {
            "high" => false,
            "low" => true,
            _ => return Err(PyRuntimeError::new_err("Expected low or high latency.")),
        };
        let mut input = build_stream_parameters(capture, StreamDirection::Input, low)?;
        let mut output = build_stream_parameters(playback, StreamDirection::Output, low)?;

        // WASAPI registers its callback thread with MMCSS before invoking us.
        // Request the same profile for both directions of the duplex stream.
        // PortAudio copies the settings during Pa_OpenStream.
        let mut wasapi;
        if realtime {
            wasapi = ffi::PaWasapiStreamInfo {
                size: size_of::<ffi::PaWasapiStreamInfo>() as c_ulong,
                host_api_type: ffi::PA_WASAPI,
                version: 1,
                flags: ffi::PA_WIN_WASAPI_THREAD_PRIORITY,
                thread_priority: ffi::THREAD_PRIORITY_PRO_AUDIO,
                ..Default::default()
            };
            let info = ptr::from_mut(&mut wasapi).cast();
            input.host_api_specific_stream_info = info;
            output.host_api_specific_stream_info = info;
        }

        let format = unsafe { ffi::Pa_IsFormatSupported(&input, &output, rate as f64) };
        if format != ffi::PA_NO_ERROR {
            return Err(PyRuntimeError::new_err(ffi::error_text(format)));
        }

        let block = block_size as usize;
        let shared = Arc::new(Shared {
            block,
            input: SpscSampleRing::new(block * RING_BLOCKS),
            output: SpscSampleRing::new(block * RING_BLOCKS),
            state: AtomicU8::new(OPEN),
            stats: EngineStats::default(),
        });
        let mut callback = Box::new(Callback {
            shared: shared.clone(),
            input_channels: input.channel_count as usize,
            output_channels: output.channel_count as usize,
            mono: vec![0.0; block].into_boxed_slice(),
        });
        let mut raw = ptr::null_mut();
        let error = unsafe {
            ffi::Pa_OpenStream(
                &mut raw,
                &input,
                &output,
                rate as f64,
                block_size as c_ulong,
                ffi::PA_CLIP_OFF | ffi::PA_DITHER_OFF,
                Some(audio_callback),
                ptr::from_mut(callback.as_mut()).cast(),
            )
        };
        if error != ffi::PA_NO_ERROR {
            return Err(PyRuntimeError::new_err(ffi::error_text(error)));
        }
        Ok(Self {
            shared,
            stream: Mutex::new(Stream {
                raw,
                _callback: callback,
            }),
            reader: Mutex::new(()),
            writer: Mutex::new(()),
            _runtime: runtime,
        })
    }

    fn start(&self, py: Python<'_>) -> PyResult<()> {
        py.detach(|| {
            let stream = self
                .stream
                .lock()
                .map_err(|_| PyRuntimeError::new_err("Stream lock poisoned."))?;
            self.shared
                .state
                .compare_exchange(OPEN, STARTED, Ordering::AcqRel, Ordering::Acquire)
                .map_err(|_| {
                    PyRuntimeError::new_err("An audio stream can only be started once.")
                })?;
            let error = unsafe { ffi::Pa_StartStream(stream.raw) };
            if error != ffi::PA_NO_ERROR {
                self.shared.state.store(FAILED, Ordering::Release);
                return Err(PyRuntimeError::new_err(format!(
                    "Failed to start PortAudio: {}",
                    ffi::error_text(error)
                )));
            }
            Ok(())
        })
    }

    fn stop(&self, py: Python<'_>) -> PyResult<()> {
        py.detach(|| self.close())
    }

    fn is_active(&self) -> bool {
        let Ok(stream) = self.stream.lock() else {
            return false;
        };
        self.shared.state.load(Ordering::Acquire) == STARTED
            && unsafe { ffi::Pa_IsStreamActive(stream.raw) == 1 }
    }

    fn read_input_into(
        &self,
        py: Python<'_>,
        mut output: PyReadwriteArray1<'_, f32>,
        timeout_ms: u64,
    ) -> PyResult<bool> {
        let dest = output
            .as_slice_mut()
            .map_err(|_| PyRuntimeError::new_err("Expected a contiguous float32 input buffer."))?;
        let shared = &self.shared;
        if dest.len() != shared.block {
            return Err(PyRuntimeError::new_err(format!(
                "Expected {} input frames.",
                shared.block
            )));
        }
        Ok(py.detach(|| {
            let Ok(_reader) = self.reader.lock() else {
                return false;
            };
            let start = Instant::now();
            let timeout = Duration::from_millis(timeout_ms);
            while shared.state.load(Ordering::Acquire) == STARTED {
                // The reader mutex makes this the sole input consumer.
                let (frames, stale) = unsafe {
                    shared
                        .input
                        .pop(dest, shared.block * INPUT_KEEP_BLOCKS, Read::Exact)
                };
                if stale > 0 {
                    shared.stats.input_stale.record(stale);
                }
                if frames > 0 {
                    return true;
                }
                let remaining = timeout.saturating_sub(start.elapsed());
                if remaining.is_zero() {
                    break;
                }
                thread::sleep(remaining.min(Duration::from_millis(1)));
            }
            false
        }))
    }

    fn output_queue_depth(&self) -> usize {
        self.shared.output.available()
    }

    fn target_output_queue_frames(&self) -> usize {
        self.shared.block * OUTPUT_TARGET_BLOCKS
    }

    fn write_output(&self, samples: PyReadonlyArray1<'_, f32>) -> PyResult<bool> {
        let samples = samples
            .as_slice()
            .map_err(|_| PyRuntimeError::new_err("Expected a contiguous float32 output buffer."))?;
        if self.shared.state.load(Ordering::Acquire) != STARTED {
            return Ok(false);
        }
        let _writer = self
            .writer
            .lock()
            .map_err(|_| PyRuntimeError::new_err("Output lock poisoned."))?;
        // The writer mutex makes this the sole output producer.
        let written = unsafe { self.shared.output.push(samples) };
        if !written {
            self.shared.stats.output_drop.record(samples.len());
        }
        Ok(written)
    }

    fn stats(&self, py: Python<'_>) -> PyResult<Py<PyDict>> {
        self.shared.stats.snapshot(py)
    }
}

impl AudioEngine {
    fn close(&self) -> PyResult<()> {
        let mut stream = self.stream.lock().unwrap_or_else(|e| e.into_inner());
        if stream.raw.is_null() {
            return Ok(());
        }
        let state = self.shared.state.swap(STOPPED, Ordering::AcqRel);
        let mut errors = Vec::new();
        unsafe {
            if state == STARTED {
                let rc = ffi::Pa_StopStream(stream.raw);
                if rc != ffi::PA_NO_ERROR {
                    errors.push(format!("Stop failed: {}", ffi::error_text(rc)));
                }
            }
            if state == FAILED || !errors.is_empty() {
                let rc = ffi::Pa_AbortStream(stream.raw);
                if rc != ffi::PA_NO_ERROR {
                    errors.push(format!("Abort failed: {}", ffi::error_text(rc)));
                }
            }
            let rc = ffi::Pa_CloseStream(stream.raw);
            if rc != ffi::PA_NO_ERROR {
                errors.push(format!("Close failed: {}", ffi::error_text(rc)));
            }
        }
        stream.raw = ptr::null_mut();
        if errors.is_empty() {
            Ok(())
        } else {
            Err(PyRuntimeError::new_err(errors.join("\n")))
        }
    }
}

impl Drop for AudioEngine {
    fn drop(&mut self) {
        let _ = self.close();
    }
}

unsafe extern "C" fn audio_callback(
    input: *const c_void,
    output: *mut c_void,
    frame_count: c_ulong,
    _time: *const ffi::PaStreamCallbackTimeInfo,
    flags: ffi::PaStreamCallbackFlags,
    user: *mut c_void,
) -> i32 {
    // Pa_OpenStream always receives a non-null, stream-owned Callback.
    let data = &mut *user.cast::<Callback>();
    let shared = &data.shared;
    let stats = &shared.stats;
    let frames = frame_count as usize;
    if input.is_null() || output.is_null() {
        stats.null_callbacks.fetch_add(1, Ordering::Relaxed);
        shared.state.store(FAILED, Ordering::Release);
        return ffi::PA_ABORT;
    }
    let output =
        std::slice::from_raw_parts_mut(output.cast::<f32>(), frames * data.output_channels);
    if frames > shared.block {
        output.fill(0.0);
        stats.oversized_callbacks.fetch_add(1, Ordering::Relaxed);
        shared.state.store(FAILED, Ordering::Release);
        return ffi::PA_ABORT;
    }
    if shared.state.load(Ordering::Acquire) != STARTED {
        output.fill(0.0);
        return ffi::PA_COMPLETE;
    }
    stats.observe_flags(flags);

    let input = std::slice::from_raw_parts(input.cast::<f32>(), frames * data.input_channels);
    let mono = &mut data.mono[..frames];
    let capture = if data.input_channels == 1 {
        input
    } else {
        let scale = 1.0 / data.input_channels as f32;
        for (sample, frame) in mono.iter_mut().zip(input.chunks_exact(data.input_channels)) {
            *sample = frame.iter().sum::<f32>() * scale;
        }
        &mono[..]
    };
    // PortAudio runs one callback per stream at a time.
    if !shared.input.push(capture) {
        stats.input_drop.record(frames);
    }

    let (produced, stale) =
        shared
            .output
            .pop(mono, shared.block * OUTPUT_MAX_BLOCKS, Read::PadSilence);
    if stale > 0 {
        stats.output_stale.record(stale);
    }
    if produced < frames {
        stats.underrun.record(frames - produced);
    }
    for (&sample, frame) in mono
        .iter()
        .zip(output.chunks_exact_mut(data.output_channels))
    {
        frame.fill(if sample.is_finite() {
            sample.clamp(-1.0, 1.0)
        } else {
            0.0
        });
    }
    ffi::PA_CONTINUE
}
