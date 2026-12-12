use std::ptr;

use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

use crate::portaudio_ffi as ffi;
use crate::portaudio_ffi::PortAudioRuntime;
use pyo3::exceptions::PyRuntimeError;

#[derive(Copy, Clone)]
pub(crate) enum StreamDirection {
    Input,
    Output,
}

pub(crate) fn build_stream_parameters(
    (device_id, channels): (i32, i32),
    direction: StreamDirection,
    low_latency: bool,
) -> PyResult<ffi::PaStreamParameters> {
    if channels <= 0 {
        return Err(PyRuntimeError::new_err(format!(
            "Invalid channel count {channels}; channel count must be > 0."
        )));
    }

    let info = unsafe { ffi::Pa_GetDeviceInfo(device_id).as_ref() }.ok_or_else(|| {
        PyRuntimeError::new_err(format!("Invalid PortAudio device ID {device_id}."))
    })?;

    let (direction_name, max_channels, low, high) = match direction {
        StreamDirection::Input => (
            "input",
            info.max_input_channels,
            info.default_low_input_latency,
            info.default_high_input_latency,
        ),
        StreamDirection::Output => (
            "output",
            info.max_output_channels,
            info.default_low_output_latency,
            info.default_high_output_latency,
        ),
    };

    if channels > max_channels {
        return Err(PyRuntimeError::new_err(format!(
            "Device {device_id} does not expose {channels} {direction_name} channels; max is {max_channels}."
        )));
    }

    Ok(ffi::PaStreamParameters {
        device: device_id,
        channel_count: channels,
        sample_format: ffi::PA_FLOAT32,
        suggested_latency: if low_latency { low } else { high },
        host_api_specific_stream_info: ptr::null_mut(),
    })
}

#[pyfunction]
pub fn query_audio_inventory(py: Python<'_>) -> PyResult<Py<PyDict>> {
    let runtime = PortAudioRuntime::acquire()?;

    let hostapi_count = unsafe { ffi::Pa_GetHostApiCount() };
    if hostapi_count < 0 {
        return Err(PyRuntimeError::new_err(format!(
            "Could not query PortAudio host APIs: {}",
            ffi::error_text(hostapi_count)
        )));
    }

    let mut hostapi_names = Vec::new();
    for hostapi_id in 0..hostapi_count {
        let info = unsafe { ffi::Pa_GetHostApiInfo(hostapi_id).as_ref() };
        hostapi_names.push(match info {
            Some(info) => ffi::c_string(info.name),
            None => format!("<unknown:{hostapi_id}>"),
        });
    }

    let device_count = unsafe { ffi::Pa_GetDeviceCount() };
    if device_count < 0 {
        return Err(PyRuntimeError::new_err(format!(
            "Could not query PortAudio devices: {}",
            ffi::error_text(device_count)
        )));
    }

    let devices = PyList::empty(py);
    for device_id in 0..device_count {
        let Some(info) = (unsafe { ffi::Pa_GetDeviceInfo(device_id).as_ref() }) else {
            continue;
        };
        let item = PyDict::new(py);

        item.set_item("id", device_id)?;
        item.set_item("name", ffi::c_string(info.name))?;
        item.set_item("hostapi", info.host_api)?;
        item.set_item("max_input_channels", info.max_input_channels)?;
        item.set_item("max_output_channels", info.max_output_channels)?;
        item.set_item("default_samplerate", info.default_sample_rate)?;
        if hostapi_names[info.host_api as usize].contains("WASAPI") {
            if let Some(metadata) = crate::windows_wasapi::device_metadata(device_id) {
                for (name, value) in metadata {
                    if let Some(value) = value {
                        item.set_item(name, value)?;
                    }
                }
            }
        }
        devices.append(item)?;
    }

    let out = PyDict::new(py);
    out.set_item("devices", devices)?;
    out.set_item("hostapi_names", hostapi_names)?;
    // Pin PortAudio's numeric IDs through probing and engine construction.
    out.set_item("session", Py::new(py, runtime)?)?;
    Ok(out.unbind())
}

#[pyfunction]
pub fn check_settings(
    device_id: i32,
    channels: i32,
    samplerate: i32,
    output: bool,
) -> PyResult<()> {
    let _runtime = PortAudioRuntime::acquire()?;
    let direction = if output {
        StreamDirection::Output
    } else {
        StreamDirection::Input
    };
    let params = build_stream_parameters((device_id, channels), direction, false)?;
    let (input, output) = if output {
        (ptr::null(), &params as *const _)
    } else {
        (&params as *const _, ptr::null())
    };
    let error = unsafe { ffi::Pa_IsFormatSupported(input, output, samplerate as f64) };
    if error != ffi::PA_NO_ERROR {
        return Err(PyRuntimeError::new_err(ffi::error_text(error)));
    }
    Ok(())
}
