//! Query Windows audio endpoint properties through PortAudio's WASAPI IMMDevice.
//! The returned IMMDevice is borrowed from PortAudio and is valid while the
//! caller holds PortAudioRuntime.
use std::ffi::c_void;
use std::ptr;

use windows_sys::core::IUnknown_Vtbl;
use windows_sys::Win32::Devices::Properties::{
    DEVPKEY_Device_ContainerId, DEVPKEY_Device_DeviceDesc, DEVPKEY_Device_Manufacturer,
    DEVPKEY_Device_MatchingDeviceId,
};
use windows_sys::Win32::Foundation::{DEVPROPKEY, PROPERTYKEY};
use windows_sys::Win32::Media::Audio::PKEY_AudioEndpoint_JackSubType;
use windows_sys::Win32::System::Com::StructuredStorage::{PropVariantClear, PROPVARIANT};
use windows_sys::Win32::System::Variant::{VT_CLSID, VT_LPWSTR};

#[repr(C)]
struct ImmDeviceVtbl {
    base: IUnknown_Vtbl,
    activate: usize,
    open_property_store: unsafe extern "system" fn(*mut c_void, u32, *mut *mut c_void) -> i32,
    get_id: usize,
    get_state: usize,
}

#[repr(C)]
struct PropertyStoreVtbl {
    base: IUnknown_Vtbl,
    get_count: usize,
    get_at: usize,
    get_value: unsafe extern "system" fn(*mut c_void, *const PROPERTYKEY, *mut PROPVARIANT) -> i32,
    set_value: usize,
    commit: usize,
}

extern "C" {
    fn PaWasapi_GetIMMDevice(device: i32, imm_device: *mut *mut c_void) -> i32;
}

fn key(DEVPROPKEY { fmtid, pid }: DEVPROPKEY) -> PROPERTYKEY {
    PROPERTYKEY { fmtid, pid }
}

unsafe fn property(store: *mut c_void, key: &PROPERTYKEY) -> Option<String> {
    let vtbl = &**(store as *const *const PropertyStoreVtbl);
    let mut value = PROPVARIANT::default();
    if (vtbl.get_value)(store, key, &mut value) < 0 {
        return None;
    }
    let data = value.Anonymous.Anonymous;
    let result = match data.vt {
        VT_LPWSTR if !data.Anonymous.pwszVal.is_null() => {
            let ptr = data.Anonymous.pwszVal;
            let mut length = 0;
            while length < 4096 && *ptr.add(length) != 0 {
                length += 1;
            }
            if length == 4096 {
                None
            } else {
                Some(String::from_utf16_lossy(std::slice::from_raw_parts(
                    ptr, length,
                )))
            }
        }
        VT_CLSID if !data.Anonymous.puuid.is_null() => {
            let guid = &*data.Anonymous.puuid;
            let tail = u64::from_be_bytes(guid.data4);
            Some(format!(
                "{:08x}-{:04x}-{:04x}-{:04x}-{:012x}",
                guid.data1,
                guid.data2,
                guid.data3,
                tail >> 48,
                tail & 0xffff_ffff_ffff
            ))
        }
        _ => None,
    };
    PropVariantClear(&mut value);
    result
}

pub(crate) fn device_metadata(device_index: i32) -> Option<[(&'static str, Option<String>); 5]> {
    unsafe {
        let mut device = ptr::null_mut();
        if PaWasapi_GetIMMDevice(device_index, &mut device) != 0 || device.is_null() {
            return None;
        }
        let vtbl = &**(device as *const *const ImmDeviceVtbl);
        let mut store = ptr::null_mut();
        if (vtbl.open_property_store)(device, 0, &mut store) < 0 || store.is_null() {
            return None;
        }
        let metadata = [
            ("container_id", &key(DEVPKEY_Device_ContainerId)),
            ("device_description", &key(DEVPKEY_Device_DeviceDesc)),
            ("manufacturer", &key(DEVPKEY_Device_Manufacturer)),
            ("matching_device_id", &key(DEVPKEY_Device_MatchingDeviceId)),
            ("jack_subtype", &PKEY_AudioEndpoint_JackSubType),
        ]
        .map(|(name, key)| (name, property(store, key)));
        let store_vtbl = &**(store as *const *const PropertyStoreVtbl);
        (store_vtbl.base.Release)(store);
        Some(metadata)
    }
}
