mod job;
mod ledger;
mod paths;
mod security;

use crate::{Request, ResultReport, MAX_CAPTURE_BYTES};
use std::ffi::{OsStr, OsString};
use std::fs::{self, File};
use std::io::{self, Read};
use std::mem::size_of;
use std::os::windows::ffi::{OsStrExt, OsStringExt};
use std::os::windows::io::{AsRawHandle, FromRawHandle, OwnedHandle};
use std::path::Path;
use std::ptr::{null, null_mut};
use std::thread::{self, JoinHandle};
use std::time::Instant;
use windows_sys::core::BOOL;
use windows_sys::Win32::Foundation::{
    SetHandleInformation, HANDLE, HANDLE_FLAG_INHERIT, INVALID_HANDLE_VALUE, WAIT_OBJECT_0,
};
use windows_sys::Win32::Security::{SECURITY_ATTRIBUTES, SECURITY_CAPABILITIES};
use windows_sys::Win32::System::JobObjects::IsProcessInJob;
use windows_sys::Win32::System::Pipes::CreatePipe;
use windows_sys::Win32::System::SystemInformation::GetWindowsDirectoryW;
use windows_sys::Win32::System::Threading::{
    CreateProcessW, DeleteProcThreadAttributeList, InitializeProcThreadAttributeList, ResumeThread,
    TerminateProcess, UpdateProcThreadAttribute, WaitForSingleObject, CREATE_SUSPENDED,
    CREATE_UNICODE_ENVIRONMENT, DETACHED_PROCESS, EXTENDED_STARTUPINFO_PRESENT,
    LPPROC_THREAD_ATTRIBUTE_LIST, PROCESS_INFORMATION,
    PROC_THREAD_ATTRIBUTE_ALL_APPLICATION_PACKAGES_POLICY, PROC_THREAD_ATTRIBUTE_HANDLE_LIST,
    PROC_THREAD_ATTRIBUTE_JOB_LIST, PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES,
    STARTF_USESTDHANDLES, STARTUPINFOEXW,
};
use windows_sys::Win32::System::WindowsProgramming::PROCESS_CREATION_ALL_APPLICATION_PACKAGES_OPT_OUT;

pub(super) fn run(mut request: Request) -> io::Result<ResultReport> {
    let timeout = request.validate_limits()?;
    let parent = job::caller()?;
    let readonly = paths::prepare(&mut request)?;
    let registry_read = security::RegistryReadCapability::derive()?;
    let ledger = ledger::ProfileLedger::open(&request.profile_ledger)?;
    let profile = security::Profile::create(ledger.reserve()?)?;
    profile.verify_no_loopback()?;
    profile.grant_mounts(&readonly, &request.out_dir)?;
    let temp = request.out_dir.join(&profile.stem);
    fs::create_dir(&temp)
        .map_err(|error| operation("create sandbox temporary directory", error))?;

    let job = job::Job::create(&request)?;
    let (child, primary, stdout, stderr) = launch(&request, &temp, &profile, &registry_read, &job)?;
    let mut in_job = 0;
    let checked_job = unsafe { IsProcessInJob(child.as_raw_handle(), job.raw(), &mut in_job) };
    if checked_job == 0 || in_job == 0 {
        let error = if checked_job == 0 {
            operation("verify sandbox job membership", io::Error::last_os_error())
        } else {
            invalid("child is outside the sandbox job")
        };
        // No user entrypoint has run. The job is bound at process creation, so
        // a membership failure indicates an unusable Windows sandbox.
        unsafe { TerminateProcess(child.as_raw_handle(), 1) };
        return Err(error);
    }
    profile.verify_token(
        child.as_raw_handle(),
        &request.runtime_root,
        &request.python,
        &request.profile_ledger,
        &registry_read,
    )?;
    profile.verify_no_loopback()?;
    let stdout = capture(stdout)?;
    let stderr = capture(stderr)?;
    let started = Instant::now();
    let mut cpu = job::CpuSamples::new(started);
    if unsafe { ResumeThread(primary.as_raw_handle()) } != 1 {
        return Err(operation(
            "resume isolated sandbox",
            io::Error::last_os_error(),
        ));
    }
    drop(primary);
    let completion = job.wait(&child, &parent, started, timeout, &mut cpu);
    // Kill any remaining descendants before collecting output, including when
    // the research process exited cleanly or the caller disappeared.
    let exit_code = completion.as_ref().map_or(1, job::Completion::exit_code);
    job.terminate(exit_code)?;
    if unsafe { WaitForSingleObject(child.as_raw_handle(), 5000) } != WAIT_OBJECT_0 {
        return Err(invalid("sandbox child termination was not confirmed"));
    }
    let (stdout, stdout_truncated) = capture_result(stdout)?;
    let (stderr, stderr_truncated) = capture_result(stderr)?;
    let completion = completion?;
    let elapsed = started.elapsed();
    let mut usage = job.usage(elapsed, &mut cpu)?;
    usage.stdout_truncated = stdout_truncated;
    usage.stderr_truncated = stderr_truncated;

    Ok(ResultReport {
        exit_code: i64::from(exit_code),
        stdout,
        stderr,
        timed_out: matches!(completion, job::Completion::Timeout),
        oom_killed: matches!(completion, job::Completion::OutOfMemory),
        duration_seconds: elapsed.as_secs_f64(),
        usage,
    })
}

