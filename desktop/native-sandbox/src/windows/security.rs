use std::ffi::OsStr;
use std::fs::OpenOptions;
use std::io;
use std::mem::{size_of, size_of_val};
use std::os::windows::fs::OpenOptionsExt;
use std::os::windows::io::{AsRawHandle, OwnedHandle};
use std::path::Path;
use std::ptr::{null, null_mut};
use windows_sys::Win32::Foundation::{LocalFree, E_ACCESSDENIED, HANDLE};
use windows_sys::Win32::NetworkManagement::WindowsFirewall::NetworkIsolationGetAppContainerConfig;
use windows_sys::Win32::Security::Authorization::{
    ConvertSidToStringSidW, ConvertStringSecurityDescriptorToSecurityDescriptorW,
    GetNamedSecurityInfoW, SetSecurityInfo, SDDL_REVISION_1, SE_FILE_OBJECT,
};
use windows_sys::Win32::Security::Cryptography::{
    BCryptGenRandom, BCRYPT_USE_SYSTEM_PREFERRED_RNG,
};
use windows_sys::Win32::Security::Isolation::{
    CreateAppContainerProfile, DeleteAppContainerProfile,
};
use windows_sys::Win32::Security::{
    AccessCheck, DuplicateToken, EqualSid, FreeSid, GetSecurityDescriptorDacl,
    GetSecurityDescriptorSacl, GetTokenInformation, SecurityImpersonation, TokenAppContainerSid,
    TokenCapabilities, TokenIsAppContainer, TokenUser, DACL_SECURITY_INFORMATION, GENERIC_MAPPING,
    GROUP_SECURITY_INFORMATION, LABEL_SECURITY_INFORMATION, OWNER_SECURITY_INFORMATION,
    PRIVILEGE_SET, PROTECTED_DACL_SECURITY_INFORMATION, PSID, SID_AND_ATTRIBUTES,
    TOKEN_APPCONTAINER_INFORMATION, TOKEN_DUPLICATE, TOKEN_INFORMATION_CLASS, TOKEN_QUERY,
    TOKEN_USER,
};
use windows_sys::Win32::Storage::FileSystem::{
    GetFileInformationByHandle, BY_HANDLE_FILE_INFORMATION, DELETE, FILE_APPEND_DATA,
    FILE_ATTRIBUTE_REPARSE_POINT, FILE_EXECUTE, FILE_FLAG_BACKUP_SEMANTICS,
    FILE_FLAG_OPEN_REPARSE_POINT, FILE_GENERIC_EXECUTE, FILE_GENERIC_READ, FILE_GENERIC_WRITE,
    FILE_READ_DATA, FILE_WRITE_DATA, WRITE_DAC, WRITE_OWNER,
};
use windows_sys::Win32::System::Memory::{GetProcessHeap, HeapFree};
use windows_sys::Win32::System::Threading::{GetCurrentProcess, OpenProcessToken};

use super::{checked, error_code, invalid, new_handle, operation, wide};

pub(super) struct Profile {
    pub sid: PSID,
    name: Vec<u16>,
    pub stem: String,
}

impl Profile {
    pub(super) fn create() -> io::Result<Self> {
        let mut nonce = [0u8; 16];
        let status = unsafe {
            BCryptGenRandom(
                null_mut(),
                nonce.as_mut_ptr(),
                nonce.len() as u32,
                BCRYPT_USE_SYSTEM_PREFERRED_RNG,
            )
        };
        if status < 0 {
            return Err(invalid("generate sandbox profile identity"));
        }
        let suffix: String = nonce.iter().map(|byte| format!("{byte:02x}")).collect();
        let stem = format!("finboard-sandbox-{suffix}");
        let name = wide(OsStr::new(&stem))?;
        let mut sid = null_mut();
        let hr = unsafe {
            CreateAppContainerProfile(
                name.as_ptr(),
                name.as_ptr(),
                name.as_ptr(),
                null(),
                0,
                &mut sid,
            )
        };
        if hr != 0 {
            let kind = if hr == E_ACCESSDENIED {
                io::ErrorKind::PermissionDenied
            } else {
                io::ErrorKind::Other
            };
            return Err(io::Error::new(
                kind,
                format!(
                    "create Windows AppContainer profile (HRESULT 0x{:08X})",
                    hr as u32
                ),
            ));
        }
        if sid.is_null() {
            unsafe { DeleteAppContainerProfile(name.as_ptr()) };
            return Err(invalid("Windows did not return a sandbox identity"));
        }
        Ok(Self { name, sid, stem })
    }

