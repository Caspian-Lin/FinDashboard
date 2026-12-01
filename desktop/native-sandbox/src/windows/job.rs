use crate::{Request, Usage};
use std::io;
use std::mem::size_of;
use std::os::windows::io::{AsRawHandle, OwnedHandle};
use std::ptr::{null, null_mut};
use std::time::{Duration, Instant};
use windows_sys::Win32::Foundation::{
    ERROR_NO_MORE_FILES, FILETIME, HANDLE, INVALID_HANDLE_VALUE, WAIT_OBJECT_0, WAIT_TIMEOUT,
};
use windows_sys::Win32::Storage::FileSystem::SYNCHRONIZE;
use windows_sys::Win32::System::Diagnostics::ToolHelp::{
    CreateToolhelp32Snapshot, Process32FirstW, Process32NextW, PROCESSENTRY32W, TH32CS_SNAPPROCESS,
};
use windows_sys::Win32::System::JobObjects::{
    CreateJobObjectW, JobObjectAssociateCompletionPortInformation,
    JobObjectBasicAccountingInformation, JobObjectCpuRateControlInformation,
    JobObjectExtendedLimitInformation, JobObjectLimitViolationInformation,
    JobObjectNotificationLimitInformation, QueryInformationJobObject, SetInformationJobObject,
    TerminateJobObject, JOBOBJECTINFOCLASS, JOBOBJECT_ASSOCIATE_COMPLETION_PORT,
    JOBOBJECT_BASIC_ACCOUNTING_INFORMATION, JOBOBJECT_CPU_RATE_CONTROL_INFORMATION,
    JOBOBJECT_CPU_RATE_CONTROL_INFORMATION_0, JOBOBJECT_EXTENDED_LIMIT_INFORMATION,
    JOBOBJECT_LIMIT_VIOLATION_INFORMATION, JOBOBJECT_NOTIFICATION_LIMIT_INFORMATION,
    JOB_OBJECT_CPU_RATE_CONTROL_ENABLE, JOB_OBJECT_CPU_RATE_CONTROL_HARD_CAP,
    JOB_OBJECT_LIMIT_ACTIVE_PROCESS, JOB_OBJECT_LIMIT_DIE_ON_UNHANDLED_EXCEPTION,
    JOB_OBJECT_LIMIT_JOB_MEMORY, JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
};
use windows_sys::Win32::System::SystemInformation::{GetSystemInfo, SYSTEM_INFO};
use windows_sys::Win32::System::SystemServices::{
    JOB_OBJECT_MSG_JOB_MEMORY_LIMIT, JOB_OBJECT_MSG_NOTIFICATION_LIMIT,
};
use windows_sys::Win32::System::Threading::{
    GetActiveProcessorCount, GetCurrentProcess, GetCurrentProcessId, GetExitCodeProcess,
    GetProcessTimes, OpenProcess, WaitForMultipleObjects, WaitForSingleObject,
    ALL_PROCESSOR_GROUPS, PROCESS_QUERY_LIMITED_INFORMATION,
};
use windows_sys::Win32::System::IO::{CreateIoCompletionPort, GetQueuedCompletionStatus};

use super::{checked, invalid, new_handle, operation};

pub(super) struct Job {
    handle: OwnedHandle,
    events: OwnedHandle,
}

pub(super) enum Completion {
    Exit(u32),
    Timeout,
    OutOfMemory,
}

impl Completion {
    pub(super) fn exit_code(&self) -> u32 {
        match self {
            Self::Exit(code) => *code,
            Self::Timeout => 124,
            Self::OutOfMemory => 137,
        }
    }
}