pub(super) fn reclaim_profiles(root: &Path) -> io::Result<ledger::ReclaimReport> {
    ledger::reclaim_profiles(root)
}

fn launch(
    request: &Request,
    temp: &Path,
    profile: &security::Profile,
    registry_read: &security::RegistryReadCapability,
    job: &job::Job,
) -> io::Result<(OwnedHandle, OwnedHandle, OwnedHandle, OwnedHandle)> {
    let (input, input_writer) = pipe()?;
    drop(input_writer);
    let (stdout, stdout_writer) = pipe()?;
    let (stderr, stderr_writer) = pipe()?;
    for reader in [&stdout, &stderr] {
        checked(
            unsafe { SetHandleInformation(reader.as_raw_handle(), HANDLE_FLAG_INHERIT, 0) },
            "keep parent log handles private",
        )?;
    }
    let inheritable = [
        input.as_raw_handle(),
        stdout_writer.as_raw_handle(),
        stderr_writer.as_raw_handle(),
    ];
    let jobs = [job.raw()];
    // The fixed capability is necessary for Windows Side-by-Side activation of
    // the bundled Python binaries. It grants no network access.
    let mut registry_read = registry_read.attributes();
    let capabilities = SECURITY_CAPABILITIES {
        AppContainerSid: profile.sid,
        Capabilities: &mut registry_read,
        CapabilityCount: 1,
        Reserved: 0,
    };
    let policy = PROCESS_CREATION_ALL_APPLICATION_PACKAGES_OPT_OUT;
    let attrs = Attributes::new(4)?;
    attrs.set(PROC_THREAD_ATTRIBUTE_HANDLE_LIST, &inheritable)?;
    attrs.set(PROC_THREAD_ATTRIBUTE_JOB_LIST, &jobs)?;
    attrs.set(PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES, &capabilities)?;
    attrs.set(
        PROC_THREAD_ATTRIBUTE_ALL_APPLICATION_PACKAGES_POLICY,
        &policy,
    )?;

    let mut startup = STARTUPINFOEXW::default();
    startup.StartupInfo.cb = size_of::<STARTUPINFOEXW>() as u32;
    startup.StartupInfo.dwFlags = STARTF_USESTDHANDLES;
    startup.StartupInfo.hStdInput = input.as_raw_handle();
    startup.StartupInfo.hStdOutput = stdout_writer.as_raw_handle();
    startup.StartupInfo.hStdError = stderr_writer.as_raw_handle();
    startup.lpAttributeList = attrs.raw();
    let mut info = PROCESS_INFORMATION::default();
    let python = wide(request.python.as_os_str())?;
    let cwd = wide(request.code_dir.as_os_str())?;
    let mut command = command(request)?;
    let environment = environment(temp)?;
    // CREATE_NO_WINDOW still starts a console host for console executables on
    // Windows. Detach from the console and use only the explicit stdio pipes,
    // keeping the job's process slots available for the isolated workload.
    checked(
        unsafe {
            CreateProcessW(
                python.as_ptr(),
                command.as_mut_ptr(),
                null(),
                null(),
                1,
                DETACHED_PROCESS
                    | CREATE_SUSPENDED
                    | CREATE_UNICODE_ENVIRONMENT
                    | EXTENDED_STARTUPINFO_PRESENT,
                environment.as_ptr().cast(),
                cwd.as_ptr(),
                &startup.StartupInfo,
                &mut info,
            )
        },
        "create isolated Python process",
    )?;
    let child = new_handle(info.hProcess, "open isolated process")?;
    let primary = new_handle(info.hThread, "open isolated primary thread")?;
    Ok((child, primary, stdout, stderr))
}