    pub(super) fn verify_no_loopback(&self) -> io::Result<()> {
        let mut count = 0;
        let mut list: *mut SID_AND_ATTRIBUTES = null_mut();
        let code = unsafe { NetworkIsolationGetAppContainerConfig(&mut count, &mut list) };
        if code != 0 {
            return Err(error_code(
                "inspect Windows sandbox loopback exemptions",
                code,
            ));
        }
        if list.is_null() {
            return if count == 0 {
                Ok(())
            } else {
                Err(invalid("incomplete Windows loopback exemption information"))
            };
        }
        let exemptions = unsafe { std::slice::from_raw_parts(list, count as usize) };
        let mut excluded = true;
        let heap = unsafe { GetProcessHeap() };
        for item in exemptions {
            if item.Sid.is_null() || unsafe { EqualSid(item.Sid, self.sid) } != 0 {
                excluded = false;
            }
            if !item.Sid.is_null() {
                unsafe { HeapFree(heap, 0, item.Sid) };
            }
        }
        unsafe { HeapFree(heap, 0, list.cast()) };
        if excluded {
            Ok(())
        } else {
            Err(invalid("sandbox identity has a Windows loopback exemption"))
        }
    }

    pub(super) fn grant_mounts(
        &self,
        readonly: &[std::path::PathBuf],
        out: &Path,
    ) -> io::Result<()> {
        let caller = token(unsafe { GetCurrentProcess() }, TOKEN_QUERY)?;
        let caller_sid = token_user_sid(&caller)?;
        let sandbox_sid = sid_string(self.sid)?;
        let existing_access = format!("(A;;FA;;;SY)(A;;FA;;;BA)(A;;FA;;;{caller_sid})(A;;RC;;;OW)");
        let input = Descriptor::new(&format!("D:P{existing_access}(A;;FRFX;;;{sandbox_sid})"))?;
        for path in readonly {
            apply_acl(path, &input, false)?;
        }
        let output = Descriptor::new(&format!(
            "D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;FA;;;{caller_sid})\
             (A;CI;0x001301ff;;;{sandbox_sid})(A;OIIO;0x0013019f;;;{sandbox_sid})\
             S:(ML;OICI;NW;;;LW)"
        ))?;
        apply_acl(out, &output, true)
    }