impl Job {
    pub(super) fn create(request: &Request) -> io::Result<Self> {
        let handle = new_handle(
            unsafe { CreateJobObjectW(null(), null()) },
            "create sandbox job",
        )?;
        let events = new_handle(
            unsafe { CreateIoCompletionPort(INVALID_HANDLE_VALUE, null_mut(), 0, 1) },
            "create sandbox job event queue",
        )?;
        let job = Self { handle, events };
        let mut limits = JOBOBJECT_EXTENDED_LIMIT_INFORMATION::default();
        limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            | JOB_OBJECT_LIMIT_DIE_ON_UNHANDLED_EXCEPTION
            | JOB_OBJECT_LIMIT_ACTIVE_PROCESS
            | JOB_OBJECT_LIMIT_JOB_MEMORY;
        limits.BasicLimitInformation.ActiveProcessLimit = request.pids_limit;
        limits.JobMemoryLimit = request.memory_mb * 1024 * 1024;
        job.set(JobObjectExtendedLimitInformation, &limits)?;

        let total_cpus = unsafe { GetActiveProcessorCount(ALL_PROCESSOR_GROUPS) };
        if total_cpus == 0 {
            return Err(invalid("Windows did not report the processor count"));
        }
        let cpu = (request.cpus / f64::from(total_cpus) * 10_000.0)
            .floor()
            .min(10_000.0);
        if cpu < 1.0 {
            return Err(invalid(
                "requested CPU limit is smaller than a Windows job CPU rate unit",
            ));
        }
        job.set(
            JobObjectCpuRateControlInformation,
            &JOBOBJECT_CPU_RATE_CONTROL_INFORMATION {
                ControlFlags: JOB_OBJECT_CPU_RATE_CONTROL_ENABLE
                    | JOB_OBJECT_CPU_RATE_CONTROL_HARD_CAP,
                Anonymous: JOBOBJECT_CPU_RATE_CONTROL_INFORMATION_0 {
                    CpuRate: cpu as u32,
                },
            },
        )?;
        job.set(
            JobObjectAssociateCompletionPortInformation,
            &JOBOBJECT_ASSOCIATE_COMPLETION_PORT {
                CompletionKey: CONTEXT_KEY as *mut _,
                CompletionPort: job.events.as_raw_handle(),
            },
        )?;
        // Notification limits provide a guaranteed notification on crossing
        // the threshold. The hard limit still denies any larger commitment.
        let mut system = SYSTEM_INFO::default();
        unsafe { GetSystemInfo(&mut system) };
        let notification = JOBOBJECT_NOTIFICATION_LIMIT_INFORMATION {
            JobMemoryLimit: (limits.JobMemoryLimit - system.dwPageSize as usize) as u64,
            LimitFlags: JOB_OBJECT_LIMIT_JOB_MEMORY,
            ..Default::default()
        };
        job.set(JobObjectNotificationLimitInformation, &notification)?;
        Ok(job)
    }

    pub(super) fn raw(&self) -> HANDLE {
        self.handle.as_raw_handle()
    }

    fn set<T>(&self, kind: JOBOBJECTINFOCLASS, value: &T) -> io::Result<()> {
        checked(
            unsafe {
                SetInformationJobObject(
                    self.raw(),
                    kind,
                    (value as *const T).cast(),
                    size_of::<T>() as u32,
                )
            },
            "configure sandbox job limits",
        )
    }

    pub(super) fn wait(
        &self,
        child: &OwnedHandle,
        parent: &OwnedHandle,
        started: Instant,
        timeout: Duration,
        stats: &mut CpuSamples,
    ) -> io::Result<Completion> {
        let handles = [parent.as_raw_handle(), child.as_raw_handle()];
        loop {
            if self.memory_event()? {
                return Ok(Completion::OutOfMemory);
            }
            if stats.last_at.elapsed() >= Duration::from_millis(250) {
                stats.record(cpu_time(&self.accounting()?));
            }
            let remaining = timeout.saturating_sub(started.elapsed());
            if remaining.is_zero() {
                return Ok(Completion::Timeout);
            }
            let slice = remaining.as_millis().clamp(1, 20) as u32;
            match unsafe {
                WaitForMultipleObjects(handles.len() as u32, handles.as_ptr(), 0, slice)
            } {
                WAIT_OBJECT_0 => return Err(invalid("sandbox caller exited")),
                WAIT_CHILD => {
                    if self.memory_event()? {
                        return Ok(Completion::OutOfMemory);
                    }
                    let mut code = 0;
                    checked(
                        unsafe { GetExitCodeProcess(child.as_raw_handle(), &mut code) },
                        "read sandbox child exit code",
                    )?;
                    return Ok(Completion::Exit(code));
                }
                WAIT_TIMEOUT => {}
                _ => {
                    return Err(operation(
                        "wait for sandbox child and caller",
                        io::Error::last_os_error(),
                    ))
                }
            }
        }
    }

    fn memory_event(&self) -> io::Result<bool> {
        // Bound draining per poll even under repeated process creation attempts.
        for _ in 0..64 {
            let mut message = 0;
            let mut context = 0;
            let mut overlapped = null_mut();
            let got_event = unsafe {
                GetQueuedCompletionStatus(
                    self.events.as_raw_handle(),
                    &mut message,
                    &mut context,
                    &mut overlapped,
                    0,
                )
            };
            if got_event == 0 {
                let error = io::Error::last_os_error();
                if error.raw_os_error() == Some(WAIT_TIMEOUT as i32) {
                    return Ok(false);
                }
                return Err(operation("read sandbox job event", error));
            }
            if context != CONTEXT_KEY {
                return Err(invalid("unexpected sandbox job event"));
            }
            if message == JOB_OBJECT_MSG_JOB_MEMORY_LIMIT {
                return Ok(true);
            }
            if message == JOB_OBJECT_MSG_NOTIFICATION_LIMIT {
                let mut violation = JOBOBJECT_LIMIT_VIOLATION_INFORMATION::default();
                self.query(JobObjectLimitViolationInformation, &mut violation)?;
                if violation.ViolationLimitFlags & JOB_OBJECT_LIMIT_JOB_MEMORY != 0 {
                    return Ok(true);
                }
            }
        }
        Ok(false)
    }

