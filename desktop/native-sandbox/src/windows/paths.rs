use crate::Request;
use std::fs::{self, OpenOptions};
use std::io;
use std::os::windows::fs::{MetadataExt, OpenOptionsExt};
use std::os::windows::io::AsRawHandle;
use std::path::{Component, Path, PathBuf, Prefix};
use windows_sys::Win32::Foundation::TRUE;
use windows_sys::Win32::Globalization::{CompareStringOrdinal, CSTR_EQUAL};
use windows_sys::Win32::Storage::FileSystem::{
    GetDriveTypeW, GetFileInformationByHandle, GetVolumeInformationW, BY_HANDLE_FILE_INFORMATION,
    FILE_ATTRIBUTE_REPARSE_POINT, FILE_FLAG_OPEN_REPARSE_POINT,
};
use windows_sys::Win32::System::WindowsProgramming::DRIVE_FIXED;

use super::{checked, invalid, wide};

pub(super) struct ReadOnlyMountEntry {
    pub path: PathBuf,
    pub directory: bool,
}

pub(super) fn prepare(request: &mut Request) -> io::Result<Vec<ReadOnlyMountEntry>> {
    request.runtime_root = local_path(&request.runtime_root, true)?;
    request.python = local_path(&request.python, false)?;
    request.code_dir = local_path(&request.code_dir, true)?;
    request.data_dir = local_path(&request.data_dir, true)?;
    request.out_dir = local_path(&request.out_dir, true)?;
    request.profile_ledger = ledger_candidate(&request.profile_ledger)?;

    if !contains(&request.runtime_root, &request.python)
        || !equal_name(
            request.python.file_name().unwrap_or_default(),
            "python.exe".as_ref(),
        )
    {
        return Err(invalid("invalid public Python executable"));
    }
    let directories = [
        &request.runtime_root,
        &request.code_dir,
        &request.data_dir,
        &request.out_dir,
        &request.profile_ledger,
    ];
    for (i, left) in directories.iter().enumerate() {
        for right in &directories[i + 1..] {
            if contains(left, right) || contains(right, left) {
                return Err(invalid("sandbox roots overlap"));
            }
        }
    }
    if fs::read_dir(&request.out_dir)?
        .next()
        .transpose()?
        .is_some()
    {
        return Err(invalid("sandbox output directory must start empty"));
    }

    // Verify the complete mount before touching ACLs. Hard links share the ACL of
    // their target, and reparse points can redirect the ACL update outside the mount.
    let mut readonly = Vec::new();
    let mut pending = vec![request.code_dir.clone(), request.data_dir.clone()];
    while let Some(path) = pending.pop() {
        let metadata = ordinary_metadata(&path)?;
        let directory = metadata.is_dir();
        if directory {
            for entry in fs::read_dir(&path)? {
                pending.push(entry?.path());
            }
        } else {
            check_not_hardlinked(&path)?;
        }
        readonly.push(ReadOnlyMountEntry { path, directory });
    }
    // Process every child before its parent. SetSecurityInfo can otherwise strip
    // the host's inherited permissions on unprotected children.
    readonly.reverse();
    Ok(readonly)
}

pub(super) fn ledger_candidate(path: &Path) -> io::Result<PathBuf> {
    let parent = path
        .parent()
        .ok_or_else(|| invalid("profile ledger needs a parent directory"))?;
    let name = path
        .file_name()
        .ok_or_else(|| invalid("profile ledger needs a directory name"))?;
    validate_component(name)?;
    Ok(local_path(parent, true)?.join(name))
}

