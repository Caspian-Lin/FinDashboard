use std::{
    collections::BTreeSet,
    ffi::OsStr,
    io,
    mem::size_of,
    os::windows::io::{AsRawHandle, FromRawHandle, OwnedHandle},
    path::Path,
    ptr::null_mut,
};

use windows_sys::Win32::{
    Foundation::LocalFree,
    Security::{
        Authorization::{
            ConvertSidToStringSidW, ConvertStringSecurityDescriptorToSecurityDescriptorW,
            GetNamedSecurityInfoW, SDDL_REVISION_1, SE_FILE_OBJECT,
        },
        GetAce, GetSecurityDescriptorControl, GetSecurityDescriptorDacl, GetTokenInformation,
        TokenUser, ACE_HEADER, DACL_SECURITY_INFORMATION, PSECURITY_DESCRIPTOR,
        SECURITY_ATTRIBUTES, SE_DACL_PROTECTED, TOKEN_QUERY, TOKEN_USER,
    },
    Storage::FileSystem::CreateDirectoryW,
    System::Threading::{GetCurrentProcess, OpenProcessToken},
};

use super::{check_directory, process::wide};

struct LocalAllocation(*mut std::ffi::c_void);

impl Drop for LocalAllocation {
    fn drop(&mut self) {
        unsafe { LocalFree(self.0) };
    }
}

fn string_length(pointer: *const u16) -> usize {
    let mut length = 0;
    while unsafe { *pointer.add(length) } != 0 {
        length += 1;
    }
    length
}

fn current_sid() -> io::Result<String> {
    let mut token = null_mut();
    if unsafe { OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &mut token) } == 0 {
        return Err(io::Error::last_os_error());
    }
    let token = unsafe { OwnedHandle::from_raw_handle(token) };
    let mut bytes = 0;
    unsafe { GetTokenInformation(token.as_raw_handle(), TokenUser, null_mut(), 0, &mut bytes) };
    if bytes < size_of::<TOKEN_USER>() as u32 {
        return Err(io::Error::last_os_error());
    }
    let mut storage = vec![0usize; (bytes as usize).div_ceil(size_of::<usize>())];
    if unsafe {
        GetTokenInformation(
            token.as_raw_handle(),
            TokenUser,
            storage.as_mut_ptr().cast(),
            bytes,
            &mut bytes,
        )
    } == 0
    {
        return Err(io::Error::last_os_error());
    }
    let user = unsafe { &*storage.as_ptr().cast::<TOKEN_USER>() };
    let mut text = null_mut();
    if unsafe { ConvertSidToStringSidW(user.User.Sid, &mut text) } == 0 {
        return Err(io::Error::last_os_error());
    }
    let _owned = LocalAllocation(text.cast());
    String::from_utf16(unsafe { std::slice::from_raw_parts(text, string_length(text)) })
        .map_err(io::Error::other)
}

pub(super) fn create(path: &Path) -> io::Result<()> {
    create_with_access(path, "")
}

pub(super) fn create_public_runtime(path: &Path) -> io::Result<()> {
    create_with_access(path, "(A;OICI;RC;;;OW)(A;OICI;FRFX;;;S-1-15-2-2)")
}

