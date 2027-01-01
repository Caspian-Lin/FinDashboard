use std::{
    collections::BTreeSet,
    fs::{self, File},
    io,
    path::{Path, PathBuf},
};

use super::{
    ensure_directory, locate_file, private_directory, regular_file, remove_directory_if_present,
    startup, verify_file, verify_hash, HostResult, Manifest, Progress, StartupProgress, MANIFEST,
    SANDBOX_LAUNCHER,
};

pub(super) fn postgres(
    edition: &Path,
    root: &Path,
    manifest: &Manifest,
    emit: &dyn Fn(Progress),
) -> HostResult<()> {
    copy(
        edition,
        root,
        manifest,
        "runtime/postgres/",
        private_directory::create,
        "desktop_native_database_runtime_unavailable",
        Some(("database", emit)),
    )
}

pub(super) fn service_runtime(
    edition: &Path,
    root: &Path,
    manifest: &Manifest,
    emit: &dyn Fn(Progress),
) -> HostResult<()> {
    let error = "desktop_native_service_python_unavailable";
    private_directory::create(root).map_err(|_| error)?;
    copy(
        edition,
        &root.join("python"),
        manifest,
        "runtime/python/",
        private_directory::create,
        error,
        Some(("service", emit)),
    )?;
    // Private Python dependencies include extension DLLs loaded by the service process.
    copy(
        edition,
        &root.join("app"),
        manifest,
        "runtime/app/",
        private_directory::create,
        error,
        Some(("dependencies", emit)),
    )?;
    // The Git wrapper also launches sibling executables from its distribution.
    copy(
        edition,
        &root.join("git"),
        manifest,
        "runtime/git/",
        private_directory::create,
        "desktop_native_git_runtime_unavailable",
        Some(("tools", emit)),
    )
}

pub(super) fn ensure_client_python(
    edition: &Path,
    root: &Path,
    manifest: &Manifest,
) -> HostResult<()> {
    let error = "desktop_native_service_python_unavailable";
    private_directory::create(root).map_err(|_| error)?;
    let python = root.join("python");
    if regular_file(&python.join("python.exe")).is_ok() {
        private_directory::create(&python).map_err(|_| error)?;
        return Ok(());
    }

    // Inventory and detach also read Codex configuration before the services start.
    let staging = root.join("python-staging");
    copy(
        edition,
        &staging,
        manifest,
        "runtime/python/",
        private_directory::create,
        error,
        None,
    )?;
    remove_directory_if_present(&python)?;
    fs::rename(staging, python).map_err(|_| error.into())
}

pub(super) fn sandbox_python(
    edition: &Path,
    root: &Path,
    manifest: &Manifest,
    emit: &dyn Fn(Progress),
) -> HostResult<PathBuf> {
    copy(
        edition,
        root,
        manifest,
        "runtime/python/",
        private_directory::create_public_runtime,
        "desktop_native_sandbox_runtime_unavailable",
        Some(("sandbox", emit)),
    )?;
    Ok(root.join("python.exe"))
}

pub(super) fn sandbox_launcher(edition: &Path, root: &Path, manifest: &Manifest) -> HostResult<()> {
    let error = "desktop_native_sandbox_runtime_unavailable";
    remove_directory_if_present(root)?;
    private_directory::create(root).map_err(|_| error)?;
    ensure_directory(&root.join("runtime")).map_err(|_| error)?;
    let (source, _) = locate_file(edition, SANDBOX_LAUNCHER, &mut BTreeSet::new())?;
    // Create the launcher under the private DACL without inheriting WindowsApps ACLs.
    let mut output = File::create_new(root.join(SANDBOX_LAUNCHER)).map_err(|_| error)?;
    let mut input = File::open(source).map_err(|_| error)?;
    io::copy(&mut input, &mut output).map_err(|_| error)?;
    drop(output);
    verify_file(root, manifest, SANDBOX_LAUNCHER)?;
    let marker = File::create_new(root.join(MANIFEST)).map_err(|_| error)?;
    serde_json::to_writer(marker, manifest).map_err(|_| error.into())
}

fn copy(
    edition: &Path,
    root: &Path,
    manifest: &Manifest,
    prefix: &str,
    create_root: fn(&Path) -> io::Result<()>,
    error: &str,
    progress: Option<(&'static str, &dyn Fn(Progress))>,
) -> HostResult<()> {
    // Count the same manifest range as the copy loop. Every batch is local to this directory.
    let entries = || {
        manifest
            .files
            .range(prefix.to_owned()..)
            .map_while(|(name, checksum)| {
                name.strip_prefix(prefix)
                    .map(|relative| (name, relative, checksum))
            })
    };
    let total = if progress.is_some() {
        entries().count()
    } else {
        0
    };
    let report = |verified| {
        if let Some((component, emit)) = progress {
            // Bound UI traffic even when there are thousands of small files.
            if total > 0
                && (verified <= 1 || verified == total || verified % total.div_ceil(50) == 0)
            {
                startup(
                    emit,
                    StartupProgress::Copy {
                        component,
                        verified,
                        total,
                    },
                );
            }
        }
    };
    report(0);
    let unavailable = || error.to_owned();
    remove_directory_if_present(root)?;
    create_root(root).map_err(|_| unavailable())?;
    let mut source_dirs = BTreeSet::new();
    let mut target_dirs = BTreeSet::new();
    let mut buffer = vec![0; 64 * 1024];
    for (index, (name, relative, checksum)) in entries().enumerate() {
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
        report(index + 1);
    }
    Ok(())
}