    pub(super) fn verify_token(
        &self,
        process: HANDLE,
        runtime_root: &Path,
        python: &Path,
    ) -> io::Result<()> {
        let token = token(process, TOKEN_QUERY | TOKEN_DUPLICATE)?;
        let mut is_app_container = 0u32;
        read_token(&token, TokenIsAppContainer, &mut is_app_container)?;
        let mut identity = TOKEN_APPCONTAINER_INFORMATION::default();
        read_token(&token, TokenAppContainerSid, &mut identity)?;
        if is_app_container != 1
            || identity.TokenAppContainer.is_null()
            || unsafe { EqualSid(self.sid, identity.TokenAppContainer) } == 0
        {
            return Err(invalid("unexpected child AppContainer identity"));
        }
        // A zero-capability token needs only the group count (plus alignment);
        // any larger result or a nonzero count is rejected.
        let mut capabilities = windows_sys::Win32::Security::TOKEN_GROUPS::default();
        read_token(&token, TokenCapabilities, &mut capabilities)?;
        if capabilities.GroupCount != 0 {
            return Err(invalid("unexpected child AppContainer capabilities"));
        }

        // Confirm the LPAC boundary by testing the effective permissions. Windows
        // documents LPAC as excluding ALL APPLICATION PACKAGES grants. The
        // positive control ensures broken access checks cannot bypass this gate.
        let user = token_user_sid(&token)?;
        let sid = sid_string(self.sid)?;
        let mut clone = null_mut();
        checked(
            unsafe { DuplicateToken(token.as_raw_handle(), SecurityImpersonation, &mut clone) },
            "duplicate sandbox token for ACL verification",
        )?;
        let clone = new_handle(clone, "duplicate sandbox token for ACL verification")?;
        let policy = |group: &str| {
            Descriptor::new(&format!("O:{user}G:SYD:P(A;;FR;;;{user})(A;;FR;;;{group})"))
        };
        if !can_access(&clone, &policy(&sid)?, FILE_READ_DATA)?
            || can_access(&clone, &policy("AC")?, FILE_READ_DATA)?
        {
            return Err(invalid(
                "Windows did not enforce the LPAC authorization boundary",
            ));
        }
        for public in [runtime_root, python] {
            let descriptor = Descriptor::for_path(public)?;
            if !can_access(&clone, &descriptor, FILE_READ_DATA | FILE_EXECUTE)? {
                return Err(invalid(
                    "sandbox cannot read and execute the public runtime",
                ));
            }
            for right in [
                FILE_WRITE_DATA,
                FILE_APPEND_DATA,
                WRITE_DAC,
                WRITE_OWNER,
                DELETE,
            ] {
                if can_access(&clone, &descriptor, right)? {
                    return Err(invalid("sandbox public runtime ACL is not read-only"));
                }
            }
        }
        Ok(())
    }
}

impl Drop for Profile {
    fn drop(&mut self) {
        unsafe {
            DeleteAppContainerProfile(self.name.as_ptr());
            FreeSid(self.sid);
        }
    }
}

fn token(process: HANDLE, access: u32) -> io::Result<OwnedHandle> {
    let mut raw = null_mut();
    checked(
        unsafe { OpenProcessToken(process, access, &mut raw) },
        "open sandbox token",
    )?;
    new_handle(raw, "open sandbox token")
}

fn read_token<T>(
    token: &OwnedHandle,
    class: TOKEN_INFORMATION_CLASS,
    output: &mut T,
) -> io::Result<()> {
    let mut returned = 0;
    checked(
        unsafe {
            GetTokenInformation(
                token.as_raw_handle(),
                class,
                (output as *mut T).cast(),
                size_of::<T>() as u32,
                &mut returned,
            )
        },
        "read sandbox token",
    )
}

fn token_user_sid(token: &OwnedHandle) -> io::Result<String> {
    // TOKEN_USER includes a pointer to the SID held in the same aligned buffer.
    let mut buffer = [0usize; 24];
    read_token(token, TokenUser, &mut buffer)?;
    let user = unsafe { &*buffer.as_ptr().cast::<TOKEN_USER>() };
    sid_string(user.User.Sid)
}

fn sid_string(sid: PSID) -> io::Result<String> {
    let mut text = null_mut();
    checked(
        unsafe { ConvertSidToStringSidW(sid, &mut text) },
        "format sandbox security identity",
    )?;
    let guard = LocalAlloc(text.cast());
    let count = (0..200)
        .find(|&offset| unsafe { *text.add(offset) } == 0)
        .ok_or_else(|| invalid("invalid sandbox security identity"))?;
    let value = String::from_utf16(unsafe { std::slice::from_raw_parts(text, count) })
        .map_err(|_| invalid("invalid sandbox security identity"))?;
    drop(guard);
    Ok(value)
}

struct LocalAlloc(*mut std::ffi::c_void);

impl Drop for LocalAlloc {
    fn drop(&mut self) {
        unsafe { LocalFree(self.0) };
    }
}

struct Descriptor(LocalAlloc);

impl Descriptor {
    fn new(sddl: &str) -> io::Result<Self> {
        let text = wide(OsStr::new(sddl))?;
        let mut raw = null_mut();
        checked(
            unsafe {
                ConvertStringSecurityDescriptorToSecurityDescriptorW(
                    text.as_ptr(),
                    SDDL_REVISION_1,
                    &mut raw,
                    null_mut(),
                )
            },
            "construct sandbox security descriptor",
        )?;
        Ok(Self(LocalAlloc(raw)))
    }

