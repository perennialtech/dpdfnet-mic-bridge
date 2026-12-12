use std::env;

fn main() {
    if env::var("CARGO_CFG_TARGET_OS").as_deref() != Ok("windows") {
        panic!("The PortAudio extension is only used on Windows.");
    }
    println!("cargo:rerun-if-env-changed=PORTAUDIO_LIB_DIR");
    println!("cargo:rerun-if-env-changed=PORTAUDIO_LIB_NAME");

    if let Ok(dir) = env::var("PORTAUDIO_LIB_DIR") {
        println!("cargo:rustc-link-search=native={dir}");
    }

    if let Ok(name) = env::var("PORTAUDIO_LIB_NAME") {
        println!("cargo:rustc-link-lib={name}");
        return;
    }

    if vcpkg::find_package("portaudio").is_err() {
        println!("cargo:rustc-link-lib=portaudio");
    }
}
