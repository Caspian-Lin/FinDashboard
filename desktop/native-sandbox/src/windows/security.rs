use std::ffi::OsStr;
use std::fs::OpenOptions;
use std::io;
use std::mem::{size_of, size_of_val};
use std::os::windows::fs::OpenOptionsExt;
use std::os::windows::io::{AsRawHandle, OwnedHandle};
use std::path::Path;
use std::ptr::{null, null_mut};
use windows_sys::Win32::Foundation::{
    LocalFree, ERROR_ALREADY_EXISTS, ERROR_INSUFFICIENT_BUFFER, E_ACCESSDENIED, HANDLE,
};
use windows_sys::Win32::NetworkManagement::WindowsFirewall::NetworkIsolationGetAppContainerConfig;
use windows_sys::Win32::Security::Authorization::{
    ConvertSidToStringSidW, ConvertStringSecurityDescriptorToSecurityDescriptorW,
    GetNamedSecurityInfoW, SetSecurityInfo, SDDL_REVISION_1, SE_FILE_OBJECT,
};
use windows_sys::Win32::Security::Cryptography::{
    BCryptGenRandom, BCRYPT_USE_SYSTEM_PREFERRED_RNG,
};
use windows_sys::Win32::Security::Isolation::CreateAppContainerProfile;
use windows_sys::Win32::Security::{
    AccessCheck, DeriveCapabilitySidsFromName, DuplicateToken, EqualSid, FreeSid, GetAce,
    GetSecurityDescriptorControl, GetSecurityDescriptorDacl, GetSecurityDescriptorOwner,
    GetSecurityDescriptorSacl, GetTokenInformation, IsValidSid, SecurityImpersonation,
    TokenAppContainerSid, TokenCapabilities, TokenIsAppContainer, TokenUser, ACCESS_ALLOWED_ACE,
    ACE_HEADER, DACL_SECURITY_INFORMATION, GENERIC_MAPPING, GROUP_SECURITY_INFORMATION,
    LABEL_SECURITY_INFORMATION, OWNER_SECURITY_INFORMATION, PRIVILEGE_SET,
    PROTECTED_DACL_SECURITY_INFORMATION, PSID, SECURITY_ATTRIBUTES, SE_DACL_PROTECTED,
    SID_AND_ATTRIBUTES, TOKEN_APPCONTAINER_INFORMATION, TOKEN_DUPLICATE, TOKEN_GROUPS,
    TOKEN_INFORMATION_CLASS, TOKEN_QUERY, TOKEN_USER,
};
use windows_sys::Win32::Storage::FileSystem::{
    CreateDirectoryW, GetFileInformationByHandle, BY_HANDLE_FILE_INFORMATION, DELETE,
    FILE_APPEND_DATA, FILE_ATTRIBUTE_DIRECTORY, FILE_ATTRIBUTE_REPARSE_POINT, FILE_DELETE_CHILD,
    FILE_EXECUTE, FILE_FLAG_BACKUP_SEMANTICS, FILE_FLAG_OPEN_REPARSE_POINT, FILE_GENERIC_EXECUTE,
    FILE_GENERIC_READ, FILE_GENERIC_WRITE, FILE_READ_DATA, FILE_WRITE_DATA, READ_CONTROL,
    WRITE_DAC, WRITE_OWNER,
};
use windows_sys::Win32::System::Memory::{GetProcessHeap, HeapFree};
use windows_sys::Win32::System::SystemServices::{
    ACCESS_ALLOWED_ACE_TYPE, SE_GROUP_ENABLED, SE_GROUP_USE_FOR_DENY_ONLY,
};
use windows_sys::Win32::System::Threading::{GetCurrentProcess, OpenProcessToken};

use super::paths::ReadOnlyMountEntry;
use super::{checked, error_code, invalid, ledger, new_handle, operation, wide};

struct CapabilitySids {
    sids: *mut PSID,
    count: u32,
}