fn command(request: &Request) -> io::Result<Vec<u16>> {
    let args = [
        request.python.as_os_str(),
        OsStr::new("-I"),
        OsStr::new("-B"),
        OsStr::new("-m"),
        OsStr::new("finboard_research_kit.harness"),
        OsStr::new("--code-dir"),
        request.code_dir.as_os_str(),
        OsStr::new("--data-dir"),
        request.data_dir.as_os_str(),
        OsStr::new("--out-dir"),
        request.out_dir.as_os_str(),
        OsStr::new("--mode"),
        OsStr::new(request.mode.as_str()),
    ];
    let mut result = Vec::new();
    for arg in args {
        if !result.is_empty() {
            result.push(b' ' as u16);
        }
        let text = wide(arg)?;
        quote(&text[..text.len() - 1], &mut result);
    }
    result.push(0);
    Ok(result)
}

fn quote(text: &[u16], result: &mut Vec<u16>) {
    const QUOTE: u16 = b'"' as u16;
    const SLASH: u16 = b'\\' as u16;
    result.push(QUOTE);
    let mut slashes = 0;
    for &letter in text {
        if letter == SLASH {
            slashes += 1;
            continue;
        }
        let count = if letter == QUOTE {
            2 * slashes + 1
        } else {
            slashes
        };
        result.extend(std::iter::repeat_n(SLASH, count));
        result.push(letter);
        slashes = 0;
    }
    result.extend(std::iter::repeat_n(SLASH, 2 * slashes));
    result.push(QUOTE);
}

fn environment(temp: &Path) -> io::Result<Vec<u16>> {
    let mut win = [0u16; 260];
    let length = unsafe { GetWindowsDirectoryW(win.as_mut_ptr(), win.len() as u32) } as usize;
    if length == 0 || length >= win.len() {
        return Err(invalid("Windows system directory is unavailable"));
    }
    let system_root = OsString::from_wide(&win[..length]);
    let local_app_data = std::env::var_os("LOCALAPPDATA")
        .filter(|path| Path::new(path).is_absolute())
        .ok_or_else(|| invalid("Windows LOCALAPPDATA is required for the sandbox profile"))?;
    let one = OsStr::new("1");
    // CreateProcess needs LOCALAPPDATA to locate the registered profile and
    // redirects the child's value to that AppContainer's own directory.
    // All other entries are synthesized in Windows case-insensitive order.
    let variables = [
        ("BLIS_NUM_THREADS", one),
        ("LOCALAPPDATA", local_app_data.as_os_str()),
        ("MKL_NUM_THREADS", one),
        ("NUMEXPR_NUM_THREADS", one),
        ("OMP_NUM_THREADS", one),
        ("OPENBLAS_NUM_THREADS", one),
        ("POLARS_MAX_THREADS", one),
        ("SYSTEMROOT", system_root.as_os_str()),
        ("TEMP", temp.as_os_str()),
        ("TMP", temp.as_os_str()),
        ("TMPDIR", temp.as_os_str()),
        ("VECLIB_MAXIMUM_THREADS", one),
        ("WINDIR", system_root.as_os_str()),
    ];
    let mut result = Vec::new();
    for (name, value) in variables {
        result.extend(name.encode_utf16());
        result.push(b'=' as u16);
        result.extend(wide(value)?);
    }
    result.push(0);
    Ok(result)
}

fn pipe() -> io::Result<(OwnedHandle, OwnedHandle)> {
    let mut reader = null_mut();
    let mut writer = null_mut();
    let security = SECURITY_ATTRIBUTES {
        nLength: size_of::<SECURITY_ATTRIBUTES>() as u32,
        lpSecurityDescriptor: null_mut(),
        bInheritHandle: 1,
    };
    checked(
        unsafe { CreatePipe(&mut reader, &mut writer, &security, 0) },
        "create sandbox pipe",
    )?;
    Ok((
        new_handle(reader, "open sandbox pipe")?,
        new_handle(writer, "open sandbox pipe")?,
    ))
}

type Capture = JoinHandle<io::Result<(String, bool)>>;

