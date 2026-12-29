use std::path::PathBuf;

fn main() {
    let manifest_dir = PathBuf::from(std::env::var("CARGO_MANIFEST_DIR").unwrap());
    let c_dir = manifest_dir.join("../c").canonicalize().expect("host/c directory not found");

    println!("cargo:rustc-link-search=native={}", c_dir.display());
    println!("cargo:rustc-link-lib=dylib=c64streamer");
    println!("cargo:rustc-link-arg=-Wl,-rpath,{}", c_dir.display());
    println!("cargo:rerun-if-changed={}", c_dir.join("include/c64_streamer.h").display());
    println!("cargo:rerun-if-changed={}", c_dir.join("libc64streamer.so").display());
}
