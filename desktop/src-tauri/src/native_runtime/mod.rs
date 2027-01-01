mod integrity;
pub(crate) mod msix;
mod private_directory;
mod process;
mod profile_cleanup;
mod runtime_subset;

use std::{
    collections::{BTreeMap, BTreeSet},
    fs::{self, File},
    io::{self, BufRead, BufReader, Read, Seek, Write},
    mem::size_of,
    net::{Ipv4Addr, SocketAddr, TcpListener, TcpStream},
    os::windows::fs::MetadataExt,
    path::{Component, Path, PathBuf},
    process::Command,
    ptr::null_mut,
    thread,
    time::{Duration, Instant},
};

use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use windows_sys::Win32::{
    NetworkManagement::IpHelper::{
        GetExtendedTcpTable, MIB_TCPROW_OWNER_PID, TCP_TABLE_OWNER_PID_LISTENER,
    },
    Networking::WinSock::AF_INET,
    Security::Cryptography::{BCryptGenRandom, BCRYPT_USE_SYSTEM_PREFERRED_RNG},
};

use crate::operator::{
    self, Invocation, OperationResult, Progress, SourceRestart, StartupProgress, Status,
};

use self::process::{Job, Process};

const MANIFEST: &str = "native-runtime.json";
const BACKEND: &str = "windows-native";
const REPARSE_POINT: u32 = 0x400;
const PYTHON: &str = "runtime/python/python.exe";
const ENTRY: &str = "runtime/app/native_entrypoint.py";
const POSTGRES: &str = "runtime/postgres/bin/postgres.exe";
const INITDB: &str = "runtime/postgres/bin/initdb.exe";
const PG_CTL: &str = "runtime/postgres/bin/pg_ctl.exe";
const PG_ISREADY: &str = "runtime/postgres/bin/pg_isready.exe";
const SANDBOX_LAUNCHER: &str = "runtime/finboard-research-sandbox.exe";
const SANDBOX_RUNTIME: &str = "private/sandbox-runtime";
const CLIENT_BRIDGE: &str = "mcp-bridge.ps1";
const CLIENT_FILES: [&str; 5] = [
    "finboard.ps1",
    "desktop-host.ps1",
    "desktop-harnesses.ps1",
    "installer-clients.ps1",
    CLIENT_BRIDGE,
];

type HostResult<T> = Result<T, String>;

#[derive(Deserialize, Serialize)]
struct Manifest {
    schema_version: u32,
    backend: String,
    channel: Channel,
    version: String,
    source_revision: String,
    files: BTreeMap<String, String>,
}

#[derive(Clone, Copy, Deserialize, Serialize)]
#[serde(rename_all = "lowercase")]
enum Channel {
    Release,
    Preview,
}

impl Channel {
    fn directory(self) -> &'static str {
        match self {
            Self::Release => "ResearchDesktop",
            Self::Preview => "ResearchDesktopPreview",
        }
    }

    fn port(self) -> u16 {
        match self {
            Self::Release => 8276,
            Self::Preview => 8376,
        }
    }
}

#[derive(Clone, Copy, Deserialize, Serialize, PartialEq, Eq)]
#[serde(rename_all = "lowercase")]
enum Phase {
    Ready,
    Retained,
    Purging,
}

impl Phase {
    fn label(self) -> &'static str {
        match self {
            Self::Ready => "ready",
            Self::Retained => "retained",
            Self::Purging => "purging",
        }
    }
}

#[derive(Clone, Copy, Deserialize)]
struct SavedState {
    schema_version: u32,
    port: u16,
    phase: Phase,
}

struct Services {
    job: Job,
    postgres: Process,
    postgres_control: PathBuf,
    gateway: Process,
    worker: Process,
    port: u16,
    database: String,
}

impl Services {
    fn running(&self) -> bool {
        [&self.postgres, &self.gateway, &self.worker]
            .into_iter()
            .all(|process| matches!(process.wait(Duration::ZERO), Ok(None)))
            && owns_listener(self.gateway.id, self.port)
            && health(self.port)
    }
}

pub(crate) struct NativeRuntime {
    edition: PathBuf,
    root: PathBuf,
    manifest: Manifest,
    services: Option<Services>,
    verified_files: BTreeMap<String, FileStamp>,
    sandbox_recovery_pending: bool,
}

impl NativeRuntime {
    pub(crate) fn discover(edition: &Path, local_data: &Path) -> HostResult<Self> {
        let manifest = load_manifest(edition)?;
        let parent = dunce::simplified(local_data).join("FinDashboard");
        let root = parent.join(manifest.channel.directory());
        profile_cleanup::recover_pending(&root)
            .map_err(|_| "desktop_native_cleanup_pending".to_owned())?;
        ensure_directory(&parent)
            .and_then(|_| ensure_directory(&root))
            .and_then(|_| ensure_directory(&root.join("WebView2")))
            .map_err(|_| "desktop_native_state_unavailable".to_owned())?;
        Ok(Self {
            // Tauri canonicalizes the executable path. PostgreSQL's Windows
            // tools rewrite verbatim DOS paths into invalid //?/ paths when
            // finding and launching their sibling executables.
            edition: dunce::simplified(edition).to_path_buf(),
            root,
            manifest,
            services: None,
            verified_files: BTreeMap::new(),
            sandbox_recovery_pending: false,
        })
    }

    pub(crate) fn root(&self) -> &Path {
        &self.root
    }

    fn state_directory(&self) -> PathBuf {
        self.root.join("state")
    }

    fn load(&self) -> HostResult<Option<SavedState>> {
        load_saved_state(&self.state_directory())
    }

    fn save(&self, port: u16, phase: Phase) -> HostResult<()> {
        let state = serde_json::json!({
            "schema_version": 1,
            "port": port,
            "phase": phase,
            "runtime": {
                "backend": BACKEND,
                "channel": self.manifest.channel,
                "version": self.manifest.version,
                "source_revision": self.manifest.source_revision,
            },
        });
        let dir = self.state_directory();
        let staging = dir.join("state.json.part");
        let bytes = serde_json::to_vec(&state).map_err(|_| "desktop_native_state_write_failed")?;
        write_atomic(&staging, &dir.join("state.json"), &bytes)
            .map_err(|_| "desktop_native_state_write_failed".into())
    }

    pub(crate) fn execute(
        &mut self,
        invocation: &Invocation,
        emit: impl Fn(Progress) + Sync,
    ) -> HostResult<OperationResult> {
        let started = Instant::now();
        let mut reply = empty_reply();
        let result = match invocation {
            Invocation::Status => Ok(()),
            Invocation::Install(port) => self.start(*port, &emit),
            Invocation::Stop => self.stop(),
            Invocation::UninstallPreserve => self.uninstall(false, &emit),
            Invocation::UninstallPurge => self.uninstall(true, &emit),
            _ => self.client_operation(invocation, &mut reply, &emit),
        };
        if let Err(code) = &result {
            noteline(&emit, "stderr", code);
        }
        if result.is_err() {
            reply.exit_code = 1;
        }
        reply.elapsed_seconds = started.elapsed().as_secs_f64();
        let mut status = self.status()?;
        if !matches!(invocation, Invocation::UninstallPurge)
            && !(result.is_ok() && matches!(invocation, Invocation::UninstallPreserve))
        {
            if let Ok(inventory) = self.client_capture(&Invocation::Status) {
                if inventory.exit_code == 0 {
                    if let Some(local) = json_line::<Status>(&inventory.stdout) {
                        status.clients = local.clients;
                        status.generic_clients = local.generic_clients;
                        status.installed_harnesses = local.installed_harnesses;
                        status.manual_configured = local.manual_configured;
                        status.dsh_profiles = local.dsh_profiles;
                        status.workspace_default = local.workspace_default;
                        status.workspace_root = local.workspace_root;
                    }
                }
            }
        }
        reply.status = Some(status);
        Ok(reply)
    }