impl Drop for CapabilitySids {
    fn drop(&mut self) {
        if !self.sids.is_null() {
            for index in 0..self.count as usize {
                unsafe { LocalFree(*self.sids.add(index)) };
            }
            unsafe { LocalFree(self.sids.cast()) };
        }
    }
}

pub(super) struct RegistryReadCapability(CapabilitySids);

impl RegistryReadCapability {
    pub(super) fn derive() -> io::Result<Self> {
        let name = wide(OsStr::new("registryRead"))?;
        let mut groups = CapabilitySids {
            sids: null_mut(),
            count: 0,
        };
        let mut capabilities = CapabilitySids {
            sids: null_mut(),
            count: 0,
        };
        checked(
            unsafe {
                DeriveCapabilitySidsFromName(
                    name.as_ptr(),
                    &mut groups.sids,
                    &mut groups.count,
                    &mut capabilities.sids,
                    &mut capabilities.count,
                )
            },
            "derive the sandbox registryRead capability",
        )?;
        if capabilities.count != 1 || capabilities.sids.is_null() {
            return Err(invalid("expected one Windows registryRead capability SID"));
        }
        let result = Self(capabilities);
        let sid = result.sid();
        if sid.is_null() || unsafe { IsValidSid(sid) } == 0 {
            return Err(invalid("invalid Windows registryRead capability SID"));
        }
        Ok(result)
    }

    fn sid(&self) -> PSID {
        unsafe { *self.0.sids }
    }

    pub(super) fn attributes(&self) -> SID_AND_ATTRIBUTES {
        SID_AND_ATTRIBUTES {
            Sid: self.sid(),
            Attributes: SE_GROUP_ENABLED as u32,
        }
    }

    fn is_only_enabled_capability(&self, token: &OwnedHandle) -> io::Result<bool> {
        let buffer = token_data(
            token,
            TokenCapabilities,
            size_of::<TOKEN_GROUPS>(),
            "read sandbox registryRead capability",
        )?;
        let groups = unsafe { &*buffer.as_ptr().cast::<TOKEN_GROUPS>() };
        let capability = &groups.Groups[0];
        Ok(groups.GroupCount == 1
            && !capability.Sid.is_null()
            && capability.Attributes & SE_GROUP_ENABLED as u32 != 0
            && capability.Attributes & SE_GROUP_USE_FOR_DENY_ONLY as u32 == 0
            && unsafe { IsValidSid(capability.Sid) } != 0
            && unsafe { EqualSid(self.sid(), capability.Sid) } != 0)
    }
}

pub(super) struct Profile {
    pub sid: PSID,
    name: Vec<u16>,
    pub stem: String,
    reservation: ledger::Reservation,
}

