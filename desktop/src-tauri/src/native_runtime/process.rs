use std::{
    collections::BTreeMap,
    env,
    ffi::{OsStr, OsString},
    fs::{File, OpenOptions},
    io::{self, Read, Write},
    mem::{size_of, size_of_val},
    os::windows::{
        ffi::OsStrExt,
        io::{AsRawHandle, FromRawHandle, OwnedHandle},
    },
    path::Path,
    process::Command,
    ptr::{null, null_mut},
    thread,
    time::{Duration, Instant},
};

use windows_sys::Win32::{
    Foundation::{DuplicateHandle, DUPLICATE_SAME_ACCESS, HANDLE, WAIT_OBJECT_0, WAIT_TIMEOUT},
    System::{
        JobObjects::{
            CreateJobObjectW, IsProcessInJob, JobObjectBasicAccountingInformation,
            JobObjectExtendedLimitInformation, QueryInformationJobObject, SetInformationJobObject,
            TerminateJobObject, JOBOBJECT_BASIC_ACCOUNTING_INFORMATION,
            JOBOBJECT_EXTENDED_LIMIT_INFORMATION, JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
        },
        Pipes::CreatePipe,
        Threading::{
            CreateProcessW, DeleteProcThreadAttributeList, GetCurrentProcess, GetExitCodeProcess,
            InitializeProcThreadAttributeList, OpenProcess, UpdateProcThreadAttribute,
            WaitForSingleObject, CREATE_NO_WINDOW, CREATE_UNICODE_ENVIRONMENT,
            EXTENDED_STARTUPINFO_PRESENT, LPPROC_THREAD_ATTRIBUTE_LIST, PROCESS_INFORMATION,
            PROCESS_QUERY_LIMITED_INFORMATION, PROCESS_SYNCHRONIZE,
            PROC_THREAD_ATTRIBUTE_HANDLE_LIST, PROC_THREAD_ATTRIBUTE_JOB_LIST,
            STARTF_USESTDHANDLES, STARTUPINFOEXW,
        },
    },
};

pub(super) struct Job(OwnedHandle);

impl Job {
    pub(super) fn new() -> io::Result<Self> {
        // No inheritable handle or global name. Abnormal manager termination closes the last handle.
        let handle = unsafe { CreateJobObjectW(null(), null()) };
        if handle.is_null() {
            return Err(io::Error::last_os_error());
        }
        let handle = unsafe { OwnedHandle::from_raw_handle(handle) };
        let mut limits = JOBOBJECT_EXTENDED_LIMIT_INFORMATION::default();
        limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
        let set = unsafe {
            SetInformationJobObject(
                handle.as_raw_handle(),
                JobObjectExtendedLimitInformation,
                (&raw const limits).cast(),
                size_of_val(&limits) as u32,
            )
        };
        if set == 0 {
            return Err(io::Error::last_os_error());
        }
        Ok(Self(handle))
    }

    pub(super) fn spawn(&self, command: &Command, log: &Path) -> io::Result<Process> {
        let stdin = inherit(&File::open("NUL")?)?;
        let log = inherit(&OpenOptions::new().append(true).create(true).open(log)?)?;
        self.spawn_with_handles(command, &stdin, &log, None)
    }

    pub(super) fn member_process(&self, id: u32) -> io::Result<Process> {
        let handle = unsafe {
            OpenProcess(
                PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_SYNCHRONIZE,
                0,
                id,
            )
        };
        if handle.is_null() {
            return Err(io::Error::last_os_error());
        }
        let handle = unsafe { OwnedHandle::from_raw_handle(handle) };
        let mut member = 0;
        if unsafe { IsProcessInJob(handle.as_raw_handle(), self.0.as_raw_handle(), &mut member) }
            == 0
        {
            return Err(io::Error::last_os_error());
        }
        if member == 0 {
            return Err(io::Error::new(
                io::ErrorKind::PermissionDenied,
                "Process is outside the native runtime job",
            ));
        }
        Ok(Process { handle, id })
    }