    fn status(&self) -> HostResult<Status> {
        let state = self.load()?;
        Ok(Status {
            runtime: Some(BACKEND.into()),
            installed: state.is_some_and(|state| state.phase == Phase::Ready),
            has_instance: state.is_some()
                || self.state_directory().exists()
                || self.root.join("WebView2").is_dir()
                || self.root.join("sandbox-profiles").is_dir(),
            phase: state.map_or("absent", |state| state.phase.label()).into(),
            running: self.services.as_ref().is_some_and(Services::running),
            port: state.map_or(self.manifest.channel.port(), |state| state.port),
            project: Some(self.root.to_string_lossy().into_owned()),
            repair: self
                .sandbox_recovery_pending
                .then(|| "desktop_native_sandbox_cleanup_pending".into()),
            ..Status::default()
        })
    }

    pub(crate) fn active_job_count(&self) -> io::Result<usize> {
        let Some(services) = &self.services else {
            return Ok(0);
        };
        if !owns_listener(services.gateway.id, services.port) {
            return Err(io::Error::other("research gateway unavailable"));
        }
        let stream = local_gateway_request(
            services.port,
            "/api/jobs?limit=1&archived=all&status=queued&status=running&status=cancel_requested&status=retry_waiting",
        )?;
        parse_active_job_count(BufReader::new(stream.take(8192)))
    }

    fn start(&mut self, port: u16, emit: &impl Fn(Progress)) -> HostResult<()> {
        self.start_with_integrity_policy(port, emit, integrity::is_protected_install(&self.edition))
    }

    fn start_with_integrity_policy(
        &mut self,
        port: u16,
        emit: &impl Fn(Progress),
        protected_install: bool,
    ) -> HostResult<()> {
        let _cleanup = profile_cleanup::cleanup_lock(&self.root)
            .map_err(|_| "desktop_native_cleanup_pending".to_owned())?;
        let previous = self.load()?;
        if previous.is_some_and(|state| state.phase == Phase::Purging) {
            return Err("desktop_native_cleanup_pending".into());
        }
        let running_port = self.services.as_ref().map(|services| services.port);
        if let Some(services) = &self.services {
            if services.port == port && services.running() {
                return Ok(());
            }
        }
        if running_port != Some(port) && loopback_listener(port).is_err() {
            return Err("desktop_port_in_use".into());
        }
        startup(emit, StartupProgress::Verifying);
        if protected_install {
            noteline(
                emit,
                "stdout",
                "Verifying the installed Windows runtime entry points...",
            );
            verify_installed_entry_points(&self.edition, &self.manifest)?;
        } else {
            noteline(emit, "stdout", "Verifying the Windows runtime files...");
            self.verified_files =
                verify_payload(&self.edition, &self.manifest, &self.verified_files)?;
        }
        self.refresh_client_bridge()?;
        self.stop()?;
        let sandbox_root = self.prepare_sandbox_root()?;
        self.sandbox_recovery_pending =
            match self.reclaim_sandbox_profiles(false, Some(&sandbox_root)) {
                Ok(()) => false,
                Err(code) => {
                    noteline(emit, "stderr", &code);
                    true
                }
            };
        match self.start_services(port, &sandbox_root, emit) {
            Ok(services) => {
                self.save(port, Phase::Ready)?;
                self.services = Some(services);
                startup(emit, StartupProgress::Checking);
                noteline(emit, "stdout", "FinDashboard Research is ready.");
                Ok(())
            }
            Err(code) => {
                if let Some(old_port) = running_port.filter(|old_port| *old_port != port) {
                    startup(emit, StartupProgress::Restoring);
                    if let Ok(services) = self.start_services(old_port, &sandbox_root, emit) {
                        self.services = Some(services);
                    }
                }
                Err(code)
            }
        }
    }

    fn refresh_client_bridge(&self) -> HostResult<()> {
        let state = self.state_directory();
        let bridge = state.join(CLIENT_BRIDGE);
        match regular_file(&bridge) {
            Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(()),
            Err(_) => return Err("desktop_native_client_bridge_unavailable".into()),
            Ok(()) => {}
        }
        verify_file(&self.edition, &self.manifest, CLIENT_BRIDGE)?;
        let installed = fs::read(self.edition.join(CLIENT_BRIDGE))
            .map_err(|_| "desktop_native_client_bridge_unavailable")?;
        let existing = fs::read(&bridge).map_err(|_| "desktop_native_client_bridge_unavailable")?;
        if existing != installed {
            write_atomic(&state.join("mcp-bridge.ps1.part"), &bridge, &installed)
                .map_err(|_| "desktop_native_client_bridge_unavailable")?;
        }
        Ok(())
    }

    fn prepare_sandbox_root(&self) -> HostResult<PathBuf> {
        if msix::package_full_name().is_none()
            || !self.manifest.files.contains_key(SANDBOX_LAUNCHER)
        {
            return Ok(self.edition.clone());
        }
        let state = self.state_directory();
        private_directory::create(&state).map_err(|_| "desktop_native_state_permissions")?;
        ensure_directory(&state.join("private")).map_err(|_| "desktop_native_state_unavailable")?;
        let root = state.join(SANDBOX_RUNTIME);
        runtime_subset::sandbox_launcher(&self.edition, &root, &self.manifest)?;
        Ok(root)
    }

