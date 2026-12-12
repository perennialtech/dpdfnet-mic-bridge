mod device;
mod engine;
mod portaudio_ffi;
mod ring;
mod stats;
#[cfg(windows)]
mod windows_wasapi;

use pyo3::prelude::*;

#[pymodule]
fn _native_audio(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(device::query_audio_inventory, m)?)?;
    m.add_function(wrap_pyfunction!(device::check_settings, m)?)?;
    m.add_class::<engine::AudioEngine>()?;
    Ok(())
}
