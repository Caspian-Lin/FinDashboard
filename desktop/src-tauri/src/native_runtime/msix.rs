use std::{env, io, ptr::null_mut};
use windows::Management::Deployment::{PackageManager, RemovalOptions};
use windows::Win32::System::WinRT::{RoInitialize, RoUninitialize, RO_INIT_MULTITHREADED};
use windows_core::HSTRING;
use windows_sys::Win32::{
    Foundation::{ERROR_INSUFFICIENT_BUFFER, ERROR_SUCCESS},
    Storage::Packaging::Appx::{GetCurrentPackageFullName, GetStagedPackagePathByFullName},
};

use super::Channel;

pub(super) fn package_channel(name: &str) -> Option<Channel> {
    match name.split_once('_')?.0 {
        "FinDashboard.Research" => Some(Channel::Release),
        "FinDashboard.Research.Preview" => Some(Channel::Preview),
        _ => None,
    }
}

pub(crate) fn package_full_name() -> Option<HSTRING> {
    let mut length = 0;
    if unsafe { GetCurrentPackageFullName(&mut length, null_mut()) } == ERROR_INSUFFICIENT_BUFFER {
        let mut name = vec![0; length as usize];
        if unsafe { GetCurrentPackageFullName(&mut length, name.as_mut_ptr()) } == ERROR_SUCCESS {
            let name = HSTRING::from_wide(&name[..length as usize - 1]);
            if package_channel(&name.to_string_lossy()).is_some() {
                return Some(name);
            }
        }
    }

    // A file-path launch can lack an activation identity. Match the directory
    // against the actual deployment path before accepting it as a package.
    let exe = env::current_exe().ok()?;
    let directory = dunce::simplified(exe.parent()?);
    let name = directory.file_name()?.to_str()?;
    package_channel(name)?;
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

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn package_identity_selects_its_own_research_channel() {
        assert_eq!(
            package_channel("FinDashboard.Research_1.0.0.0_x64__publisher")
                .map(Channel::directory),
            Some("ResearchDesktop")
        );
        assert_eq!(
            package_channel("FinDashboard.Research.Preview_1.0.0.0_x64__publisher")
                .map(Channel::directory),
            Some("ResearchDesktopPreview")
        );
        assert!(package_channel("FinDashboard.Research.Other_1.0.0.0_x64__publisher").is_none());
    }
}