    fn start_services(
        &self,
        port: u16,
        sandbox_root: &Path,
        emit: &impl Fn(Progress),
    ) -> HostResult<Services> {
        drop(loopback_listener(port).map_err(|_| "desktop_port_in_use")?);
        let state = self.state_directory();
        let private = state.join("private");
        let logs = state.join("logs");
        private_directory::create(&state).map_err(|_| "desktop_native_state_permissions")?;
        for dir in [&private, &logs] {
            ensure_directory(dir).map_err(|_| "desktop_native_state_unavailable")?;
        }
        let pgdata = state.join("postgres-data");
        let password = database_password(&private.join("postgres-password"), pgdata.exists())?;
        let log = logs.join("runtime.log");
        if log.exists() {
            regular_file(&log).map_err(|_| "desktop_native_state_unavailable")?;
            File::create(&log).map_err(|_| "desktop_native_state_unavailable")?;
        }
        let job = Job::new().map_err(|_| "desktop_native_job_unavailable")?;
        let msix = msix::package_full_name().is_some();
        let postgres = if msix {
            // PostgreSQL relaunches itself with a restricted Windows token.
            // Keep that process and its helpers out of the MSIX package directory.
            let staged = private.join("postgres-runtime");
            runtime_subset::postgres(&self.edition, &staged, &self.manifest, emit)?;
            staged
        } else {
            self.edition.join("runtime/postgres")
        };
        let postgres_bin = postgres.join("bin");
        let postgres_control = postgres_bin.join("pg_ctl.exe");
        if pgdata.exists() {
            check_directory(&pgdata).map_err(|_| "desktop_native_database_unavailable")?;
            let pgversion = fs::read_to_string(pgdata.join("PG_VERSION"))
                .map_err(|_| "desktop_native_database_unavailable")?;
            if pgversion.trim() != "16" {
                return Err("desktop_native_database_major_version".into());
            }
        } else {
            startup(emit, StartupProgress::Initializing);
            noteline(
                emit,
                "stdout",
                "Initializing the private PostgreSQL database...",
            );
            let staging = state.join("postgres-initializing");
            remove_directory_if_present(&staging)?;
            let mut init = Command::new(postgres_bin.join("initdb.exe"));
            init.args(["-D"])
                .arg(&staging)
                .args([
                    "--username=finboard",
                    "--auth=scram-sha-256",
                    "--encoding=UTF8",
                    "--no-locale",
                    "--pwfile",
                ])
                .arg(private.join("postgres-password"))
                .current_dir(&state);
            run_stage(
                &job,
                &init,
                &log,
                "desktop_native_database_init_failed",
                120,
            )?;
            fs::rename(staging, &pgdata).map_err(|_| "desktop_native_database_init_failed")?;
        }

        startup(emit, StartupProgress::Database);
        let pg_port = loopback_listener(0)
            .and_then(|listener| listener.local_addr())
            .map_err(|_| "desktop_native_database_port_unavailable")?
            .port();
        if pg_port == port {
            return Err("desktop_native_database_port_unavailable".into());
        }
        let pg_failure = "desktop_native_database_start_failed";
        // pg_ctl starts the server with PostgreSQL's restricted Windows token,
        // including when the manager itself was launched as an administrator.
        // Its Windows launcher inherits stdout and stderr. Passing -l would
        // have cmd.exe reopen the log while pg_ctl already holds it open.
        let mut pg = Command::new(&postgres_control);
        pg.args(["start", "-D"])
            .arg(&pgdata)
            .args([
                "-w",
                "-t",
                "45",
                "-o",
                &format!("-h 127.0.0.1 -p {pg_port}"),
            ])
            .current_dir(&state);
        run_stage(&job, &pg, &log, pg_failure, 50)?;
        let pid_file = pgdata.join("postmaster.pid");
        regular_file(&pid_file).map_err(|_| pg_failure)?;
        let mut identity = Vec::new();
        File::open(pid_file)
            .and_then(|file| file.take(32).read_to_end(&mut identity))
            .map_err(|_| pg_failure)?;
        let pid = identity
            .split(|byte| *byte == b'\n')
            .next()
            .and_then(|line| std::str::from_utf8(line).ok())
            .and_then(|line| line.trim_end_matches('\r').parse::<u32>().ok())
            .filter(|pid| *pid > 0)
            .ok_or(pg_failure)?;
        let pg_process = job.member_process(pid).map_err(|_| pg_failure)?;
        let mut pg_ready = Command::new(postgres_bin.join("pg_isready.exe"));
        pg_ready
            .args(["-h", "127.0.0.1", "-p", &pg_port.to_string(), "-t", "1"])
            .current_dir(&state);
        await_ready(
            &pg_process,
            5,
            || {
                owns_listener(pg_process.id, pg_port)
                    && run_stage(&job, &pg_ready, &log, pg_failure, 2).is_ok()
            },
            pg_failure,
        )?;
        let database =
            format!("postgresql+psycopg://finboard:{password}@127.0.0.1:{pg_port}/postgres");
        let gateway_log = logs.join("gateway.log");
        if gateway_log.exists() {
            regular_file(&gateway_log).map_err(|_| "desktop_native_state_unavailable")?;
            fs::remove_file(&gateway_log).map_err(|_| "desktop_native_state_unavailable")?;
        }
        File::create_new(&gateway_log).map_err(|_| "desktop_native_state_unavailable")?;
        let service_runtime = if msix {
            noteline(emit, "stdout", "Preparing the research service runtime...");
            record_startup_stage(&log, "service_runtime_copy");
            let staged = private.join("service-runtime");
            runtime_subset::service_runtime(&self.edition, &staged, &self.manifest, emit)?;
            staged
        } else {
            self.edition.join("runtime")
        };
        let sandbox_python = if msix && self.manifest.files.contains_key(SANDBOX_LAUNCHER) {
            noteline(emit, "stdout", "Preparing the research sandbox runtime...");
            record_startup_stage(&log, "sandbox_python_copy");
            Some(runtime_subset::sandbox_python(
                &self.edition,
                &state.join("sandbox-python"),
                &self.manifest,
                emit,
            )?)
        } else {
            None
        };
        startup(emit, StartupProgress::Migration);
        noteline(emit, "stdout", "Applying database migrations...");
        record_startup_stage(&log, "gateway_spawn");
        let gateway = job
            .spawn(
                &self.python(
                    &service_runtime,
                    "migrate-gateway",
                    &database,
                    port,
                    sandbox_root,
                    sandbox_python.as_deref(),
                ),
                &gateway_log,
            )
            .map_err(|_| "desktop_native_migration_failed")?;
        record_startup_stage(&log, "gateway_spawned");
        await_migrating_gateway(&gateway, port, &gateway_log, emit)?;
        startup(emit, StartupProgress::Worker);
        let worker = job
            .spawn(
                &self.python(
                    &service_runtime,
                    "worker",
                    &database,
                    port,
                    sandbox_root,
                    sandbox_python.as_deref(),
                ),
                &log,
            )
            .map_err(|_| "desktop_native_worker_start_failed")?;
        if !matches!(worker.wait(Duration::from_millis(300)), Ok(None)) {
            return Err("desktop_native_worker_start_failed".into());
        }
        Ok(Services {
            job,
            postgres: pg_process,
            postgres_control,
            gateway,
            worker,
            port,
            database,
        })
    }

    fn python(
        &self,
        service_runtime: &Path,
        mode: &str,
        database: &str,
        port: u16,
        sandbox_root: &Path,
        sandbox_python: Option<&Path>,
    ) -> Command {
        let mut command = Command::new(service_runtime.join("python/python.exe"));
        let sandbox_enabled =
            self.manifest.files.contains_key(SANDBOX_LAUNCHER) && !self.sandbox_recovery_pending;
        command
            .env_remove("FINBOARD_RESEARCH_SANDBOX_NATIVE_PYTHON")
            .args(["-I", "-B", "-u"])
            .arg(service_runtime.join("app/native_entrypoint.py"))
            .arg(mode)
            .current_dir(self.state_directory())
            .env("FINBOARD_RESEARCH_STATE_DIR", self.state_directory())
            .env("FINBOARD_RESEARCH_INSTALLED_EDITION", &self.edition)
            .env("FINBOARD_PORT", port.to_string())
            .env("FINBOARD_DB_URL", database)
            .env("FINBOARD_RESEARCH_SANDBOX_DRIVER", "win_native")
            .env("FINBOARD_RESEARCH_SANDBOX_NATIVE_ROOT", sandbox_root)
            .env(
                "FINBOARD_RESEARCH_SANDBOX_NATIVE_PROFILE_LEDGER",
                self.root.join("sandbox-profiles"),
            )
            .env(
                "FINBOARD_RESEARCH_SANDBOX_ENABLED",
                if sandbox_enabled { "true" } else { "false" },
            );
        if let Some(python) = sandbox_python {
            command.env("FINBOARD_RESEARCH_SANDBOX_NATIVE_PYTHON", python);
        }
        command
    }

    pub(crate) fn stop(&mut self) -> HostResult<()> {
        let Some(services) = self.services.take() else {
            return Ok(());
        };
        let state = self.state_directory();
        if matches!(services.postgres.wait(Duration::ZERO), Ok(None)) {
            let mut stop = Command::new(&services.postgres_control);
            stop.args(["stop", "-D"])
                .arg(state.join("postgres-data"))
                .args(["-m", "fast", "-w", "-t", "20"])
                .current_dir(&state);
            if let Ok(control) = services.job.spawn(&stop, &state.join("logs/runtime.log")) {
                let _ = control.wait(Duration::from_secs(22));
            }
        }
        services
            .job
            .terminate()
            .map_err(|_| "desktop_native_stop_failed".into())
    }

    fn uninstall(&mut self, purge: bool, emit: &impl Fn(Progress)) -> HostResult<()> {
        let saved = self.load()?;
        let port = saved.map_or(self.manifest.channel.port(), |state| state.port);
        if purge {
            if self.state_directory().exists() {
                self.save(port, Phase::Purging)?;
            }
            self.client_operation(&Invocation::UninstallPurge, &mut empty_reply(), emit)?;
            self.stop()?;
            self.reclaim_sandbox_profiles(true, None)?;
            remove_directory_if_present(&self.state_directory())?;
            profile_cleanup::schedule(&self.root, self.manifest.channel)
                .map_err(|_| "desktop_native_cleanup_pending".to_owned())?;
        } else {
            self.client_operation(&Invocation::UninstallPreserve, &mut empty_reply(), emit)?;
            self.stop()?;
            if msix::package_full_name().is_some() {
                remove_directory_if_present(&self.state_directory().join("sandbox-python"))?;
                remove_directory_if_present(&self.state_directory().join(SANDBOX_RUNTIME))?;
                remove_directory_if_present(
                    &self.state_directory().join("private/postgres-runtime"),
                )?;
                remove_directory_if_present(
                    &self.state_directory().join("private/service-python"),
                )?;
                remove_directory_if_present(
                    &self.state_directory().join("private/service-runtime"),
                )?;
            }
            if saved.is_some() {
                self.save(port, Phase::Retained)?;
            }
        }
        Ok(())
    }

