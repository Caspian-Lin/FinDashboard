use std::{env, io, ptr::null_mut};
use windows::Management::Deployment::{PackageManager, RemovalOptions};
use windows::Win32::System::WinRT::{RoInitialize, RoUninitialize, RO_INIT_MULTITHREADED};
use windows_core::HSTRING;
use windows_sys::Win32::{
    Foundation::{ERROR_INSUFFICIENT_BUFFER, ERROR_SUCCESS},
    Storage::Packaging::Appx::{GetCurrentPackageFullName, GetStagedPackagePathByFullName},
};

pub(crate) fn package_full_name() -> Option<HSTRING> {
    let is_research = |name: &str| {
        name.split_once('_').is_some_and(|(identity, _)| {
            matches!(
                identity,
                "FinDashboard.Research" | "FinDashboard.Research.Preview"
            )
        })
    };
    let mut length = 0;
    if unsafe { GetCurrentPackageFullName(&mut length, null_mut()) } == ERROR_INSUFFICIENT_BUFFER {
        let mut name = vec![0; length as usize];
        if unsafe { GetCurrentPackageFullName(&mut length, name.as_mut_ptr()) } == ERROR_SUCCESS {
            let name = HSTRING::from_wide(&name[..length as usize - 1]);
            if is_research(&name.to_string_lossy()) {
                return Some(name);
            }
        }
    }

    // A file-path launch can lack an activation identity. Match the directory
    // against the actual deployment path before accepting it as a package.
    let exe = env::current_exe().ok()?;
    let directory = dunce::simplified(exe.parent()?);
    let name = directory.file_name()?.to_str()?;
    if !is_research(name) {
        return None;
    }
    let full_name = HSTRING::from(name);
    let mut length = 0;
    if unsafe { GetStagedPackagePathByFullName(full_name.as_ptr(), &mut length, null_mut()) }
        != ERROR_INSUFFICIENT_BUFFER
    {
        return None;
    }
    let mut path = vec![0; length as usize];
    let status = unsafe {
        GetStagedPackagePathByFullName(full_name.as_ptr(), &mut length, path.as_mut_ptr())
    };
    (status == ERROR_SUCCESS
        && String::from_utf16_lossy(&path[..length as usize - 1])
            .eq_ignore_ascii_case(directory.to_str()?))
    .then_some(full_name)
}

pub(crate) fn remove_current() -> io::Result<bool> {
    let Some(name) = package_full_name() else {
        return Ok(false);
    };
    unsafe { RoInitialize(RO_INIT_MULTITHREADED) }.map_err(io::Error::other)?;
    let result = (|| {
        let deployment = PackageManager::new()?
            .RemovePackageWithOptionsAsync(&name, RemovalOptions::DeferRemovalWhenPackagesAreInUse)?
            .join()?;
        deployment.ExtendedErrorCode()?.ok()
    })();
    unsafe { RoUninitialize() };
    result.map(|()| true).map_err(io::Error::other)
}