impl Profile {
    pub(super) fn create(reservation: ledger::Reservation) -> io::Result<Self> {
        let stem = reservation.profile.clone();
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
            if hr as u32 == (0x8007_0000 | ERROR_ALREADY_EXISTS) {
                // The existing OS profile was never created by this launcher.
                reservation.clear()?;
            }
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
            if ledger::delete_profile(&name).is_ok() {
                reservation.clear()?;
            }
            return Err(invalid("Windows did not return a sandbox identity"));
        }
        Ok(Self {
            name,
            sid,
            stem,
            reservation,
        })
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
        readonly: &[ReadOnlyMountEntry],
        out: &Path,
    ) -> io::Result<()> {
        let caller = token(unsafe { GetCurrentProcess() }, TOKEN_QUERY)?;
        let caller_sid = token_user_sid(&caller)?;
        let sandbox_sid = sid_string(self.sid)?;
        let existing_access = format!("(A;;FA;;;SY)(A;;FA;;;BA)(A;;FA;;;{caller_sid})(A;;RC;;;OW)");
        let input = Descriptor::new(&format!("D:P{existing_access}(A;;FRFX;;;{sandbox_sid})"))?;
        for entry in readonly {
            let acl = if entry.directory {
                MountAcl::InputDirectory
            } else {
                MountAcl::InputFile
            };
            apply_acl(&entry.path, &input, acl)?;
        }
        let output = Descriptor::new(&format!(
            "D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;FA;;;{caller_sid})\
             (A;CI;0x001301ff;;;{sandbox_sid})(A;OIIO;0x0013019f;;;{sandbox_sid})\
             S:(ML;OICI;NW;;;LW)"
        ))?;
        apply_acl(out, &output, MountAcl::OutputDirectory)
    }

    pub(super) fn verify_token(
        &self,
        process: HANDLE,
        runtime_root: &Path,
        python: &Path,
        profile_ledger: &Path,
        registry_read: &RegistryReadCapability,
    ) -> io::Result<()> {
        let token = token(process, TOKEN_QUERY | TOKEN_DUPLICATE)?;
        if token_first_dword(
            &token,
            TokenIsAppContainer,
            "read sandbox AppContainer flag",
        )? != 1
        {
            return Err(invalid("unexpected child AppContainer token"));
        }
        let identity = token_data(
            &token,
            TokenAppContainerSid,
            size_of::<TOKEN_APPCONTAINER_INFORMATION>(),
            "read sandbox AppContainer SID",
        )?;
        // The SID pointer refers to the trailing storage in identity.
        let identity_sid = unsafe {
            (*identity.as_ptr().cast::<TOKEN_APPCONTAINER_INFORMATION>()).TokenAppContainer
        };
        if identity_sid.is_null()
            || unsafe { IsValidSid(identity_sid) } == 0
            || unsafe { EqualSid(self.sid, identity_sid) } == 0
        {
            return Err(invalid("unexpected child AppContainer identity"));
        }
        if !registry_read.is_only_enabled_capability(&token)? {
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
        let private = Descriptor::for_path(profile_ledger)?;
        for right in [
            FILE_READ_DATA,
            FILE_WRITE_DATA,
            FILE_APPEND_DATA,
            FILE_DELETE_CHILD,
            WRITE_DAC,
            WRITE_OWNER,
            DELETE,
        ] {
            if can_access(&clone, &private, right)? {
                return Err(invalid("sandbox can access the private profile ledger"));
            }
        }
        Ok(())
    }
}

impl Drop for Profile {
    fn drop(&mut self) {
        if ledger::delete_profile(&self.name).is_ok() {
            let _ = self.reservation.clear();
        }
        unsafe { FreeSid(self.sid) };
    }
}

pub(super) fn random_hex() -> io::Result<String> {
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
    Ok(nonce.iter().map(|byte| format!("{byte:02x}")).collect())
}

pub(super) fn create_private_ledger(path: &Path) -> io::Result<()> {
    let caller = token(unsafe { GetCurrentProcess() }, TOKEN_QUERY)?;
    let user = token_user_sid(&caller)?;
    let descriptor = Descriptor::new(&format!(
        "D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;FA;;;{user})(A;;RC;;;OW)"
    ))?;
    let attributes = SECURITY_ATTRIBUTES {
        nLength: size_of::<SECURITY_ATTRIBUTES>() as u32,
        lpSecurityDescriptor: descriptor.raw(),
        bInheritHandle: 0,
    };
    let name = wide(path.as_os_str())?;
    if unsafe { CreateDirectoryW(name.as_ptr(), &attributes) } == 0 {
        let error = io::Error::last_os_error();
        if error.raw_os_error() != Some(ERROR_ALREADY_EXISTS as i32) {
            return Err(operation(
                "initialize private sandbox profile ledger",
                error,
            ));
        }
    }
    Ok(())
}

