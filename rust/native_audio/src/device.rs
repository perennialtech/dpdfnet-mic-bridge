use std::ptr;

use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

use crate::errors::runtime_error;
use crate::portaudio_ffi as ffi;
use crate::runtime::PortAudioRuntime;

#[derive(Copy, Clone)]
pub(crate) enum StreamDirection {
    Input,
    Output,
}

pub(crate) fn build_stream_parameters(
    device_id: i32,
    channels: i32,
    direction: StreamDirection,
    low_latency: bool,
) -> PyResult<ffi::PaStreamParameters> {
    if device_id < 0 {
        return Err(runtime_error(format!(
            "Invalid PortAudio device ID {device_id}."
        )));
    }

    if channels <= 0 {
        return Err(runtime_error(format!(
            "Invalid channel count {channels}; channel count must be > 0."
        )));
    }

    let info = unsafe { ffi::Pa_GetDeviceInfo(device_id).as_ref() }
        .ok_or_else(|| runtime_error(format!("Invalid PortAudio device ID {device_id}.")))?;

    let (max_channels, suggested_latency, direction_name) = match direction {
        StreamDirection::Input => {
            let latency = if low_latency {
                info.default_low_input_latency
            } else {
                info.default_high_input_latency
            };
            (info.max_input_channels, latency, "input")
        }
        StreamDirection::Output => {
            let latency = if low_latency {
                info.default_low_output_latency
            } else {
                info.default_high_output_latency
            };
            (info.max_output_channels, latency, "output")
        }
    };

    if channels > max_channels {
        return Err(runtime_error(format!(
            "Device {device_id} does not expose {channels} {direction_name} channels; max is {max_channels}."
        )));
    }

    Ok(ffi::PaStreamParameters {
        device: device_id,
        channel_count: channels,
        sample_format: ffi::PA_FLOAT32,
        suggested_latency,
        host_api_specific_stream_info: ptr::null_mut(),
    })
}

#[pyfunction]
pub fn query_audio_inventory(py: Python<'_>) -> PyResult<Py<PyDict>> {
    let runtime = PortAudioRuntime::acquire()?;

    let hostapi_count = unsafe { ffi::Pa_GetHostApiCount() };
    if hostapi_count < 0 {
        return Err(runtime_error(format!(
            "Could not query PortAudio host APIs: {}",
            ffi::error_text(hostapi_count)
        )));
    }

    let mut hostapi_names = Vec::new();
    for hostapi_id in 0..hostapi_count {
        let info_ptr = unsafe { ffi::Pa_GetHostApiInfo(hostapi_id) };
        if info_ptr.is_null() {
            hostapi_names.push(format!("<unknown:{hostapi_id}>"));
            continue;
        }

        let info = unsafe { *info_ptr };
        hostapi_names.push(ffi::c_string(info.name));
    }

    let device_count = unsafe { ffi::Pa_GetDeviceCount() };
    if device_count < 0 {
        return Err(runtime_error(format!(
            "Could not query PortAudio devices: {}",
            ffi::error_text(device_count)
        )));
    }

    let devices = PyList::empty(py);
    for device_id in 0..device_count {
        let info_ptr = unsafe { ffi::Pa_GetDeviceInfo(device_id) };
        if info_ptr.is_null() {
            continue;
        }

        let info = unsafe { *info_ptr };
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
    let params = build_stream_parameters(device_id, channels, direction, false)?;
    let (input, output) = if output {
        (ptr::null(), &params as *const _)
    } else {
        (&params as *const _, ptr::null())
    };
    let error = unsafe { ffi::Pa_IsFormatSupported(input, output, samplerate as f64) };
    if error != ffi::PA_NO_ERROR {
        return Err(runtime_error(ffi::error_text(error)));
    }
    Ok(())
}