    fn reclaim_sandbox_profiles(
        &self,
        uninstalling: bool,
        sandbox_root: Option<&Path>,
    ) -> HostResult<()> {
        let ledger = self.root.join("sandbox-profiles");
        match check_directory(&ledger) {
            Ok(()) => {}
            Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(()),
            Err(_) => return Err("desktop_native_sandbox_cleanup_pending".into()),
        }
        if fs::read_dir(&ledger)
            .map_err(|_| "desktop_native_sandbox_cleanup_pending")?
            .next()
            .is_none()
        {
            return finish_ledger_cleanup(&ledger, uninstalling);
        }
        let prepared;
        let sandbox_root = match sandbox_root {
            Some(root) => root,
            None => {
                prepared = self
                    .prepare_sandbox_root()
                    .map_err(|_| "desktop_native_sandbox_cleanup_pending")?;
                &prepared
            }
        };
        verify_file(sandbox_root, &self.manifest, SANDBOX_LAUNCHER)
            .map_err(|_| "desktop_native_sandbox_cleanup_pending")?;
        let mut launcher = Command::new(sandbox_root.join(SANDBOX_LAUNCHER));
        launcher.arg("--reclaim-profiles").current_dir(&self.root);
        let request = serde_json::to_vec(&serde_json::json!({"profile_ledger": ledger}))
            .map_err(|_| "desktop_native_sandbox_cleanup_pending")?;
        let result = Job::capture(&launcher, &request, Duration::from_secs(30))
            .map_err(|_| "desktop_native_sandbox_cleanup_pending")?;
        #[derive(Deserialize)]
        struct ReclaimReport {
            active: u32,
        }
        if result.exit_code != 0
            || !json_line::<ReclaimReport>(&result.stdout).is_some_and(|report| report.active == 0)
        {
            return Err("desktop_native_sandbox_cleanup_pending".into());
        }
        finish_ledger_cleanup(&ledger, uninstalling)
    }

    fn client_capture(&self, invocation: &Invocation) -> HostResult<process::Capture> {
        let state = self.state_directory();
        let msix = msix::package_full_name().is_some();
        if msix || matches!(invocation, Invocation::WorkspaceSave(_)) {
            private_directory::create(&state)
                .map_err(|_| "desktop_native_state_permissions")?;
        }
        for file in CLIENT_FILES {
            verify_file(&self.edition, &self.manifest, file)?;
        }
        let mut command = Command::new(operator::powershell()?);
        let script = self.edition.join("finboard.ps1");
        command
            .args([
                "-NoLogo",
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
            ])
            .arg(dunce::simplified(&script))
            .args(invocation.args())
            .current_dir(&self.edition)
            .env_remove("FINBOARD_DB_URL")
            .env_remove("FINBOARD_RESEARCH_INSTALLED_EDITION")
            .env("FINBOARD_DESKTOP_NATIVE_STATE", &state)
            .env("FINBOARD_RESEARCH_STATE_DIR", &state);
        if msix {
            let private = state.join("private");
            ensure_directory(&private).map_err(|_| "desktop_native_state_unavailable")?;
            runtime_subset::ensure_client_python(
                &self.edition,
                &private.join("service-runtime"),
                &self.manifest,
            )?;
            command.env("FINBOARD_RESEARCH_INSTALLED_EDITION", &self.edition);
        }
        if let Some(services) = self.services.as_ref().filter(|services| services.running()) {
            command
                .env("FINBOARD_DB_URL", &services.database)
                .env("FINBOARD_PORT", services.port.to_string());
        }
        let input = if let Invocation::SourceConfigure(secret) = invocation {
            secret.as_bytes()
        } else {
            &[]
        };
        let seconds = match invocation {
            Invocation::Status => 20,
            Invocation::SourceStatus | Invocation::SourceConfigure(_) => 190,
            _ => 120,
        };
        Job::capture(&command, input, Duration::from_secs(seconds))
            .map_err(|_| "desktop_native_client_operation_failed".into())
    }

    fn client_operation(
        &mut self,
        invocation: &Invocation,
        reply: &mut OperationResult,
        emit: &impl Fn(Progress),
    ) -> HostResult<()> {
        let result = self.client_capture(invocation)?;
        match invocation {
            Invocation::SourceConfigure(_) | Invocation::SourceStatus => {
                let mut source = json_line::<operator::SourceDiagnostic>(&result.stdout)
                    .ok_or("desktop_native_source_result_missing")?;
                if source.saved {
                    let port = self.services.as_ref().map(|services| services.port);
                    source.restart = if let Some(port) = port {
                        if self.stop().and_then(|_| self.start(port, emit)).is_ok() {
                            SourceRestart::Ready
                        } else {
                            SourceRestart::Failed
                        }
                    } else {
                        SourceRestart::Failed
                    };
                }
                reply.source = Some(source);
            }
            Invocation::ClientConfig(_) => {
                #[derive(Deserialize)]
                struct Receipt {
                    connection: operator::Connection,
                }
                reply.connection =
                    json_line::<Receipt>(&result.stdout).map(|receipt| receipt.connection);
            }
            Invocation::WorkspaceOpen | Invocation::ClientWorkspace(..) => {
                #[derive(Deserialize)]
                struct Receipt {
                    workspace: String,
                }
                reply.workspace =
                    json_line::<Receipt>(&result.stdout).map(|receipt| receipt.workspace);
                if result.exit_code == 0
                    && matches!(
                        invocation,
                        Invocation::WorkspaceOpen | Invocation::ClientWorkspace(_, true)
                    )
                {
                    let path = reply
                        .workspace
                        .as_ref()
                        .filter(|path| Path::new(path).is_absolute())
                        .ok_or("desktop_native_workspace_unavailable")?;
                    let windows = std::env::var_os("SystemRoot")
                        .ok_or("desktop_native_workspace_unavailable")?;
                    Command::new(Path::new(&windows).join("explorer.exe"))
                        .arg(path)
                        .spawn()
                        .map_err(|_| "desktop_native_workspace_unavailable")?;
                }
            }
            _ => {}
        }
        if result.exit_code != 0 {
            // PowerShell's native wrapper exposes only typed desktop diagnostics. Ignore traceback text.
            for line in String::from_utf8_lossy(&result.stderr)
                .lines()
                .filter(|line| line.starts_with("desktop_"))
                .take(5)
            {
                noteline(emit, "stderr", &operator::safe_line(line));
            }
            return Err("desktop_native_client_operation_failed".into());
        }
        Ok(())
    }
}

pub(crate) use profile_cleanup::{run_if_requested, schedule_preserved_package_removal};

fn finish_ledger_cleanup(ledger: &Path, uninstalling: bool) -> HostResult<()> {
    if uninstalling {
        // A launcher outside the retiring service job may publish after the reclaim scan.
        // The filesystem must verify the directory is still empty at deletion time.
        fs::remove_dir(ledger).map_err(|_| "desktop_native_sandbox_cleanup_pending")?;
    }
    Ok(())
}