pub(super) fn verify_private_ledger(path: &Path) -> io::Result<()> {
    let descriptor = Descriptor::for_path(path)?;
    let caller = token(unsafe { GetCurrentProcess() }, TOKEN_QUERY)?;
    let user = token_user_sid(&caller)?;
    let permitted = |sid: &str| sid == user || matches!(sid, "S-1-5-18" | "S-1-5-32-544");
    let mut owner = null_mut();
    let mut defaulted = 0;
    checked(
        unsafe { GetSecurityDescriptorOwner(descriptor.raw(), &mut owner, &mut defaulted) },
        "verify private sandbox ledger owner",
    )?;
    if owner.is_null() || !permitted(&sid_string(owner)?) {
        return Err(invalid(
            "the profile ledger is not owned by the current Windows instance user",
        ));
    }
    let mut control = 0;
    let mut revision = 0;
    checked(
        unsafe { GetSecurityDescriptorControl(descriptor.raw(), &mut control, &mut revision) },
        "verify private sandbox ledger inheritance",
    )?;
    let mut present = 0;
    let mut acl = null_mut();
    checked(
        unsafe {
            GetSecurityDescriptorDacl(descriptor.raw(), &mut present, &mut acl, &mut defaulted)
        },
        "verify private sandbox ledger ACL",
    )?;
    if control & SE_DACL_PROTECTED == 0 || present == 0 || acl.is_null() {
        return Err(invalid("the profile ledger needs a protected private ACL"));
    }
    for index in 0..u32::from(unsafe { (*acl).AceCount }) {
        let mut raw = null_mut();
        checked(
            unsafe { GetAce(acl, index, &mut raw) },
            "inspect sandbox ledger ACL entry",
        )?;
        if raw.is_null() {
            return Err(invalid("missing profile ledger ACL entry"));
        }
        let header = unsafe { &*raw.cast::<ACE_HEADER>() };
        if u32::from(header.AceType) != ACCESS_ALLOWED_ACE_TYPE
            || usize::from(header.AceSize) < size_of::<ACCESS_ALLOWED_ACE>()
        {
            return Err(invalid("unexpected profile ledger ACL entry"));
        }
        let ace = raw.cast::<ACCESS_ALLOWED_ACE>();
        let sid = unsafe { std::ptr::addr_of_mut!((*ace).SidStart) }.cast();
        if unsafe { IsValidSid(sid) } == 0 {
            return Err(invalid("invalid profile ledger ACL identity"));
        }
        let name = sid_string(sid)?;
        if !permitted(&name) && name != "S-1-3-4" {
            return Err(invalid(
                "the profile ledger ACL is shared with an unexpected identity",
            ));
        }
    }
    Ok(())
}

fn token(process: HANDLE, access: u32) -> io::Result<OwnedHandle> {
    let mut raw = null_mut();
    checked(
        unsafe { OpenProcessToken(process, access, &mut raw) },
        "open sandbox token",
    )?;
    new_handle(raw, "open sandbox token")
}

fn token_data(
    token: &OwnedHandle,
    class: TOKEN_INFORMATION_CLASS,
    minimum_bytes: usize,
    step: &'static str,
) -> io::Result<Vec<usize>> {
    let mut bytes = 0;
    let measured =
        unsafe { GetTokenInformation(token.as_raw_handle(), class, null_mut(), 0, &mut bytes) };
    if measured == 0 {
        let error = io::Error::last_os_error();
        if error.raw_os_error() != Some(ERROR_INSUFFICIENT_BUFFER as i32) {
            return Err(operation(step, error));
        }
    }
    if (bytes as usize) < minimum_bytes {
        return Err(invalid(step));
    }
    // Token structures containing pointers and their trailing SIDs share an
    // aligned allocation. A byte vector cannot guarantee this alignment in Rust.
    let capacity = bytes;
    let mut buffer = vec![0usize; (capacity as usize).div_ceil(size_of::<usize>())];
    checked(
        unsafe {
            GetTokenInformation(
                token.as_raw_handle(),
                class,
                buffer.as_mut_ptr().cast(),
                capacity,
                &mut bytes,
            )
        },
        step,
    )?;
    if (bytes as usize) < minimum_bytes || bytes > capacity {
        return Err(invalid(step));
    }
    Ok(buffer)
}

fn token_first_dword(
    token: &OwnedHandle,
    class: TOKEN_INFORMATION_CLASS,
    step: &'static str,
) -> io::Result<u32> {
    let buffer = token_data(token, class, size_of::<u32>(), step)?;
    Ok(unsafe { buffer.as_ptr().cast::<u32>().read() })
}