fn create_with_access(path: &Path, additional_access: &str) -> io::Result<()> {
    let sid = current_sid()?;
    let access =
        format!("D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;FA;;;{sid}){additional_access}");
    let sddl = wide(OsStr::new(&access))?;
    let mut descriptor = null_mut();
    if unsafe {
        ConvertStringSecurityDescriptorToSecurityDescriptorW(
            sddl.as_ptr(),
            SDDL_REVISION_1,
            &mut descriptor,
            null_mut(),
        )
    } == 0
    {
        return Err(io::Error::last_os_error());
    }
    let _owned = LocalAllocation(descriptor);
    let path_wide = wide(path.as_os_str())?;
    let mut attributes = SECURITY_ATTRIBUTES::default();
    attributes.nLength = size_of::<SECURITY_ATTRIBUTES>() as u32;
    attributes.lpSecurityDescriptor = descriptor;
    if unsafe { CreateDirectoryW(path_wide.as_ptr(), &attributes) } != 0 {
        return Ok(());
    }
    let error = io::Error::last_os_error();
    if error.kind() != io::ErrorKind::AlreadyExists {
        return Err(error);
    }
    check_directory(path)?;
    let mut actual = null_mut();
    let result = unsafe {
        GetNamedSecurityInfoW(
            path_wide.as_ptr(),
            SE_FILE_OBJECT,
            DACL_SECURITY_INFORMATION,
            null_mut(),
            null_mut(),
            null_mut(),
            null_mut(),
            &mut actual,
        )
    };
    if result != 0 {
        return Err(io::Error::from_raw_os_error(result as i32));
    }
    let _descriptor = LocalAllocation(actual);
    if protected_entries(actual)? != protected_entries(descriptor)? {
        return Err(io::Error::new(
            io::ErrorKind::PermissionDenied,
            "Unexpected native state DACL",
        ));
    }
    Ok(())
}

fn protected_entries(descriptor: PSECURITY_DESCRIPTOR) -> io::Result<BTreeSet<Vec<u8>>> {
    let mut control = 0;
    let mut revision = 0;
    if unsafe { GetSecurityDescriptorControl(descriptor, &mut control, &mut revision) } == 0 {
        return Err(io::Error::last_os_error());
    }
    let mut present = 0;
    let mut acl = null_mut();
    let mut defaulted = 0;
    if unsafe { GetSecurityDescriptorDacl(descriptor, &mut present, &mut acl, &mut defaulted) } == 0
    {
        return Err(io::Error::last_os_error());
    }
    if control & SE_DACL_PROTECTED == 0 || present == 0 || acl.is_null() {
        return Err(io::Error::new(
            io::ErrorKind::PermissionDenied,
            "Native state DACL is not protected",
        ));
    }
    // Windows canonicalizes ACL order, control flags and built-in account spellings.
    // Compare grants as immutable binary ACEs so aliases and order do not affect the result.
    let mut entries = BTreeSet::new();
    for index in 0..u32::from(unsafe { (*acl).AceCount }) {
        let mut ace = null_mut();
        if unsafe { GetAce(acl, index, &mut ace) } == 0 || ace.is_null() {
            return Err(io::Error::last_os_error());
        }
        let size = usize::from(unsafe { (*ace.cast::<ACE_HEADER>()).AceSize });
        let bytes = unsafe { std::slice::from_raw_parts(ace.cast::<u8>(), size) };
        entries.insert(bytes.to_vec());
    }
    Ok(entries)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn decode(text: &str) -> LocalAllocation {
        let wide_text = wide(OsStr::new(text)).unwrap();
        let mut decoded = null_mut();
        assert_ne!(
            unsafe {
                ConvertStringSecurityDescriptorToSecurityDescriptorW(
                    wide_text.as_ptr(),
                    SDDL_REVISION_1,
                    &mut decoded,
                    null_mut(),
                )
            },
            0
        );
        LocalAllocation(decoded)
    }

    #[test]
    fn accepts_canonical_dacl_flags_and_sid_aliases_but_rejects_broader_access() {
        let expected = decode("D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)");
        let canonical = decode("D:PAI(A;OICI;FA;;;S-1-5-32-544)(A;OICI;FA;;;S-1-5-18)");
        let broader = decode("D:PAI(A;OICI;FA;;;BA)(A;OICI;FA;;;SY)(A;OICI;FR;;;WD)");
        let inherited = decode("D:AI(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)");
        assert_eq!(
            protected_entries(expected.0).unwrap(),
            protected_entries(canonical.0).unwrap()
        );
        assert_ne!(
            protected_entries(expected.0).unwrap(),
            protected_entries(broader.0).unwrap()
        );
        assert!(protected_entries(inherited.0).is_err());
    }
}
