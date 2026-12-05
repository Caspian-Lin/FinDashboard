use std::{
    env,
    ffi::{OsStr, OsString},
    fs::{self, File, OpenOptions},
    io,
    os::windows::{
        ffi::OsStringExt,
        fs::OpenOptionsExt,
        io::{AsRawHandle, FromRawHandle, OwnedHandle},
        process::CommandExt,
    },
    path::{Path, PathBuf},
    process::{Command, Stdio},
    ptr::null_mut,
    thread,
    time::{Duration, Instant},
};

use windows::Management::Deployment::RemovalOptions;
use windows_sys::core::GUID;
use windows_sys::Win32::{
    Foundation::{ERROR_INVALID_PARAMETER, WAIT_OBJECT_0, WAIT_TIMEOUT},
    Storage::FileSystem::FILE_FLAG_DELETE_ON_CLOSE,
    System::{
        Com::CoTaskMemFree,
        Threading::{OpenProcess, WaitForSingleObject, CREATE_NO_WINDOW, PROCESS_SYNCHRONIZE},
    },
    UI::Shell::{FOLDERID_LocalAppData, SHGetKnownFolderPath},
};

use super::{check_directory, load_saved_state, msix, regular_file, Channel, Phase};

const PURGE_ACTION: &str = "--finboard-complete-native-purge";
const PRESERVE_ACTION: &str = "--finboard-remove-preserved-msix";
const MARKER: &str = "profile-cleanup.pending";

pub(super) fn schedule(root: &Path, channel: Channel) -> io::Result<()> {
    check_directory(root)?;
    File::create_new(root.join(MARKER))
        .or_else(|error| {
            if error.kind() != io::ErrorKind::AlreadyExists {
                return Err(error);
            }
            regular_file(&root.join(MARKER))?;
            OpenOptions::new().write(true).open(root.join(MARKER))
        })?
        .sync_all()?;
    launch_helper(PURGE_ACTION, channel.directory())
}

pub(crate) fn schedule_preserved_package_removal(root: Option<&Path>) -> io::Result<bool> {
    let Some(package) = msix::package_full_name() else {
        return Ok(false);
    };
    let package = package.to_string_lossy();
    let instance = root.and_then(Path::file_name);
    if !msix::package_channel(&package)
        .is_some_and(|channel| instance == Some(OsStr::new(channel.directory())))
    {
        return Err(io::Error::other(
            "Research package and instance channels differ",
        ));
    }
    // The helper waits for the manager to release its package before requesting unregistration.
    launch_helper(PRESERVE_ACTION, &package)?;
    Ok(true)
}

fn launch_helper(action: &str, target: &str) -> io::Result<()> {
    Command::new(env::current_exe()?)
        .args([action, target, &std::process::id().to_string()])
        .creation_flags(CREATE_NO_WINDOW)
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn()?;
    Ok(())
}

pub(crate) fn run_if_requested() -> Option<i32> {
    let mut args = env::args_os().skip(1);
    let action = args.next()?;
    let purge = match action.to_str()? {
        PURGE_ACTION => true,
        PRESERVE_ACTION => false,
        _ => return None,
    };
    let mut complete = || -> io::Result<()> {
        let target = args
            .next()
            .and_then(|value| value.into_string().ok())
            .ok_or_else(|| io::Error::new(io::ErrorKind::InvalidInput, "Missing cleanup target"))?;
        let channel = if purge {
            match target.as_str() {
                "ResearchDesktop" => Some(Channel::Release),
                "ResearchDesktopPreview" => Some(Channel::Preview),
                _ => None,
            }
        } else {
            msix::package_full_name()
                .filter(|package| package.to_string_lossy() == target)
                .and_then(|_| msix::package_channel(&target))
        }
        .ok_or_else(|| io::Error::new(io::ErrorKind::InvalidInput, "Invalid cleanup target"))?;
        let parent = args
            .next()
            .and_then(|value| value.into_string().ok())
            .and_then(|value| value.parse::<u32>().ok())
            .filter(|pid| *pid != 0 && *pid != std::process::id())
            .ok_or_else(|| io::Error::new(io::ErrorKind::InvalidInput, "Invalid supervisor PID"))?;
        if args.next().is_some() {
            return Err(io::Error::new(
                io::ErrorKind::InvalidInput,
                "Invalid cleanup arguments",
            ));
        }
        let instance_parent = known_folder(&FOLDERID_LocalAppData)?.join("FinDashboard");
        let root = instance_parent.join(channel.directory());
        if purge {
            if !marker_present(&root)? {
                return Ok(());
            }
        } else {
            check_directory(&instance_parent)?;
            check_directory(&root)?;
        }
        let _guard = cleanup_lock(&root)?;
        wait_for_manager(parent)?;
        let options = if purge {
            finish(&root)?;
            RemovalOptions::DeferRemovalWhenPackagesAreInUse
        } else {
            check_directory(&root)?;
            let state = load_saved_state(&root.join("state")).map_err(io::Error::other)?;
            if state.is_some_and(|state| state.phase != Phase::Retained) {
                return Err(io::Error::other("Research instance is no longer retained"));
            }
            // A deferred request can remain blocked by the helper's own package identity.
            RemovalOptions::None
        };
        msix::remove_current(options)?;
        Ok(())
    };
    Some(if complete().is_ok() { 0 } else { 1 })
}

