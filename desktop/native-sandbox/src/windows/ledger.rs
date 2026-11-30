use serde::{Deserialize, Serialize};
use std::fs::{self, File, OpenOptions};
use std::io::{self, Read, Write};
use std::os::windows::fs::{MetadataExt, OpenOptionsExt};
use std::os::windows::io::AsRawHandle;
use std::path::{Path, PathBuf};
use windows_sys::Win32::Foundation::{
    ERROR_INVALID_PARAMETER, WAIT_FAILED, WAIT_OBJECT_0, WAIT_TIMEOUT,
};
use windows_sys::Win32::Security::Isolation::DeleteAppContainerProfile;
use windows_sys::Win32::Storage::FileSystem::{
    GetFileInformationByHandle, MoveFileExW, BY_HANDLE_FILE_INFORMATION,
    FILE_ATTRIBUTE_REPARSE_POINT, FILE_FLAG_BACKUP_SEMANTICS, FILE_FLAG_OPEN_REPARSE_POINT,
    FILE_READ_ATTRIBUTES, FILE_SHARE_READ, FILE_SHARE_WRITE, MOVEFILE_WRITE_THROUGH, READ_CONTROL,
    SYNCHRONIZE,
};
use windows_sys::Win32::System::Threading::{
    GetCurrentProcess, GetCurrentProcessId, OpenProcess, WaitForSingleObject,
    PROCESS_QUERY_LIMITED_INFORMATION,
};

use super::{checked, invalid, job::birth_time, new_handle, operation, paths, security, wide};

const VERSION: u8 = 1;
const RECORD_LIMIT: u64 = 1024;

pub(super) struct ProfileLedger {
    root: PathBuf,
    scope: String,
    // Forbid directory rename/removal while a launcher or reclaimer uses it.
    _directory: File,
}

pub(super) struct Reservation {
    pub(super) profile: String,
    path: PathBuf,
}

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Record {
    version: u8,
    profile: String,
    launcher_pid: u32,
    launcher_created: u64,
}

#[derive(Default, Serialize)]
pub(crate) struct ReclaimReport {
    removed: usize,
    active: usize,
}

impl ProfileLedger {
    pub(super) fn open(path: &Path) -> io::Result<Self> {
        let path = paths::ledger_candidate(path)?;
        security::create_private_ledger(&path)?;
        Self::open_existing(&path)
    }

    fn open_existing(path: &Path) -> io::Result<Self> {
        let root = paths::local_path(path, true)?;
        let directory = OpenOptions::new()
            .access_mode(READ_CONTROL | FILE_READ_ATTRIBUTES)
            .share_mode(FILE_SHARE_READ | FILE_SHARE_WRITE)
            .custom_flags(FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT)
            .open(&root)
            .map_err(|error| operation("open private sandbox profile ledger", error))?;
        security::verify_private_ledger(&root)?;
        let info = file_info(&directory)?;
        let scope = format!(
            "fb-rs-{:08x}{:08x}{:08x}-",
            info.dwVolumeSerialNumber, info.nFileIndexHigh, info.nFileIndexLow,
        );
        Ok(Self {
            root,
            scope,
            _directory: directory,
        })
    }

    pub(super) fn reserve(&self) -> io::Result<Reservation> {
        let profile = format!("{}{}", self.scope, security::random_hex()?);
        let record = Record {
            version: VERSION,
            profile: profile.clone(),
            launcher_pid: unsafe { GetCurrentProcessId() },
            launcher_created: birth_time(unsafe { GetCurrentProcess() })?,
        };
        let temporary = self.root.join(format!("{profile}.pending"));
        let final_path = self.root.join(format!("{profile}.json"));
        let publish = || -> io::Result<()> {
            let mut file = OpenOptions::new()
                .create_new(true)
                .write(true)
                .share_mode(0)
                .open(&temporary)
                .map_err(|error| operation("create sandbox profile record", error))?;
            let encoded = serde_json::to_vec(&record)?;
            file.write_all(&encoded)
                .and_then(|_| file.sync_all())
                .map_err(|error| operation("persist sandbox profile record", error))?;
            drop(file);
            let source = wide(temporary.as_os_str())?;
            let target = wide(final_path.as_os_str())?;
            checked(
                unsafe { MoveFileExW(source.as_ptr(), target.as_ptr(), MOVEFILE_WRITE_THROUGH) },
                "publish sandbox profile record",
            )
        };
        publish()?;
        Ok(Reservation {
            profile,
            path: final_path,
        })
    }