fn capture(pipe: OwnedHandle) -> io::Result<Capture> {
    thread::Builder::new()
        .name("sandbox-log".to_owned())
        .spawn(move || {
            let mut reader = File::from(pipe);
            let mut chunk = [0u8; 8192];
            let mut bytes = Vec::new();
            let mut truncated = false;
            loop {
                let length = match reader.read(&mut chunk) {
                    Err(error) if error.kind() == io::ErrorKind::BrokenPipe => 0,
                    result => result?,
                };
                if length == 0 {
                    let mut decoded = String::from_utf8_lossy(&bytes).into_owned();
                    if decoded.len() > MAX_CAPTURE_BYTES {
                        let mut boundary = MAX_CAPTURE_BYTES;
                        while !decoded.is_char_boundary(boundary) {
                            boundary -= 1;
                        }
                        decoded.truncate(boundary);
                        truncated = true;
                    }
                    return Ok((decoded, truncated));
                }
                let kept = length.min(MAX_CAPTURE_BYTES - bytes.len());
                bytes.extend_from_slice(&chunk[..kept]);
                truncated |= kept < length;
            }
        })
}

fn capture_result(capture: Capture) -> io::Result<(String, bool)> {
    capture
        .join()
        .map_err(|_| invalid("sandbox log reader failed"))?
        .map_err(|error| operation("read sandbox log", error))
}

struct Attributes(Vec<usize>);

impl Attributes {
    fn new(count: u32) -> io::Result<Self> {
        let mut length = 0;
        unsafe { InitializeProcThreadAttributeList(null_mut(), count, 0, &mut length) };
        if length == 0 {
            return Err(invalid(
                "Windows process isolation attributes are unavailable",
            ));
        }
        let mut storage = vec![0usize; length.div_ceil(size_of::<usize>())];
        checked(
            unsafe {
                InitializeProcThreadAttributeList(
                    storage.as_mut_ptr().cast(),
                    count,
                    0,
                    &mut length,
                )
            },
            "initialize Windows sandbox process attributes",
        )?;
        Ok(Self(storage))
    }

    fn raw(&self) -> LPPROC_THREAD_ATTRIBUTE_LIST {
        self.0.as_ptr().cast_mut().cast()
    }

    fn set<T>(&self, kind: u32, value: &T) -> io::Result<()> {
        checked(
            unsafe {
                UpdateProcThreadAttribute(
                    self.raw(),
                    0,
                    kind as usize,
                    (value as *const T).cast_mut().cast(),
                    size_of::<T>(),
                    null_mut(),
                    null_mut(),
                )
            },
            "apply Windows sandbox process attributes",
        )
    }
}

impl Drop for Attributes {
    fn drop(&mut self) {
        unsafe { DeleteProcThreadAttributeList(self.raw()) };
    }
}

fn wide(value: &OsStr) -> io::Result<Vec<u16>> {
    let mut result: Vec<_> = value.encode_wide().collect();
    if result.contains(&0) {
        return Err(invalid("sandbox paths cannot contain nulls"));
    }
    result.push(0);
    Ok(result)
}

fn new_handle(raw: HANDLE, step: &'static str) -> io::Result<OwnedHandle> {
    if raw.is_null() || raw == INVALID_HANDLE_VALUE {
        Err(operation(step, io::Error::last_os_error()))
    } else {
        Ok(unsafe { OwnedHandle::from_raw_handle(raw) })
    }
}

fn checked(ok: BOOL, step: &'static str) -> io::Result<()> {
    if ok != 0 {
        Ok(())
    } else {
        Err(operation(step, io::Error::last_os_error()))
    }
}

fn invalid(message: &'static str) -> io::Error {
    io::Error::new(io::ErrorKind::InvalidInput, message)
}

fn operation(step: &'static str, error: io::Error) -> io::Error {
    let detail = match error.raw_os_error() {
        Some(code) => format!("{step} (Windows error {code})"),
        None => step.to_owned(),
    };
    io::Error::new(error.kind(), detail)
}

fn error_code(step: &'static str, code: u32) -> io::Error {
    operation(step, io::Error::from_raw_os_error(code as i32))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn quotes_windows_arguments_literally() {
        for (input, expected) in [
            (r"C:\some directory\name", r#""C:\some directory\name""#),
            (r"C:\some directory\", r#""C:\some directory\\""#),
            (r#"a"b"#, r#""a\"b""#),
        ] {
            let mut output = Vec::new();
            quote(&input.encode_utf16().collect::<Vec<_>>(), &mut output);
            assert_eq!(String::from_utf16(&output).unwrap(), expected);
        }
    }
}