pub(super) fn local_path(path: &Path, directory: bool) -> io::Result<PathBuf> {
    let mut components = path.components();
    let Some(Component::Prefix(kind)) = components.next() else {
        return Err(invalid("sandbox paths must be local absolute paths"));
    };
    if !matches!(kind.kind(), Prefix::Disk(_) | Prefix::VerbatimDisk(_))
        || components.next() != Some(Component::RootDir)
    {
        return Err(invalid("sandbox paths must use a local drive"));
    }
    let mut current = PathBuf::from(kind.as_os_str());
    current.push(r"\");
    let root = wide(current.as_os_str())?;
    if unsafe { GetDriveTypeW(root.as_ptr()) } != DRIVE_FIXED {
        return Err(invalid("sandbox mounts require a local fixed drive"));
    }
    let mut fs_name = [0u16; 16];
    checked(
        unsafe {
            GetVolumeInformationW(
                root.as_ptr(),
                std::ptr::null_mut(),
                0,
                std::ptr::null_mut(),
                std::ptr::null_mut(),
                std::ptr::null_mut(),
                fs_name.as_mut_ptr(),
                fs_name.len() as u32,
            )
        },
        "query sandbox volume",
    )?;
    let ntfs: Vec<_> = "NTFS".encode_utf16().chain([0]).collect();
    if !fs_name.starts_with(&ntfs) {
        return Err(invalid("sandbox mounts require NTFS"));
    }
    let mut final_metadata = None;
    for part in components {
        let Component::Normal(name) = part else {
            return Err(invalid("sandbox path traversal is unsupported"));
        };
        validate_component(name)?;
        current.push(name);
        final_metadata = Some(ordinary_metadata(&current)?);
    }
    let metadata = final_metadata.ok_or_else(|| invalid("sandbox roots cannot be drive roots"))?;
    if metadata.is_dir() != directory {
        return Err(invalid("sandbox path has the wrong object type"));
    }
    fs::canonicalize(current)
}

fn validate_component(name: &std::ffi::OsStr) -> io::Result<()> {
    let name_wide = wide(name)?;
    let last = name_wide.get(name_wide.len().saturating_sub(2)).copied();
    if name_wide.contains(&58) || matches!(last, Some(32 | 46)) || name_wide.len() <= 1 {
        return Err(invalid("sandbox path component is not literal"));
    }
    Ok(())
}

fn ordinary_metadata(path: &Path) -> io::Result<fs::Metadata> {
    let metadata = fs::symlink_metadata(path)
        .map_err(|error| super::operation("inspect sandbox path", error))?;
    if metadata.file_attributes() & FILE_ATTRIBUTE_REPARSE_POINT != 0
        || (!metadata.is_file() && !metadata.is_dir())
    {
        return Err(invalid("sandbox paths cannot contain reparse points"));
    }
    Ok(metadata)
}

fn check_not_hardlinked(path: &Path) -> io::Result<()> {
    let file = OpenOptions::new()
        .read(true)
        .custom_flags(FILE_FLAG_OPEN_REPARSE_POINT)
        .open(path)
        .map_err(|error| super::operation("open sandbox mount file", error))?;
    let mut info = BY_HANDLE_FILE_INFORMATION::default();
    checked(
        unsafe { GetFileInformationByHandle(file.as_raw_handle(), &mut info) },
        "inspect sandbox mount file",
    )?;
    if info.nNumberOfLinks != 1 || info.dwFileAttributes & FILE_ATTRIBUTE_REPARSE_POINT != 0 {
        return Err(invalid(
            "sandbox mount files require private regular copies",
        ));
    }
    Ok(())
}

fn contains(ancestor: &Path, descendant: &Path) -> bool {
    let mut descendant = descendant.components();
    ancestor.components().all(|part| {
        descendant
            .next()
            .is_some_and(|next| equal_name(part.as_os_str(), next.as_os_str()))
    })
}

fn equal_name(left: &std::ffi::OsStr, right: &std::ffi::OsStr) -> bool {
    match (wide(left), wide(right)) {
        (Ok(left), Ok(right)) => {
            let result =
                unsafe { CompareStringOrdinal(left.as_ptr(), -1, right.as_ptr(), -1, TRUE) };
            result == CSTR_EQUAL
        }
        _ => false,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ancestor_check_uses_windows_component_comparison() {
        assert!(contains(
            Path::new(r"C:\Public"),
            Path::new(r"c:\PUBLIC\python.exe")
        ));
        assert!(!contains(
            Path::new(r"C:\Public"),
            Path::new(r"C:\PublicPrivate\python.exe")
        ));
        assert!(local_path(Path::new(r"\\server\share\code"), true).is_err());
        assert!(local_path(Path::new(r"C:\Windows\..\foo"), true).is_err());
    }
}