pub(crate) fn verify_if_requested() -> Option<i32> {
    let mut args = std::env::args_os().skip(1);
    if args.next().as_deref() != Some(std::ffi::OsStr::new("--finboard-verify-native-runtime")) {
        return None;
    }
    let result = (|| -> HostResult<usize> {
        if args.next().is_some() {
            return Err("desktop_native_invalid_verification_arguments".into());
        }
        let program = std::env::current_exe().map_err(|_| "desktop_native_edition_unavailable")?;
        let edition = program
            .parent()
            .ok_or("desktop_native_edition_unavailable")?
            .join("edition");
        let manifest = load_manifest(&edition)?;
        verify_payload(&edition, &manifest, &BTreeMap::new())?;
        Ok(manifest.files.len())
    })();
    Some(match result {
        Ok(files) => {
            println!(r#"{{"status":"ok","files":{files}}}"#);
            0
        }
        Err(error) => {
            eprintln!("{error}");
            1
        }
    })
}

fn load_manifest(edition: &Path) -> HostResult<Manifest> {
    let manifest_path = edition.join(MANIFEST);
    match fs::symlink_metadata(&manifest_path) {
        Err(error) if error.kind() == io::ErrorKind::NotFound => {
            return Err("desktop_native_manifest_missing".into());
        }
        Err(_) => return Err("desktop_native_manifest_unreadable".into()),
        Ok(metadata) if metadata.is_file() && !is_reparse(&metadata) => {}
        Ok(_) => return Err("desktop_native_manifest_invalid".into()),
    }
    check_directory(edition).map_err(|_| "desktop_native_manifest_invalid")?;
    let manifest: Manifest =
        read_json(&manifest_path).map_err(|_| "desktop_native_manifest_invalid")?;
    if manifest.schema_version != 1 || manifest.backend != BACKEND {
        return Err("desktop_native_manifest_invalid".into());
    }
    Ok(manifest)
}

fn verify_installed_entry_points(edition: &Path, manifest: &Manifest) -> HostResult<()> {
    for entry in [
        PYTHON,
        ENTRY,
        POSTGRES,
        INITDB,
        PG_CTL,
        PG_ISREADY,
        "runtime/alembic.ini",
        "runtime/git/cmd/git.exe",
        "starter.zip",
    ] {
        verify_file(edition, manifest, entry)?;
    }
    let git_runtime = [
        "runtime/git/ucrt64/bin/git.exe",
        "runtime/git/mingw64/bin/git.exe",
    ]
    .into_iter()
    .find(|entry| manifest.files.contains_key(*entry))
    .ok_or("desktop_native_manifest_incomplete: bundled Git executable")?;
    verify_file(edition, manifest, git_runtime)?;
    for entry in manifest.files.keys().filter(|name| {
        *name == SANDBOX_LAUNCHER
            || (name.ends_with(".dll")
                && (name
                    .strip_prefix("runtime/python/")
                    .is_some_and(|relative| !relative.contains('/'))
                    || name.starts_with("runtime/postgres/bin/")))
    }) {
        verify_file(edition, manifest, entry)?;
    }
    Ok(())
}

fn empty_reply() -> OperationResult {
    OperationResult {
        exit_code: 0,
        elapsed_seconds: 0.0,
        command: String::new(),
        status: None,
        source: None,
        connection: None,
        workspace: None,
    }
}

fn json_line<T: for<'a> Deserialize<'a>>(bytes: &[u8]) -> Option<T> {
    String::from_utf8_lossy(bytes)
        .lines()
        .rev()
        .find_map(|line| serde_json::from_str(line.trim().trim_start_matches('\u{feff}')).ok())
}

#[derive(Clone, Copy, PartialEq, Eq)]
struct FileStamp {
    bytes: u64,
    created: u64,
    modified: u64,
    attributes: u32,
}

impl FileStamp {
    fn from(info: &fs::Metadata) -> Self {
        Self {
            bytes: info.file_size(),
            created: info.creation_time(),
            modified: info.last_write_time(),
            attributes: info.file_attributes(),
        }
    }
}

fn verify_payload(
    edition: &Path,
    manifest: &Manifest,
    previous: &BTreeMap<String, FileStamp>,
) -> HostResult<BTreeMap<String, FileStamp>> {
    for required in [
        PYTHON,
        ENTRY,
        POSTGRES,
        INITDB,
        PG_CTL,
        PG_ISREADY,
        "starter.zip",
    ] {
        if !manifest.files.contains_key(required) {
            return Err("desktop_native_manifest_incomplete".into());
        }
    }
    let mut paths = BTreeSet::new();
    let mut directories = BTreeSet::new();
    let mut verified = BTreeMap::new();
    let mut pending = Vec::new();
    check_directory(edition).map_err(|_| "desktop_native_payload_missing")?;
    for (name, expected) in &manifest.files {
        if !paths.insert(name.to_lowercase()) {
            return Err("desktop_native_manifest_path_invalid".into());
        }
        let (path, stamp) = locate_file(edition, name, &mut directories)?;
        if previous.get(name) != Some(&stamp) {
            pending.push((path, expected.as_str(), stamp));
        }
        verified.insert(name.clone(), stamp);
    }
    let workers = thread::available_parallelism()
        .map_or(1, usize::from)
        .min(8);
    thread::scope(|scope| -> HostResult<()> {
        let mut checks = Vec::new();
        for batch in pending.chunks(pending.len().div_ceil(workers).max(1)) {
            checks.push(scope.spawn(move || {
                let mut buffer = [0; 64 * 1024];
                for (file, expected, stamp) in batch {
                    verify_hash(file, expected, *stamp, &mut buffer)?;
                }
                Ok::<_, String>(())
            }));
        }
        for check in checks {
            check
                .join()
                .map_err(|_| "desktop_native_payload_unreadable")??;
        }
        Ok(())
    })?;
    Ok(verified)
}

fn verify_file(edition: &Path, manifest: &Manifest, name: &str) -> HostResult<()> {
    let expected = manifest
        .files
        .get(name)
        .ok_or("desktop_native_manifest_incomplete")?;
    let (path, stamp) = locate_file(edition, name, &mut BTreeSet::new())?;
    verify_hash(&path, expected, stamp, &mut [0; 64 * 1024])
}

fn locate_file(
    edition: &Path,
    name: &str,
    directories: &mut BTreeSet<PathBuf>,
) -> HostResult<(PathBuf, FileStamp)> {
    let relative = Path::new(name);
    if name.contains(['\\', ':'])
        || name
            .split('/')
            .any(|part| part.is_empty() || part.ends_with(['.', ' ']))
        || relative
            .components()
            .any(|part| !matches!(part, Component::Normal(_)))
    {
        return Err("desktop_native_manifest_path_invalid".into());
    }
    let mut path = edition.to_path_buf();
    if let Some(parent) = relative.parent() {
        for part in parent.components() {
            path.push(part);
            if !directories.contains(&path) {
                check_directory(&path).map_err(|_| "desktop_native_manifest_path_invalid")?;
                directories.insert(path.clone());
            }
        }
    }
    path.push(
        relative
            .file_name()
            .ok_or("desktop_native_manifest_path_invalid")?,
    );
    let info = fs::symlink_metadata(&path).map_err(|_| "desktop_native_payload_missing")?;
    if !info.is_file() || is_reparse(&info) {
        return Err("desktop_native_manifest_path_invalid".into());
    }
    Ok((path, FileStamp::from(&info)))
}

fn verify_hash(path: &Path, expected: &str, stamp: FileStamp, buffer: &mut [u8]) -> HostResult<()> {
    let mut file = File::open(path).map_err(|_| "desktop_native_payload_missing")?;
    let mut digest = Sha256::new();
    loop {
        let count = file
            .read(buffer)
            .map_err(|_| "desktop_native_payload_unreadable")?;
        if count == 0 {
            break;
        }
        digest.update(&buffer[..count]);
    }
    let actual: String = digest
        .finalize()
        .iter()
        .map(|byte| format!("{byte:02x}"))
        .collect();
    let after = file
        .metadata()
        .map_err(|_| "desktop_native_payload_unreadable")?;
    if actual != expected || FileStamp::from(&after) != stamp {
        return Err("desktop_native_payload_checksum".into());
    }
    Ok(())
}

fn load_saved_state(state_directory: &Path) -> HostResult<Option<SavedState>> {
    match check_directory(state_directory) {
        Ok(()) => {}
        Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(None),
        Err(_) => return Err("desktop_native_state_invalid".into()),
    }
    let path = state_directory.join("state.json");
    let state = match fs::symlink_metadata(&path) {
        Ok(metadata) if metadata.is_file() && !is_reparse(&metadata) => {
            read_json::<SavedState>(&path).map_err(|_| "desktop_native_state_invalid")?
        }
        Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(None),
        _ => return Err("desktop_native_state_invalid".into()),
    };
    if state.schema_version != 1 || state.port < 1024 {
        return Err("desktop_native_state_invalid".into());
    }
    Ok(Some(state))
}

fn read_json<T: for<'a> Deserialize<'a>>(path: &Path) -> io::Result<T> {
    let file = File::open(path)?;
    serde_json::from_reader(file.take(8 * 1024 * 1024)).map_err(io::Error::other)
}

fn is_reparse(metadata: &fs::Metadata) -> bool {
    metadata.file_attributes() & REPARSE_POINT != 0
}

fn check_directory(path: &Path) -> io::Result<()> {
    let metadata = fs::symlink_metadata(path)?;
    if !metadata.is_dir() || is_reparse(&metadata) {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "Non-owned directory",
        ));
    }
    Ok(())
}