fn wait_for_manager(parent: u32) -> io::Result<()> {
    let handle = unsafe { OpenProcess(PROCESS_SYNCHRONIZE, 0, parent) };
    if handle.is_null() {
        let error = io::Error::last_os_error();
        return if error.raw_os_error() == Some(ERROR_INVALID_PARAMETER as i32) {
            Ok(())
        } else {
            Err(error)
        };
    }
    let handle = unsafe { OwnedHandle::from_raw_handle(handle) };
    match unsafe { WaitForSingleObject(handle.as_raw_handle(), 30_000) } {
        WAIT_OBJECT_0 => Ok(()),
        WAIT_TIMEOUT => Err(io::Error::new(
            io::ErrorKind::TimedOut,
            "Desktop manager did not exit",
        )),
        _ => Err(io::Error::last_os_error()),
    }
}

pub(super) fn recover_pending(root: &Path) -> io::Result<()> {
    if !marker_present(root)? {
        return Ok(());
    }
    let _guard = cleanup_lock(root)?;
    finish(root)
}

fn marker_present(root: &Path) -> io::Result<bool> {
    let root_parent = root
        .parent()
        .ok_or_else(|| io::Error::new(io::ErrorKind::InvalidInput, "Invalid instance root"))?;
    match check_directory(root_parent)
        .and_then(|_| check_directory(root))
        .and_then(|_| regular_file(&root.join(MARKER)))
    {
        Ok(()) => Ok(true),
        Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(false),
        Err(error) => Err(error),
    }
}

pub(super) fn cleanup_lock(root: &Path) -> io::Result<File> {
    let lock = root.with_extension("cleanup.lock");
    let deadline = Instant::now() + Duration::from_secs(30);
    loop {
        let result = OpenOptions::new()
            .create_new(true)
            .write(true)
            .share_mode(0)
            .custom_flags(FILE_FLAG_DELETE_ON_CLOSE)
            .open(&lock);
        match result {
            Ok(lock) => return Ok(lock),
            Err(error)
                if matches!(error.raw_os_error(), Some(5 | 32 | 80 | 183))
                    && Instant::now() < deadline =>
            {
                thread::sleep(Duration::from_millis(100));
            }
            Err(error) => return Err(error),
        }
    }
}

fn finish(root: &Path) -> io::Result<()> {
    if !marker_present(root)? {
        return Ok(());
    }
    if root.join("state").exists() {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "Research data remains in the instance",
        ));
    }
    let deadline = Instant::now() + Duration::from_secs(15);
    loop {
        let purge = || -> io::Result<()> {
            let profile = root.join("WebView2");
            match check_directory(&profile) {
                Ok(()) => fs::remove_dir_all(&profile)?,
                Err(error) if error.kind() == io::ErrorKind::NotFound => {}
                Err(error) => return Err(error),
            }
            let pref = root.join("close-behavior");
            match regular_file(&pref) {
                Ok(()) => fs::remove_file(pref)?,
                Err(error) if error.kind() == io::ErrorKind::NotFound => {}
                Err(error) => return Err(error),
            }
            let marker = root.join(MARKER);
            if fs::read_dir(root)?.any(|item| item.map_or(true, |item| item.path() != marker)) {
                return Err(io::Error::new(
                    io::ErrorKind::DirectoryNotEmpty,
                    "Unrecognized instance files remain",
                ));
            }
            fs::remove_file(marker)?;
            if let Err(error) = fs::remove_dir(root) {
                File::create_new(root.join(MARKER))?;
                return Err(error);
            }
            Ok(())
        };
        match purge() {
            Ok(()) => return Ok(()),
            Err(error)
                if matches!(error.raw_os_error(), Some(5 | 32 | 145))
                    && Instant::now() < deadline =>
            {
                thread::sleep(Duration::from_millis(150));
            }
            Err(error) => return Err(error),
        }
    }
}

pub(super) fn known_folder(folder: &GUID) -> io::Result<PathBuf> {
    let mut value = null_mut();
    let result = unsafe { SHGetKnownFolderPath(folder, 0, null_mut(), &mut value) };
    if result < 0 || value.is_null() {
        return Err(io::Error::other(
            "Cannot locate the Windows known directory",
        ));
    }
    let mut len = 0;
    while unsafe { *value.add(len) } != 0 {
        len += 1;
    }
    let path = OsString::from_wide(unsafe { std::slice::from_raw_parts(value, len) });
    unsafe { CoTaskMemFree(value.cast()) };
    Ok(PathBuf::from(path))
}
