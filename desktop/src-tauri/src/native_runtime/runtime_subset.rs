use std::{
    collections::BTreeSet,
    fs::{self, File},
    io,
    path::{Path, PathBuf},
};

use super::{
    ensure_directory, locate_file, private_directory, regular_file, remove_directory_if_present,
    verify_hash, HostResult, Manifest,
};

pub(super) fn postgres(edition: &Path, root: &Path, manifest: &Manifest) -> HostResult<()> {
    copy(
        edition,
        root,
        manifest,
        "runtime/postgres/",
        private_directory::create,
        "desktop_native_database_runtime_unavailable",
    )
}

pub(super) fn service_runtime(edition: &Path, root: &Path, manifest: &Manifest) -> HostResult<()> {
    let error = "desktop_native_service_python_unavailable";
    private_directory::create(root).map_err(|_| error)?;
    copy(
        edition,
        &root.join("python"),
        manifest,
        "runtime/python/",
        private_directory::create,
        error,
    )?;
    // Private Python dependencies include extension DLLs loaded by the service process.
    copy(
        edition,
        &root.join("app"),
        manifest,
        "runtime/app/",
        private_directory::create,
        error,
    )
}

pub(super) fn ensure_client_python(edition: &Path, root: &Path, manifest: &Manifest) -> HostResult<()> {
    let error = "desktop_native_service_python_unavailable";
    private_directory::create(root).map_err(|_| error)?;
    let python = root.join("python");
    if regular_file(&python.join("python.exe")).is_ok() {
        private_directory::create(&python).map_err(|_| error)?;
        return Ok(());
    }

    // Inventory and detach also read Codex configuration before the services start.
    let staging = root.join("python-staging");
    copy(edition, &staging, manifest, "runtime/python/", private_directory::create, error)?;
    remove_directory_if_present(&python)?;
    fs::rename(staging, python).map_err(|_| error.into())
}

pub(super) fn sandbox_python(
    edition: &Path,
    root: &Path,
    manifest: &Manifest,
) -> HostResult<PathBuf> {
    copy(
        edition,
        root,
        manifest,
        "runtime/python/",
        private_directory::create_public_runtime,
        "desktop_native_sandbox_runtime_unavailable",
    )?;
    Ok(root.join("python.exe"))
}

fn copy(
    edition: &Path,
    root: &Path,
    manifest: &Manifest,
    prefix: &str,
    create_root: fn(&Path) -> io::Result<()>,
    error: &str,
) -> HostResult<()> {
    let unavailable = || error.to_owned();
    remove_directory_if_present(root)?;
    create_root(root).map_err(|_| unavailable())?;
    let mut source_dirs = BTreeSet::new();
    let mut target_dirs = BTreeSet::new();
    let mut buffer = vec![0; 64 * 1024];
    for (name, checksum) in manifest.files.range(prefix.to_owned()..) {
        let Some(relative) = name.strip_prefix(prefix) else {
            break;
        };
        let (source, _) = locate_file(edition, name, &mut source_dirs)?;
        let target = root.join(relative);
        let mut directory = root.to_path_buf();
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
        let (target, stamp) = locate_file(root, relative, &mut target_dirs)?;
        verify_hash(&target, checksum, stamp, &mut buffer)?;
    }
    Ok(())
}