fn ensure_directory(path: &Path) -> io::Result<()> {
    match fs::create_dir(path) {
        Ok(()) => Ok(()),
        Err(error) if error.kind() == io::ErrorKind::AlreadyExists => check_directory(path),
        Err(error) => Err(error),
    }
}

fn regular_file(path: &Path) -> io::Result<()> {
    let metadata = fs::symlink_metadata(path)?;
    if !metadata.is_file() || is_reparse(&metadata) {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "Non-owned file",
        ));
    }
    Ok(())
}

fn remove_directory_if_present(path: &Path) -> HostResult<()> {
    match check_directory(path) {
        Ok(()) => fs::remove_dir_all(path).map_err(|_| "desktop_native_cleanup_pending".into()),
        Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(()),
        Err(_) => Err("desktop_native_cleanup_pending".into()),
    }
}

fn write_atomic(staging: &Path, path: &Path, bytes: &[u8]) -> io::Result<()> {
    match regular_file(staging) {
        Ok(()) => fs::remove_file(staging)?,
        Err(error) if error.kind() == io::ErrorKind::NotFound => {}
        Err(error) => return Err(error),
    }
    let mut file = File::create_new(staging)?;
    file.write_all(bytes)?;
    file.sync_all()?;
    drop(file);
    fs::rename(staging, path)
}

fn database_password(path: &Path, database_exists: bool) -> HostResult<String> {
    match regular_file(path) {
        Ok(()) => {
            let value = fs::read_to_string(path).map_err(|_| "desktop_native_database_secret")?;
            let value = value.trim();
            if value.len() == 64 && value.bytes().all(|byte| byte.is_ascii_hexdigit()) {
                return Ok(value.to_owned());
            }
            return Err("desktop_native_database_secret".into());
        }
        Err(error) if error.kind() == io::ErrorKind::NotFound && !database_exists => {}
        Err(_) => return Err("desktop_native_database_secret".into()),
    }
    let mut random = [0u8; 32];
    if unsafe {
        BCryptGenRandom(
            null_mut(),
            random.as_mut_ptr(),
            32,
            BCRYPT_USE_SYSTEM_PREFERRED_RNG,
        )
    } != 0
    {
        return Err("desktop_native_database_secret".into());
    }
    let secret: String = random
        .into_iter()
        .map(|value| format!("{value:02x}"))
        .collect();
    write_atomic(&path.with_extension("part"), path, secret.as_bytes())
        .map_err(|_| "desktop_native_database_secret")?;
    Ok(secret)
}

fn loopback_listener(port: u16) -> io::Result<TcpListener> {
    TcpListener::bind((Ipv4Addr::LOCALHOST, port))
}

fn owns_listener(pid: u32, port: u16) -> bool {
    let mut bytes = 0;
    unsafe {
        GetExtendedTcpTable(
            null_mut(),
            &mut bytes,
            0,
            AF_INET as u32,
            TCP_TABLE_OWNER_PID_LISTENER,
            0,
        )
    };
    if bytes < 4 || bytes > 4 * 1024 * 1024 {
        return false;
    }
    let mut data = vec![0u32; (bytes as usize).div_ceil(4)];
    let read = unsafe {
        GetExtendedTcpTable(
            data.as_mut_ptr().cast(),
            &mut bytes,
            0,
            AF_INET as u32,
            TCP_TABLE_OWNER_PID_LISTENER,
            0,
        )
    };
    if read != 0 {
        return false;
    }
    let count = data[0] as usize;
    let valid_count = (data.len() - 1) * 4 / size_of::<MIB_TCPROW_OWNER_PID>();
    if count > valid_count {
        return false;
    }
    let rows = unsafe {
        std::slice::from_raw_parts(data.as_ptr().add(1).cast::<MIB_TCPROW_OWNER_PID>(), count)
    };
    rows.iter().any(|row| {
        row.dwOwningPid == pid
            && row.dwLocalAddr.to_ne_bytes() == Ipv4Addr::LOCALHOST.octets()
            && u16::from_be(row.dwLocalPort as u16) == port
    })
}

fn local_gateway_request(port: u16, path: &str) -> io::Result<TcpStream> {
    let timeout = Duration::from_millis(500);
    let mut stream =
        TcpStream::connect_timeout(&SocketAddr::from((Ipv4Addr::LOCALHOST, port)), timeout)?;
    stream.set_read_timeout(Some(timeout))?;
    stream.set_write_timeout(Some(timeout))?;
    write!(
        stream,
        "GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\n\r\n"
    )?;
    Ok(stream)
}

fn parse_active_job_count(mut headers: impl BufRead) -> io::Result<usize> {
    let unavailable = || io::Error::other("research job count unavailable");
    let mut line = String::new();
    headers.read_line(&mut line)?;
    if !line.starts_with("HTTP/1.1 200 ") {
        return Err(unavailable());
    }
    loop {
        line.clear();
        if headers.read_line(&mut line)? == 0 || line == "\r\n" {
            return Err(unavailable());
        }
        if let Some((_, value)) = line
            .split_once(':')
            .filter(|(name, _)| name.eq_ignore_ascii_case("x-total-count"))
        {
            return value.trim().parse().map_err(|_| unavailable());
        }
    }
}

fn health(port: u16) -> bool {
    fn request(port: u16) -> io::Result<bool> {
        let stream = local_gateway_request(port, "/api/research-edition/health")?;
        let mut response = String::new();
        stream.take(16 * 1024).read_to_string(&mut response)?;
        let Some((headers, body)) = response.split_once("\r\n\r\n") else {
            return Ok(false);
        };
        let payload: serde_json::Value = serde_json::from_str(body).map_err(io::Error::other)?;
        Ok(headers.starts_with("HTTP/1.1 200 ")
            && payload["status"] == "ready"
            && payload["edition"] == "research"
            && payload["runtime"]["backend"] == BACKEND)
    }
    request(port).unwrap_or(false)
}

fn await_ready(
    process: &Process,
    seconds: u64,
    ready: impl Fn() -> bool,
    failure: &str,
) -> HostResult<()> {
    let deadline = Instant::now() + Duration::from_secs(seconds);
    while Instant::now() < deadline {
        if !matches!(process.wait(Duration::ZERO), Ok(None)) {
            break;
        }
        if ready() {
            return Ok(());
        }
        thread::sleep(Duration::from_millis(100));
    }
    Err(failure.into())
}

#[derive(Deserialize)]
#[serde(tag = "event", rename_all = "snake_case")]
enum GatewayStartupEvent {
    NativeMigrationsReady { elapsed_ms: f64 },
}

fn migrations_elapsed(log_prefix: &[u8]) -> Option<f64> {
    // A concurrent writer may have written only part of its last line. Require the newline.
    log_prefix
        .split_inclusive(|byte| *byte == b'\n')
        .find_map(|line| {
            if !line.ends_with(b"\n") {
                return None;
            }
            match serde_json::from_slice::<GatewayStartupEvent>(line) {
                Ok(GatewayStartupEvent::NativeMigrationsReady { elapsed_ms })
                    if elapsed_ms.is_finite() && elapsed_ms >= 0.0 =>
                {
                    Some(elapsed_ms)
                }
                _ => None,
            }
        })
}