    fn spawn_with_handles(
        &self,
        command: &Command,
        stdin: &OwnedHandle,
        stdout: &OwnedHandle,
        stderr: Option<&OwnedHandle>,
    ) -> io::Result<Process> {
        let job_handles = [self.0.as_raw_handle()];
        let mut inherited = vec![stdin.as_raw_handle(), stdout.as_raw_handle()];
        if let Some(stderr) = stderr {
            inherited.push(stderr.as_raw_handle());
        }
        let attributes = Attributes::new()?;
        attributes.set(PROC_THREAD_ATTRIBUTE_JOB_LIST, &job_handles)?;
        attributes.set(PROC_THREAD_ATTRIBUTE_HANDLE_LIST, &inherited)?;

        let mut startup = STARTUPINFOEXW::default();
        startup.StartupInfo.cb = size_of::<STARTUPINFOEXW>() as u32;
        startup.StartupInfo.dwFlags = STARTF_USESTDHANDLES;
        startup.StartupInfo.hStdInput = inherited[0];
        startup.StartupInfo.hStdOutput = inherited[1];
        startup.StartupInfo.hStdError = *inherited.last().expect("stdout handle");
        startup.lpAttributeList = attributes.pointer;
        let mut process = PROCESS_INFORMATION::default();
        let executable = wide(command.get_program())?;
        let cwd = command
            .get_current_dir()
            .map(|path| wide(path.as_os_str()))
            .transpose()?;
        let mut arguments = command_line(command)?;
        let environment = environment_block(command)?;

        // Both the allowed stdio handles and the job are assigned by CreateProcess, before user
        // code can run. A later AssignProcessToJobObject would allow a process or its child to escape.
        let started = unsafe {
            CreateProcessW(
                executable.as_ptr(),
                arguments.as_mut_ptr(),
                null(),
                null(),
                1,
                CREATE_NO_WINDOW | CREATE_UNICODE_ENVIRONMENT | EXTENDED_STARTUPINFO_PRESENT,
                environment.as_ptr().cast(),
                cwd.as_ref().map_or(null(), |path| path.as_ptr()),
                &startup.StartupInfo,
                &mut process,
            )
        };
        if started == 0 {
            return Err(io::Error::last_os_error());
        }
        let _thread = unsafe { OwnedHandle::from_raw_handle(process.hThread) };
        Ok(Process {
            handle: unsafe { OwnedHandle::from_raw_handle(process.hProcess) },
            id: process.dwProcessId,
        })
    }

    pub(super) fn capture(
        command: &Command,
        input: &[u8],
        timeout: Duration,
    ) -> io::Result<Capture> {
        let job = Self::new()?;
        let (stdin, mut input_pipe) = pipe()?;
        let (stdout_pipe, stdout) = pipe()?;
        let (stderr_pipe, stderr) = pipe()?;
        let process = job.spawn_with_handles(
            command,
            &inherit(&stdin)?,
            &inherit(&stdout)?,
            Some(&inherit(&stderr)?),
        )?;
        drop((stdin, stdout, stderr));
        thread::scope(|scope| {
            let input_writer = scope.spawn(move || input_pipe.write_all(input));
            let output = scope.spawn(move || read_bounded(stdout_pipe));
            let errors = scope.spawn(move || read_bounded(stderr_pipe));
            let result = process.wait(timeout);
            // Descendants may still hold the pipe even after their immediate parent exits.
            drop(job);
            let exit_code = result?.ok_or_else(|| {
                io::Error::new(io::ErrorKind::TimedOut, "Local operation timed out")
            })?;
            let _ = input_writer.join();
            Ok(Capture {
                exit_code,
                stdout: output
                    .join()
                    .map_err(|_| io::Error::other("Local operator output failed"))??,
                stderr: errors
                    .join()
                    .map_err(|_| io::Error::other("Local operator output failed"))??,
            })
        })
    }

    pub(super) fn terminate(&self) -> io::Result<()> {
        if unsafe { TerminateJobObject(self.0.as_raw_handle(), 1) } == 0 {
            return Err(io::Error::last_os_error());
        }
        let deadline = Instant::now() + Duration::from_secs(10);
        loop {
            let mut accounting = JOBOBJECT_BASIC_ACCOUNTING_INFORMATION::default();
            let read = unsafe {
                QueryInformationJobObject(
                    self.0.as_raw_handle(),
                    JobObjectBasicAccountingInformation,
                    (&raw mut accounting).cast(),
                    size_of_val(&accounting) as u32,
                    null_mut(),
                )
            };
            if read == 0 {
                return Err(io::Error::last_os_error());
            }
            if accounting.ActiveProcesses == 0 {
                return Ok(());
            }
            if Instant::now() >= deadline {
                return Err(io::Error::new(io::ErrorKind::TimedOut, "Job still active"));
            }
            thread::sleep(Duration::from_millis(50));
        }
    }
}

pub(super) struct Capture {
    pub(super) exit_code: u32,
    pub(super) stdout: Vec<u8>,
    pub(super) stderr: Vec<u8>,
}

fn pipe() -> io::Result<(File, File)> {
    let mut reader = null_mut();
    let mut writer = null_mut();
    if unsafe { CreatePipe(&mut reader, &mut writer, null(), 0) } == 0 {
        return Err(io::Error::last_os_error());
    }
    Ok(unsafe { (File::from_raw_handle(reader), File::from_raw_handle(writer)) })
}

fn read_bounded(pipe: File) -> io::Result<Vec<u8>> {
    let mut bytes = Vec::new();
    pipe.take(1024 * 1024 + 1).read_to_end(&mut bytes)?;
    if bytes.len() > 1024 * 1024 {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "Local operator returned too much output",
        ));
    }
    Ok(bytes)
}

pub(super) struct Process {
    handle: OwnedHandle,
    pub(super) id: u32,
}