fn token_user_sid(token: &OwnedHandle) -> io::Result<String> {
    // TOKEN_USER includes a pointer to the SID held in the same aligned buffer.
    let buffer = token_data(
        token,
        TokenUser,
        size_of::<TOKEN_USER>(),
        "read sandbox user SID",
    )?;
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
            return Err(error_code("read sandbox path ACL", code));
        }
        Ok(Self(LocalAlloc(raw)))
    }

    fn raw(&self) -> *mut std::ffi::c_void {
        self.0 .0
    }
}

enum MountAcl {
    InputFile,
    InputDirectory,
    OutputDirectory,
}

fn apply_acl(path: &Path, descriptor: &Descriptor, target: MountAcl) -> io::Result<()> {
    let (open_step, update_step) = match target {
        MountAcl::InputFile => (
            "open sandbox input file ACL",
            "apply sandbox input file ACL",
        ),
        MountAcl::InputDirectory => (
            "open sandbox input directory ACL",
            "apply sandbox input directory ACL",
        ),
        MountAcl::OutputDirectory => (
            "open sandbox output directory ACL",
            "apply sandbox output directory ACL and integrity label",
        ),
    };
    let output = matches!(target, MountAcl::OutputDirectory);
    let expected_directory = !matches!(target, MountAcl::InputFile);
    // SetSecurityInfo on NTFS also reads the descriptor when applying a protected
    // DACL. A handle opened with WRITE_DAC (and WRITE_OWNER for the label) alone
    // opens successfully but fails at SetSecurityInfo with ERROR_ACCESS_DENIED.
    let handle = OpenOptions::new()
        .access_mode(READ_CONTROL | WRITE_DAC | if output { WRITE_OWNER } else { 0 })
        .custom_flags(FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT)
        .open(path)
        .map_err(|error| operation(open_step, error))?;
    let mut info = BY_HANDLE_FILE_INFORMATION::default();
    checked(
        unsafe { GetFileInformationByHandle(handle.as_raw_handle(), &mut info) },
        "inspect sandbox ACL target",
    )?;
    let is_directory = info.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY != 0;
    if info.dwFileAttributes & FILE_ATTRIBUTE_REPARSE_POINT != 0
        || is_directory != expected_directory
        || (!is_directory && info.nNumberOfLinks != 1)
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
        Err(error_code(update_step, status))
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

#[cfg(test)]
mod tests {
    use super::*;
    use windows_sys::Win32::Security::TokenGroups;

    #[test]
    fn registry_read_derives_the_expected_windows_capability() {
        let registry_read = RegistryReadCapability::derive().unwrap();
        let attributes = registry_read.attributes();
        assert_eq!(attributes.Attributes, SE_GROUP_ENABLED as u32);
        assert_eq!(
            sid_string(attributes.Sid).unwrap(),
            "S-1-15-3-1024-1065365936-1281604716-3511738428-1654721687-432734479-3232135806-4053264122-3456934681",
        );
    }

    #[test]
    fn queries_actual_windows_token_with_trailing_sid_and_group_data() {
        let token = token(unsafe { GetCurrentProcess() }, TOKEN_QUERY).unwrap();
        assert!(token_user_sid(&token).unwrap().starts_with("S-1-"));
        let group_count = token_first_dword(&token, TokenGroups, "read test token groups").unwrap();
        assert!(group_count > 0);

        let is_app_container =
            token_first_dword(&token, TokenIsAppContainer, "read test AppContainer flag").unwrap();
        let identity = token_data(
            &token,
            TokenAppContainerSid,
            size_of::<TOKEN_APPCONTAINER_INFORMATION>(),
            "read test AppContainer SID",
        )
        .unwrap();
        let sid = unsafe {
            (*identity.as_ptr().cast::<TOKEN_APPCONTAINER_INFORMATION>()).TokenAppContainer
        };
        assert_eq!(is_app_container == 0, sid.is_null());
        let capabilities =
            token_first_dword(&token, TokenCapabilities, "read test capabilities").unwrap();
        if is_app_container == 0 {
            assert_eq!(capabilities, 0);
        }
    }
}
