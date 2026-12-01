use std::{
    collections::BTreeSet,
    fs::File,
    io,
    path::{Path, PathBuf},
};

use super::{
    ensure_directory, locate_file, private_directory, remove_directory_if_present, verify_hash,
    HostResult, Manifest,
};

const PUBLIC_PYTHON: &str = "runtime/python/";

pub(super) fn prepare(edition: &Path, state: &Path, manifest: &Manifest) -> HostResult<PathBuf> {
    let root = state.join("sandbox-python");
    let unavailable = || "desktop_native_sandbox_runtime_unavailable".to_owned();
    remove_directory_if_present(&root)?;
    private_directory::create_public_runtime(&root).map_err(|_| unavailable())?;
    let mut source_dirs = BTreeSet::new();
    let mut target_dirs = BTreeSet::new();
    for (name, checksum) in manifest.files.range(PUBLIC_PYTHON.to_owned()..) {
        let Some(relative) = name.strip_prefix(PUBLIC_PYTHON) else {
            break;
        };
        let (source, _) = locate_file(edition, name, &mut source_dirs)?;
        let target = root.join(relative);
        let mut directory = root.clone();
        if let Some(parent) = Path::new(relative).parent() {
            for part in parent.components() {
                directory.push(part);
                if target_dirs.insert(directory.clone()) {
                    ensure_directory(&directory).map_err(|_| unavailable())?;
                }
            }
        }
        // Create files under the new DACL so no ACL from WindowsApps is copied.
        let mut output = File::create_new(&target).map_err(|_| unavailable())?;
        let mut input = File::open(source).map_err(|_| unavailable())?;
        io::copy(&mut input, &mut output).map_err(|_| unavailable())?;
        drop(output);
        let (target, stamp) = locate_file(&root, relative, &mut target_dirs)?;
        verify_hash(&target, checksum, stamp, &mut [0; 64 * 1024])?;
    }
    Ok(root.join("python.exe"))
}