    pub(super) fn terminate(&self, exit_code: u32) -> io::Result<()> {
        checked(
            unsafe { TerminateJobObject(self.raw(), exit_code) },
            "terminate sandbox job",
        )
    }

    pub(super) fn usage(&self, elapsed: Duration, stats: &mut CpuSamples) -> io::Result<Usage> {
        let mut limits = JOBOBJECT_EXTENDED_LIMIT_INFORMATION::default();
        self.query(JobObjectExtendedLimitInformation, &mut limits)?;
        let accounting = self.accounting()?;
        let cpu_seconds = cpu_time(&accounting);
        stats.record(cpu_seconds);
        let max_mem_mb = limits.PeakJobMemoryUsed as f64 / (1024.0 * 1024.0);
        Ok(Usage {
            max_cpu_percent: stats.peak,
            max_mem_mb,
            stats_samples: stats.count,
            cpu_percent: 100.0 * cpu_seconds / elapsed.as_secs_f64().max(0.001),
            cpu_seconds,
            memory_used_mb: max_mem_mb,
            processes: accounting.TotalProcesses,
            stdout_truncated: false,
            stderr_truncated: false,
        })
    }

    fn accounting(&self) -> io::Result<JOBOBJECT_BASIC_ACCOUNTING_INFORMATION> {
        let mut accounting = JOBOBJECT_BASIC_ACCOUNTING_INFORMATION::default();
        self.query(JobObjectBasicAccountingInformation, &mut accounting)?;
        Ok(accounting)
    }

    fn query<T>(&self, kind: JOBOBJECTINFOCLASS, value: &mut T) -> io::Result<()> {
        checked(
            unsafe {
                QueryInformationJobObject(
                    self.raw(),
                    kind,
                    (value as *mut T).cast(),
                    size_of::<T>() as u32,
                    null_mut(),
                )
            },
            "query sandbox job accounting",
        )
    }
}

pub(super) struct CpuSamples {
    last_at: Instant,
    last_total: f64,
    peak: f64,
    count: u32,
}

impl CpuSamples {
    pub(super) fn new(started: Instant) -> Self {
        Self {
            last_at: started,
            last_total: 0.0,
            peak: 0.0,
            count: 0,
        }
    }

    fn record(&mut self, total: f64) {
        let now = Instant::now();
        let seconds = (now - self.last_at).as_secs_f64().max(0.001);
        self.peak = self
            .peak
            .max(100.0 * (total - self.last_total).max(0.0) / seconds);
        self.last_total = total;
        self.last_at = now;
        self.count += 1;
    }
}

fn cpu_time(accounting: &JOBOBJECT_BASIC_ACCOUNTING_INFORMATION) -> f64 {
    (accounting.TotalUserTime + accounting.TotalKernelTime) as f64 / 10_000_000.0
}

const CONTEXT_KEY: usize = 1;
const WAIT_CHILD: u32 = WAIT_OBJECT_0 + 1;

pub(super) fn caller() -> io::Result<OwnedHandle> {
    let process_id = unsafe { GetCurrentProcessId() };
    let snapshot = new_handle(
        unsafe { CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0) },
        "snapshot sandbox caller",
    )?;
    let mut row = PROCESSENTRY32W {
        dwSize: size_of::<PROCESSENTRY32W>() as u32,
        ..Default::default()
    };
    checked(
        unsafe { Process32FirstW(snapshot.as_raw_handle(), &mut row) },
        "find sandbox caller",
    )?;
    while row.th32ProcessID != process_id {
        if unsafe { Process32NextW(snapshot.as_raw_handle(), &mut row) } == 0 {
            let error = io::Error::last_os_error();
            return if error.raw_os_error() == Some(ERROR_NO_MORE_FILES as i32) {
                Err(invalid("Windows did not identify the sandbox caller"))
            } else {
                Err(operation("find sandbox caller", error))
            };
        }
    }
    let parent = new_handle(
        unsafe {
            OpenProcess(
                PROCESS_QUERY_LIMITED_INFORMATION | SYNCHRONIZE,
                0,
                row.th32ParentProcessID,
            )
        },
        "open sandbox caller",
    )?;
    if birth_time(parent.as_raw_handle())? > birth_time(unsafe { GetCurrentProcess() })?
        || unsafe { WaitForSingleObject(parent.as_raw_handle(), 0) } != WAIT_TIMEOUT
    {
        return Err(invalid("sandbox caller is unavailable"));
    }
    Ok(parent)
}

pub(super) fn birth_time(process: HANDLE) -> io::Result<u64> {
    let mut create = FILETIME::default();
    let mut exit = FILETIME::default();
    let mut kernel = FILETIME::default();
    let mut user = FILETIME::default();
    checked(
        unsafe { GetProcessTimes(process, &mut create, &mut exit, &mut kernel, &mut user) },
        "identify sandbox caller",
    )?;
    Ok((u64::from(create.dwHighDateTime) << 32) | u64::from(create.dwLowDateTime))
}