fn await_migrating_gateway(
    gateway: &Process,
    port: u16,
    log: &Path,
    emit: &impl Fn(Progress),
) -> HostResult<()> {
    let mut log = File::open(log).map_err(|_| "desktop_native_gateway_log_unavailable")?;
    let mut ready = false;
    let mut deadline = Instant::now() + Duration::from_secs(180);
    let mut prefix = Vec::new();
    let mut scanned = 0;
    loop {
        if Instant::now() >= deadline {
            return Err(if ready {
                "desktop_native_gateway_start_failed"
            } else {
                "desktop_native_migration_failed"
            }
            .into());
        }
        if !ready {
            // The startup report must be among the first 256 KiB. Do not retain arbitrary service logs in memory.
            let bytes = log
                .metadata()
                .map_err(|_| "desktop_native_gateway_log_unavailable")?
                .len()
                .min(256 * 1024);
            if bytes != scanned {
                prefix.clear();
                log.rewind()
                    .map_err(|_| "desktop_native_gateway_log_unavailable")?;
                (&mut log)
                    .take(bytes)
                    .read_to_end(&mut prefix)
                    .map_err(|_| "desktop_native_gateway_log_unavailable")?;
                scanned = bytes;
                if let Some(elapsed_ms) = migrations_elapsed(&prefix) {
                    ready = true;
                    startup(emit, StartupProgress::Gateway);
                    deadline = Instant::now() + Duration::from_secs(90);
                    noteline(emit, "stdout", &format!("Database migrations finished in {:.3}s. Starting the research workbench...", elapsed_ms / 1000.0));
                }
            }
        }
        if !matches!(gateway.wait(Duration::ZERO), Ok(None)) {
            return Err(if ready {
                "desktop_native_gateway_start_failed"
            } else {
                "desktop_native_migration_failed"
            }
            .into());
        }
        if ready && owns_listener(gateway.id, port) && health(port) {
            return Ok(());
        }
        thread::sleep(Duration::from_millis(100));
    }
}

fn run_stage(
    job: &Job,
    command: &Command,
    log: &Path,
    failure: &str,
    seconds: u64,
) -> HostResult<()> {
    let (phase, code) = match job.spawn(command, log) {
        Ok(process) => match process.wait(Duration::from_secs(seconds)) {
            Ok(Some(0)) => return Ok(()),
            Ok(Some(code)) => ("exit", Some(i64::from(code))),
            Ok(None) => ("timeout", None),
            Err(error) => ("wait", error.raw_os_error().map(i64::from)),
        },
        Err(error) => ("spawn", error.raw_os_error().map(i64::from)),
    };
    if let Ok(mut output) = fs::OpenOptions::new().append(true).open(log) {
        let _ = writeln!(
            output,
            "native-stage {failure} {phase} {}",
            code.unwrap_or(-1)
        );
    }
    Err(failure.into())
}

fn noteline(emit: &impl Fn(Progress), stream: &'static str, line: &str) {
    emit(Progress {
        stream,
        line: line.into(),
        startup: None,
    });
}

fn startup(emit: &dyn Fn(Progress), step: StartupProgress) {
    emit(Progress {
        stream: "startup",
        line: String::new(),
        startup: Some(step),
    });
}

fn record_startup_stage(log: &Path, stage: &str) {
    if let Ok(mut output) = fs::OpenOptions::new().append(true).open(log) {
        let _ = writeln!(output, "native-startup {stage}");
    }
}

#[cfg(test)]
mod tests {
    mod lifecycle;

    use std::sync::atomic::{AtomicUsize, Ordering};

    use super::*;

    struct Fixture(PathBuf);

    impl Fixture {
        fn new() -> Self {
            static NEXT: AtomicUsize = AtomicUsize::new(0);
            let temp = std::env::temp_dir();
            let pid = std::process::id();
            loop {
                let sequence = NEXT.fetch_add(1, Ordering::Relaxed);
                let dir = temp.join(format!("finboard-native-{pid}-{sequence}"));
                match fs::create_dir(&dir) {
                    Ok(()) => return Self(dir),
                    Err(error) if error.kind() == io::ErrorKind::AlreadyExists => continue,
                    Err(error) => panic!("Cannot create test directory {}: {error}", dir.display()),
                }
            }
        }
    }

    impl Drop for Fixture {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    #[test]
    fn startup_counts_only_verified_files_in_the_current_component() {
        let fixture = Fixture::new();
        let edition = fixture.0.join("edition");
        let base = edition.join("runtime/postgres/bin");
        fs::create_dir_all(&base).unwrap();
        let digest: String = Sha256::digest(b"good")
            .iter()
            .map(|byte| format!("{byte:02x}"))
            .collect();
        let mut manifest = Manifest {
            schema_version: 1,
            backend: BACKEND.into(),
            channel: Channel::Release,
            version: "1.0.0".into(),
            source_revision: "test".into(),
            files: BTreeMap::new(),
        };
        for file in ["first", "second"] {
            manifest
                .files
                .insert(format!("runtime/postgres/bin/{file}"), digest.clone());
        }
        manifest
            .files
            .insert("runtime/postgres-extra/outside".into(), digest);
        fs::write(base.join("first"), "good").unwrap();
        fs::write(base.join("second"), "changed").unwrap();

        let events = std::cell::RefCell::new(Vec::new());
        let emit = |message: Progress| {
            assert_eq!(message.stream, "startup");
            assert!(message.line.is_empty());
            let value = serde_json::to_value(message).unwrap();
            assert_eq!(value["startup"]["stage"], "copy");
            assert_eq!(value["startup"]["component"], "database");
            assert_eq!(value["startup"]["total"], 2);
            assert!(!value.to_string().contains("second"));
            events
                .borrow_mut()
                .push(value["startup"]["verified"].as_u64().unwrap());
        };
        let copy_to = |name: &str| {
            runtime_subset::postgres(&edition, &fixture.0.join(name), &manifest, &emit)
        };
        assert_eq!(
            copy_to("bad").unwrap_err(),
            "desktop_native_payload_checksum"
        );
        assert_eq!(*events.borrow(), vec![0, 1]);
        events.borrow_mut().clear();
        fs::write(base.join("second"), "good").unwrap();
        copy_to("restored").unwrap();
        assert_eq!(*events.borrow(), vec![0, 1, 2]);
    }

    #[test]
    fn startup_stages_have_no_estimates_and_diagnostics_keep_their_shape() {
        startup(
            &|progress| {
                let message = serde_json::to_value(progress).unwrap();
                assert_eq!(
                    message["startup"],
                    serde_json::json!({ "stage": "migration" })
                );
            },
            StartupProgress::Migration,
        );
        noteline(
            &|progress| {
                let message = serde_json::to_value(progress).unwrap();
                assert_eq!(
                    message,
                    serde_json::json!({ "stream": "stderr", "line": "test" })
                );
            },
            "stderr",
            "test",
        );
    }

    #[test]
    fn exit_check_accepts_only_a_successful_job_count_header() {
        for count in [0, 12] {
            let headers = format!("HTTP/1.1 200 OK\r\nX-Total-Count: {count}\r\n\r\n[]");
            assert_eq!(parse_active_job_count(headers.as_bytes()).unwrap(), count);
        }
        for response in [
            "HTTP/1.1 503 Unavailable\r\nx-total-count: 0\r\n\r\n",
            "HTTP/1.1 200 OK\r\n\r\nx-total-count: 0\r\n",
            "HTTP/1.1 200 OK\r\nx-total-count: invalid\r\n\r\n",
        ] {
            assert!(parse_active_job_count(response.as_bytes()).is_err());
        }
    }

    #[test]
    fn desktop_start_requires_a_native_manifest() {
        let fixture = Fixture::new();
        let edition = fixture.0.join("edition");
        fs::create_dir(&edition).unwrap();
        fs::write(edition.join("offline-manifest.json"), "{}").unwrap();
        assert!(matches!(
            NativeRuntime::discover(&edition, &fixture.0),
            Err(error) if error == "desktop_native_manifest_missing"
        ));
        assert!(!fixture.0.join("FinDashboard").exists());
    }

