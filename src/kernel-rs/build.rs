//! Gives the kernel a short hash of its own source (`heroshooter::SOURCE`), so
//! that a replay's fingerprint changes when the rules do.
use std::path::Path;

fn main() {
    let dir = Path::new(env!("CARGO_MANIFEST_DIR")).join("src");
    let mut files: Vec<_> = std::fs::read_dir(&dir).expect("the kernel's src folder").filter_map(|e| e.ok()).map(|e| e.path()).filter(|p| p.extension().is_some_and(|x| x == "rs")).collect();
    files.sort();
    // FNV-1a, 64 bits: small, fixed, and the same on every machine
    let mut hash: u64 = 0xcbf29ce484222325;
    for f in &files {
        println!("cargo:rerun-if-changed={}", f.display());
        for b in std::fs::read(f).expect("a kernel source file") {
            if b != b'\r' {
                hash ^= b as u64;
                hash = hash.wrapping_mul(0x100000001b3);
            }
        }
    }
    println!("cargo:rustc-env=HS_KERNEL_SOURCE={hash:016x}");
}