impl Process {
    pub(super) fn wait(&self, timeout: Duration) -> io::Result<Option<u32>> {
        let wait = unsafe {
            WaitForSingleObject(
                self.handle.as_raw_handle(),
                timeout.as_millis().min((u32::MAX - 1) as u128) as u32,
            )
        };
        match wait {
            WAIT_TIMEOUT => Ok(None),
            WAIT_OBJECT_0 => {
                let mut exit_code = 0;
                if unsafe { GetExitCodeProcess(self.handle.as_raw_handle(), &mut exit_code) } == 0 {
                    return Err(io::Error::last_os_error());
                }
                Ok(Some(exit_code))
            }
            _ => Err(io::Error::last_os_error()),
        }
    }
}

struct Attributes {
    pointer: LPPROC_THREAD_ATTRIBUTE_LIST,
    _memory: Vec<usize>,
}

impl Attributes {
    fn new() -> io::Result<Self> {
        let mut bytes = 0;
        unsafe { InitializeProcThreadAttributeList(null_mut(), 2, 0, &mut bytes) };
        if bytes == 0 {
            return Err(io::Error::last_os_error());
        }
        let mut memory = vec![0usize; bytes.div_ceil(size_of::<usize>())];
        let pointer = memory.as_mut_ptr().cast();
        if unsafe { InitializeProcThreadAttributeList(pointer, 2, 0, &mut bytes) } == 0 {
            return Err(io::Error::last_os_error());
        }
        Ok(Self {
            pointer,
            _memory: memory,
        })
    }

    fn set(&self, attribute: u32, handles: &[HANDLE]) -> io::Result<()> {
        let result = unsafe {
            UpdateProcThreadAttribute(
                self.pointer,
                0,
                attribute as usize,
                handles.as_ptr().cast(),
                size_of_val(handles),
                null_mut(),
                null(),
            )
        };
        if result == 0 {
            return Err(io::Error::last_os_error());
        }
        Ok(())
    }
}

impl Drop for Attributes {
    fn drop(&mut self) {
        unsafe { DeleteProcThreadAttributeList(self.pointer) };
    }
}

fn inherit(file: &File) -> io::Result<OwnedHandle> {
    let current = unsafe { GetCurrentProcess() };
    let mut handle = null_mut();
    let result = unsafe {
        DuplicateHandle(
            current,
            file.as_raw_handle(),
            current,
            &mut handle,
            0,
            1,
            DUPLICATE_SAME_ACCESS,
        )
    };
    if result == 0 {
        return Err(io::Error::last_os_error());
    }
    Ok(unsafe { OwnedHandle::from_raw_handle(handle) })
}

pub(super) fn wide(value: &OsStr) -> io::Result<Vec<u16>> {
    let mut chars: Vec<_> = value.encode_wide().collect();
    if chars.contains(&0) {
        return Err(io::Error::new(io::ErrorKind::InvalidInput, "Embedded NUL"));
    }
    chars.push(0);
    Ok(chars)
}

fn command_line(command: &Command) -> io::Result<Vec<u16>> {
    let mut result = Vec::new();
    for argument in std::iter::once(command.get_program()).chain(command.get_args()) {
        if !result.is_empty() {
            result.push(b' ' as u16);
        }
        result.push(b'"' as u16);
        let mut slashes = 0;
        for ch in argument.encode_wide() {
            match ch {
                0 => return Err(io::Error::new(io::ErrorKind::InvalidInput, "Embedded NUL")),
                92 => slashes += 1,
                _ => {
                    let escapes = if ch == 34 { 2 * slashes + 1 } else { slashes };
                    result.extend(std::iter::repeat_n(92, escapes));
                    result.push(ch);
                    slashes = 0;
                }
            }
        }
        result.extend(std::iter::repeat_n(92, 2 * slashes));
        result.push(b'"' as u16);
    }
    result.push(0);
    Ok(result)
}

fn environment_block(command: &Command) -> io::Result<Vec<u16>> {
    let mut values = BTreeMap::new();
    for key in [
        "APPDATA",
        "CLAUDE_CONFIG_DIR",
        "COMSPEC",
        "DSH_HOME",
        "GEMINI_CLI_HOME",
        "LOCALAPPDATA",
        "NPM_CONFIG_PREFIX",
        "NPM_CONFIG_USERCONFIG",
        "PATH",
        "PROGRAMDATA",
        "PROGRAMFILES",
        "PROGRAMFILES(X86)",
        "SYSTEMDRIVE",
        "SYSTEMROOT",
        "TEMP",
        "TMP",
        "USERPROFILE",
        "WINDIR",
        "XDG_CONFIG_HOME",
    ] {
        if let Some(value) = env::var_os(key) {
            values.insert(key.to_owned(), value);
        }
    }
    for (key, value) in command.get_envs() {
        let key = key.to_string_lossy().to_ascii_uppercase();
        if let Some(value) = value {
            values.insert(key, value.to_os_string());
        } else {
            values.remove(&key);
        }
    }
    let mut block = Vec::new();
    for (key, value) in values {
        let mut entry = OsString::from(key);
        entry.push("=");
        entry.push(value);
        block.extend(wide(&entry)?);
    }
    if block.is_empty() {
        block.push(0);
    }
    block.push(0);
    Ok(block)
}