    fn reclaim_entry(&self, entry: &fs::DirEntry, report: &mut ReclaimReport) -> io::Result<()> {
        let file_name = entry.file_name();
        let Some(file_name) = file_name.to_str() else {
            return Ok(());
        };
        let Some((name, extension)) = file_name.rsplit_once('.') else {
            return Ok(());
        };
        let Some(nonce) = name.strip_prefix(&self.scope) else {
            return Ok(());
        };
        if !matches!(extension, "json" | "pending") || !is_profile_nonce(nonce) {
            return Ok(());
        }
        let path = entry.path();
        let file = match OpenOptions::new()
            .read(true)
            .custom_flags(FILE_FLAG_OPEN_REPARSE_POINT)
            .open(&path)
        {
            Ok(file) => file,
            // The publisher holds a no-sharing handle until the pending record
            // is durable. Do not race a writer, even when its JSON is incomplete.
            Err(error) if error.raw_os_error() == Some(32) && extension == "pending" => {
                report.active += 1;
                return Ok(());
            }
            Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(()),
            Err(error) => return Err(operation("open sandbox profile record", error)),
        };
        let info = file_info(&file)?;
        if info.nNumberOfLinks != 1 || !file.metadata()?.is_file() {
            return Err(invalid("unsafe sandbox profile record"));
        }
        let mut contents = Vec::new();
        file.take(RECORD_LIMIT + 1).read_to_end(&mut contents)?;
        let record = (contents.len() as u64 <= RECORD_LIMIT)
            .then(|| serde_json::from_slice::<Record>(&contents).ok())
            .flatten();
        let Some(record) = record else {
            // An interrupted pre-publish write cannot have created a profile.
            // Leave its incomplete marker for the owner's directory cleanup;
            // it never authorizes deletion of an AppContainer.
            return if extension == "pending" {
                Ok(())
            } else {
                Err(invalid("invalid sandbox profile record"))
            };
        };
        if record.version != VERSION
            || record.profile != name
            || record.launcher_pid == 0
            || record.launcher_created == 0
        {
            return Err(invalid("invalid sandbox profile identity"));
        }
        if launcher_is_alive(&record)? {
            report.active += 1;
            return Ok(());
        }
        if extension == "pending" {
            return remove_record(&path);
        }
        let profile = wide(name.as_ref())?;
        delete_profile(&profile)?;
        remove_record(&path)?;
        report.removed += 1;
        Ok(())
    }
}

impl Reservation {
    pub(super) fn clear(&self) -> io::Result<()> {
        remove_record(&self.path)
    }
}

pub(super) fn reclaim_profiles(path: &Path) -> io::Result<ReclaimReport> {
    let candidate = paths::ledger_candidate(path)?;
    match fs::symlink_metadata(&candidate) {
        Err(error) if error.kind() == io::ErrorKind::NotFound => {
            return Ok(ReclaimReport::default())
        }
        Err(error) => return Err(operation("inspect sandbox profile ledger", error)),
        Ok(_) => {}
    }
    let ledger = ProfileLedger::open_existing(&candidate)?;
    let mut report = ReclaimReport::default();
    let mut first_error = None;
    for entry in fs::read_dir(&ledger.root)? {
        if let Err(error) = ledger.reclaim_entry(&entry?, &mut report) {
            first_error.get_or_insert(error);
        }
    }
    first_error.map_or(Ok(report), Err)
}

pub(super) fn delete_profile(name: &[u16]) -> io::Result<()> {
    let hr = unsafe { DeleteAppContainerProfile(name.as_ptr()) };
    if hr == 0 {
        Ok(())
    } else {
        Err(io::Error::other(format!(
            "delete recorded Windows AppContainer profile (HRESULT 0x{:08X})",
            hr as u32,
        )))
    }
}

fn launcher_is_alive(record: &Record) -> io::Result<bool> {
    let raw = unsafe {
        OpenProcess(
            PROCESS_QUERY_LIMITED_INFORMATION | SYNCHRONIZE,
            0,
            record.launcher_pid,
        )
    };
    if raw.is_null() {
        let error = io::Error::last_os_error();
        if error.raw_os_error() == Some(ERROR_INVALID_PARAMETER as i32) {
            return Ok(false);
        }
        return Err(operation("verify sandbox profile owner process", error));
    }
    let process = new_handle(raw, "open sandbox profile owner process")?;
    if birth_time(process.as_raw_handle())? != record.launcher_created {
        return Ok(false);
    }
    match unsafe { WaitForSingleObject(process.as_raw_handle(), 0) } {
        WAIT_OBJECT_0 => Ok(false),
        WAIT_TIMEOUT => Ok(true),
        WAIT_FAILED => Err(operation(
            "verify sandbox profile owner process",
            io::Error::last_os_error(),
        )),
        _ => Err(invalid("unknown sandbox profile owner process state")),
    }
}

fn file_info(file: &File) -> io::Result<BY_HANDLE_FILE_INFORMATION> {
    let mut info = BY_HANDLE_FILE_INFORMATION::default();
    checked(
        unsafe { GetFileInformationByHandle(file.as_raw_handle(), &mut info) },
        "inspect sandbox profile record identity",
    )?;
    if info.dwFileAttributes & FILE_ATTRIBUTE_REPARSE_POINT != 0
        || file.metadata()?.file_attributes() & FILE_ATTRIBUTE_REPARSE_POINT != 0
    {
        return Err(invalid("sandbox profile ledger cannot use reparse points"));
    }
    Ok(info)
}

fn remove_record(path: &Path) -> io::Result<()> {
    match fs::remove_file(path) {
        Ok(()) => Ok(()),
        Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(()),
        Err(error) => Err(operation("remove sandbox profile record", error)),
    }
}

fn is_profile_nonce(value: &str) -> bool {
    value.len() == 32
        && value
            .bytes()
            .all(|byte| byte.is_ascii_digit() || (b'a'..=b'f').contains(&byte))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn matching_process_creation_time_is_required_even_for_a_live_pid() {
        let mut record = Record {
            version: VERSION,
            profile: String::new(),
            launcher_pid: unsafe { GetCurrentProcessId() },
            launcher_created: birth_time(unsafe { GetCurrentProcess() }).unwrap(),
        };
        assert!(launcher_is_alive(&record).unwrap());
        record.launcher_created -= 1;
        assert!(!launcher_is_alive(&record).unwrap());
    }
}