    #[test]
    fn listener_probe_checks_the_owner_and_only_loopback() {
        let listener = loopback_listener(0).unwrap();
        let port = listener.local_addr().unwrap().port();
        assert!(owns_listener(std::process::id(), port));
        assert!(!owns_listener(0, port));
        drop(listener);
        assert!(!owns_listener(std::process::id(), port));
    }

    #[test]
    fn dropping_the_job_terminates_its_process() {
        let fixture = Fixture::new();
        let windows = std::env::var_os("SystemRoot").unwrap();
        let mut ping = Command::new(Path::new(&windows).join("System32/ping.exe"));
        ping.args(["-n", "60", "127.0.0.1"]);
        let job = Job::new().unwrap();
        let child = job.spawn(&ping, &fixture.0.join("job.log")).unwrap();
        assert!(child.wait(Duration::from_millis(200)).unwrap().is_none());
        drop(job);
        assert!(child.wait(Duration::from_secs(8)).unwrap().is_some());
    }

    #[test]
    fn local_writable_resources_never_use_the_protected_install_policy() {
        let fixture = Fixture::new();
        assert!(!integrity::is_protected_install(&fixture.0));
    }

    #[test]
    fn private_directory_can_be_reopened_with_the_same_owner_only_acl() {
        let fixture = Fixture::new();
        let state = fixture.0.join("state");
        private_directory::create(&state).unwrap();
        private_directory::create(&state).unwrap();
        fs::write(state.join("owned-data"), "test").unwrap();
    }

    #[test]
    fn pending_purge_removes_only_the_owned_profile_and_settings() {
        let fixture = Fixture::new();
        let sibling = fixture.0.join("another-instance");
        fs::create_dir(&sibling).unwrap();
        let root = fixture.0.join("ResearchDesktopPreview");
        fs::create_dir_all(root.join("WebView2")).unwrap();
        fs::write(root.join("WebView2/cache"), "test").unwrap();
        fs::write(root.join("close-behavior"), "tray").unwrap();
        File::create(root.join("profile-cleanup.pending")).unwrap();
        profile_cleanup::recover_pending(&root).unwrap();
        assert!(!root.exists());
        assert!(sibling.is_dir());
    }

    #[test]
    fn ledger_cleanup_keeps_a_record_published_after_the_reclaim_result() {
        let fixture = Fixture::new();
        let ledger = fixture.0.join("sandbox-profiles");
        fs::create_dir(&ledger).unwrap();
        let late_record = ledger.join("late-profile.json");
        File::create(&late_record).unwrap();
        finish_ledger_cleanup(&ledger, false).unwrap();
        assert!(late_record.is_file());
        assert_eq!(
            finish_ledger_cleanup(&ledger, true).unwrap_err(),
            "desktop_native_sandbox_cleanup_pending"
        );
        assert!(late_record.is_file());
        fs::remove_file(late_record).unwrap();
        finish_ledger_cleanup(&ledger, true).unwrap();
        assert!(!ledger.exists());
    }

    #[test]
    fn native_operator_captures_stdin_and_stdout_without_leaking_inherited_handles() {
        let mut shell = Command::new(operator::powershell().unwrap());
        shell.args([
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            "[Console]::Write([Console]::In.ReadToEnd())",
        ]);
        let reply = Job::capture(&shell, b"only test input", Duration::from_secs(20)).unwrap();
        assert_eq!(reply.exit_code, 0);
        assert_eq!(reply.stdout, b"only test input");
        assert!(reply.stderr.is_empty());
    }

    #[test]
    fn gateway_startup_requires_a_complete_explicit_migration_success_line() {
        assert_eq!(
            migrations_elapsed(br#"{"event":"native_migrations_ready","elapsed_ms":15.0}"#),
            None
        );
        assert_eq!(migrations_elapsed(b"{\"error\":\"RuntimeError\",\"role\":\"migrate-gateway\",\"stage\":\"migrate\"}\n"), None);
        assert_eq!(
            migrations_elapsed(b"{\"event\":\"native_migrations_ready\",\"elapsed_ms\":15.0}\n"),
            Some(15.0)
        );
    }

    #[test]
    fn gateway_startup_reports_which_stage_failed_when_a_child_exits() {
        let fixture = Fixture::new();
        let port = loopback_listener(0).unwrap().local_addr().unwrap().port();
        let script = fixture.0.join("gateway-fixture.ps1");
        let mut command = Command::new(operator::powershell().unwrap());
        command
            .args([
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
            ])
            .arg(&script);
        for (contents, expected, file) in [
            ("exit 1", "desktop_native_migration_failed", "migration-failure.log"),
            ("[Console]::WriteLine('{\"event\":\"native_migrations_ready\",\"elapsed_ms\":15.0}'); exit 1", "desktop_native_gateway_start_failed", "gateway-failure.log"),
        ] {
            fs::write(&script, contents).unwrap();
            let log = fixture.0.join(file);
            let job = Job::new().unwrap();
            let gateway = job.spawn(&command, &log).unwrap();
            assert_eq!(await_migrating_gateway(&gateway, port, &log, &|_| {}).unwrap_err(), expected);
        }
    }

    #[test]
    #[ignore = "requires FINBOARD_NATIVE_TEST_EDITION containing the staged native Windows package"]
    fn native_package_starts_restarts_and_keeps_the_database() {
        let edition = PathBuf::from(std::env::var_os("FINBOARD_NATIVE_TEST_EDITION").unwrap());
        let edition = fs::canonicalize(edition).unwrap();
        let fixture = Fixture::new();
        let mut runtime = NativeRuntime::discover(&edition, &fixture.0).unwrap();
        let port = loopback_listener(0).unwrap().local_addr().unwrap().port();
        let emulate_protected_msi = std::env::var_os("FINBOARD_NATIVE_TEST_PROTECTED").is_some();
        eprintln!("test_emulates_protected_msi={emulate_protected_msi}");
        let cold_start = Instant::now();
        let cold_log = |progress: Progress| {
            eprintln!(
                "cold {:.3}s {} {}",
                cold_start.elapsed().as_secs_f64(),
                progress.stream,
                progress.line
            )
        };
        runtime
            .start_with_integrity_policy(port, &cold_log, emulate_protected_msi)
            .unwrap_or_else(|error| {
                let logs = runtime.state_directory().join("logs");
                let lines = ["runtime.log", "gateway.log"]
                    .into_iter()
                    .filter_map(|name| fs::read_to_string(logs.join(name)).ok())
                    .collect::<Vec<_>>()
                    .join("\n");
                panic!(
                    "{error}: {}",
                    lines
                        .lines()
                        .map(operator::safe_line)
                        .collect::<Vec<_>>()
                        .join("\n")
                );
            });
        eprintln!("cold_ready_s={:.3}", cold_start.elapsed().as_secs_f64());
        assert!(runtime.status().unwrap().running);
        let blocker = loopback_listener(0).unwrap();
        assert_eq!(
            runtime
                .start(blocker.local_addr().unwrap().port(), &cold_log)
                .unwrap_err(),
            "desktop_port_in_use"
        );
        assert!(runtime.status().unwrap().running);
        runtime.uninstall(false, &cold_log).unwrap();
        assert_eq!(runtime.status().unwrap().phase, "retained");
        assert!(!health(port));
        assert!(runtime
            .state_directory()
            .join("postgres-data/PG_VERSION")
            .is_file());
        let warm_start = Instant::now();
        let warm_log = |progress: Progress| {
            eprintln!(
                "warm {:.3}s {} {}",
                warm_start.elapsed().as_secs_f64(),
                progress.stream,
                progress.line
            )
        };
        runtime
            .start_with_integrity_policy(port, &warm_log, emulate_protected_msi)
            .unwrap();
        eprintln!("warm_ready_s={:.3}", warm_start.elapsed().as_secs_f64());
        assert!(runtime.status().unwrap().running);
        runtime.stop().unwrap();
        assert!(!health(port));
    }
}