    fn for_path(path: &Path) -> io::Result<Self> {
        let name = wide(path.as_os_str())?;
        let mut raw = null_mut();
        let code = unsafe {
            GetNamedSecurityInfoW(
                name.as_ptr(),
                SE_FILE_OBJECT,
                OWNER_SECURITY_INFORMATION | GROUP_SECURITY_INFORMATION | DACL_SECURITY_INFORMATION,
                null_mut(),
                null_mut(),
                null_mut(),
                null_mut(),
                &mut raw,
            )
        };
        if code != 0 {
            return Err(error_code("read public runtime ACL", code));
        }
        Ok(Self(LocalAlloc(raw)))
    }

    fn raw(&self) -> *mut std::ffi::c_void {
        self.0 .0
    }
}

fn apply_acl(path: &Path, descriptor: &Descriptor, output: bool) -> io::Result<()> {
    let handle = OpenOptions::new()
        .access_mode(WRITE_DAC | if output { WRITE_OWNER } else { 0 })
        .custom_flags(FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT)
        .open(path)
        .map_err(|error| operation("open sandbox ACL target", error))?;
    let mut info = BY_HANDLE_FILE_INFORMATION::default();
    checked(
        unsafe { GetFileInformationByHandle(handle.as_raw_handle(), &mut info) },
        "inspect sandbox ACL target",
    )?;
    if info.dwFileAttributes & FILE_ATTRIBUTE_REPARSE_POINT != 0
        || (info.nNumberOfLinks != 1
            && info.dwFileAttributes
                & windows_sys::Win32::Storage::FileSystem::FILE_ATTRIBUTE_DIRECTORY
                == 0)
    {
        return Err(invalid("unsafe sandbox ACL target"));
    }
    let mut present = 0;
    let mut defaulted = 0;
    let mut dacl = null_mut();
    let mut label = null_mut();
    checked(
        unsafe {
            GetSecurityDescriptorDacl(descriptor.raw(), &mut present, &mut dacl, &mut defaulted)
        },
        "read sandbox ACL",
    )?;
    if present == 0 || dacl.is_null() {
        return Err(invalid("sandbox ACL is missing"));
    }
    if output {
        checked(
            unsafe {
                GetSecurityDescriptorSacl(
                    descriptor.raw(),
                    &mut present,
                    &mut label,
                    &mut defaulted,
                )
            },
            "read sandbox integrity label",
        )?;
        if present == 0 || label.is_null() {
            return Err(invalid("sandbox output integrity label is missing"));
        }
    }
    let status = unsafe {
        SetSecurityInfo(
            handle.as_raw_handle(),
            SE_FILE_OBJECT,
            DACL_SECURITY_INFORMATION
                | PROTECTED_DACL_SECURITY_INFORMATION
                | if output {
                    LABEL_SECURITY_INFORMATION
                } else {
                    0
                },
            null_mut(),
            null_mut(),
            dacl,
            label,
        )
    };
    if status == 0 {
        Ok(())
    } else {
        Err(error_code("apply sandbox ACL", status))
    }
}

fn can_access(token: &OwnedHandle, descriptor: &Descriptor, right: u32) -> io::Result<bool> {
    let mapping = GENERIC_MAPPING {
        GenericRead: FILE_GENERIC_READ,
        GenericWrite: FILE_GENERIC_WRITE,
        GenericExecute: FILE_GENERIC_EXECUTE,
        GenericAll: 0x001f_01ff,
    };
    let mut privileges = [0usize; 16];
    let mut size = size_of_val(&privileges) as u32;
    let mut granted = 0;
    let mut access = 0;
    checked(
        unsafe {
            AccessCheck(
                descriptor.raw(),
                token.as_raw_handle(),
                right,
                &mapping,
                privileges.as_mut_ptr().cast::<PRIVILEGE_SET>(),
                &mut size,
                &mut granted,
                &mut access,
            )
        },
        "verify sandbox ACL semantics",
    )?;
    Ok(access != 0 && granted & right == right)
}
