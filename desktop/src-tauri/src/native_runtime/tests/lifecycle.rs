use std::{
    env,
    os::windows::io::{AsRawHandle, FromRawHandle, OwnedHandle},
    process::{Child, Stdio},
};

use windows_sys::Win32::{
    Foundation::{WAIT_OBJECT_0, WAIT_TIMEOUT},
    System::Threading::{OpenProcess, WaitForSingleObject, PROCESS_SYNCHRONIZE},
};

use super::*;

const FIXTURE_HOME: &str = "FINBOARD_NATIVE_TEST_HOST_FIXTURE";
const HOST_HELPER: &str = "native_runtime::tests::lifecycle::native_fixture_host";
const EDITION_REQUIRED: &str =
    "requires FINBOARD_NATIVE_TEST_EDITION with the staged native Windows package";

#[derive(Deserialize, Serialize)]
struct RunningHost {
    port: u16,
    pids: [u32; 3],
}

struct FixtureHost(Child);

impl FixtureHost {
    fn launch(fixture: &Fixture) -> (Self, RunningHost) {
        let log = File::create(fixture.0.join("host.log")).unwrap();
        let mut host = Self(
            Command::new(env::current_exe().unwrap())
                .args([HOST_HELPER, "--exact", "--ignored", "--nocapture"])
                .env(FIXTURE_HOME, &fixture.0)
                .env("LOCALAPPDATA", &fixture.0)
                .stdin(Stdio::piped())
                .stdout(log.try_clone().unwrap())
                .stderr(log)
                .spawn()
                .unwrap(),
        );
        let ready = fixture.0.join("host-ready.json");
        let deadline = Instant::now() + Duration::from_secs(240);
        loop {
            if ready.is_file() {
                return (host, read_json(&ready).unwrap());
            }
            assert!(
                Instant::now() < deadline && host.0.try_wait().unwrap().is_none(),
                "Fixture host never became ready: {}",
                fixture_log(fixture)
            );
            thread::sleep(Duration::from_millis(100));
        }
    }

    fn purge(&mut self, fixture: &Fixture) {
        self.0.stdin.take().unwrap().write_all(b"p").unwrap();
        let deadline = Instant::now() + Duration::from_secs(180);
        loop {
            if let Some(status) = self.0.try_wait().unwrap() {
                assert!(
                    status.success(),
                    "Fixture purge failed: {}",
                    fixture_log(fixture)
                );
                return;
            }
            assert!(Instant::now() < deadline, "Fixture purge timed out");
            thread::sleep(Duration::from_millis(100));
        }
    }
}

impl Drop for FixtureHost {
    fn drop(&mut self) {
        let _ = self.0.kill();
        let _ = self.0.wait();
    }
}

impl RunningHost {
    fn service_handles(&self) -> [OwnedHandle; 3] {
        assert!(health(self.port));
        self.pids.map(|pid| {
            let handle = unsafe { OpenProcess(PROCESS_SYNCHRONIZE, 0, pid) };
            assert!(!handle.is_null(), "Fixture process {pid} is missing");
            let handle = unsafe { OwnedHandle::from_raw_handle(handle) };
            assert_eq!(
                unsafe { WaitForSingleObject(handle.as_raw_handle(), 0) },
                WAIT_TIMEOUT
            );
            handle
        })
    }

    fn assert_stopped(&self, handles: [OwnedHandle; 3]) {
        for (pid, handle) in self.pids.into_iter().zip(handles) {
            assert_eq!(
                unsafe { WaitForSingleObject(handle.as_raw_handle(), 10_000) },
                WAIT_OBJECT_0,
                "Fixture process {pid} remained alive"
            );
        }
        assert!(!owns_listener(self.pids[1], self.port));
    }
}

#[test]
#[ignore = "started by the packaged native lifecycle tests"]
fn native_fixture_host() {
    let Some(home) = env::var_os(FIXTURE_HOME).map(PathBuf::from) else {
        return;
    };
    assert_eq!(home.parent(), Some(env::temp_dir().as_path()));
    assert!(home
        .file_name()
        .unwrap()
        .to_str()
        .unwrap()
        .starts_with("finboard-native-"));
    assert_eq!(
        env::var_os("LOCALAPPDATA").as_deref(),
        Some(home.as_os_str())
    );
    check_directory(&home).unwrap();

    let port = loopback_listener(0).unwrap().local_addr().unwrap().port();
    let mut runtime = start_fixture(&home, port);
    psql(&runtime, "CREATE TABLE finboard_lifecycle_fixture (value integer); INSERT INTO finboard_lifecycle_fixture VALUES (597);");
    fs::write(runtime.root().join("WebView2/fixture-cache"), "owned").unwrap();
    fs::write(runtime.root().join("close-behavior"), "tray").unwrap();
    fs::create_dir(runtime.root().join("sandbox-profiles")).unwrap();
    let services = runtime.services.as_ref().unwrap();
    let ready = RunningHost {
        port,
        pids: [
            services.postgres.id,
            services.gateway.id,
            services.worker.id,
        ],
    };
    write_atomic(
        &home.join("host-ready.part"),
        &home.join("host-ready.json"),
        &serde_json::to_vec(&ready).unwrap(),
    )
    .unwrap();

    let mut action = [0];
    io::stdin().read_exact(&mut action).unwrap();
    assert_eq!(action, *b"p");
    runtime.uninstall(true, &progress).unwrap();
    assert!(!runtime.state_directory().exists());
    assert!(!runtime.root().join("sandbox-profiles").exists());
    // libtest owns this executable's command line. Exercise the production pending-cleanup entry
    // point directly for this private test root rather than invoking the installed manager.
    profile_cleanup::recover_pending(runtime.root()).unwrap();
    assert!(!runtime.root().exists());
}

#[test]
#[ignore = "requires FINBOARD_NATIVE_TEST_EDITION with the staged native Windows package"]
fn native_package_host_crash_reaps_job_and_keeps_database() {
    let fixture = Fixture::new();
    let (mut host, running) = FixtureHost::launch(&fixture);
    let handles = running.service_handles();
    host.0.kill().unwrap();
    assert!(!host.0.wait().unwrap().success());
    running.assert_stopped(handles);
    assert!(!health(running.port));

    let mut runtime = start_fixture(&fixture.0, running.port);
    assert_eq!(
        psql(&runtime, "SELECT value FROM finboard_lifecycle_fixture;"),
        "597"
    );
    runtime.stop().unwrap();
}

#[test]
#[ignore = "requires FINBOARD_NATIVE_TEST_EDITION with the staged native Windows package"]
fn native_package_purge_reaps_job_and_removes_only_own_state() {
    let fixture = Fixture::new();
    let sibling = fixture.0.join("FinDashboard/DevelopmentFixture");
    fs::create_dir_all(&sibling).unwrap();
    fs::write(sibling.join("sentinel"), "retained").unwrap();
    let (mut host, running) = FixtureHost::launch(&fixture);
    let handles = running.service_handles();
    host.purge(&fixture);
    running.assert_stopped(handles);
    assert!(!health(running.port));
    assert_eq!(
        fs::read_to_string(sibling.join("sentinel")).unwrap(),
        "retained"
    );
}

fn start_fixture(home: &Path, port: u16) -> NativeRuntime {
    let edition =
        PathBuf::from(env::var_os("FINBOARD_NATIVE_TEST_EDITION").expect(EDITION_REQUIRED));
    let mut runtime = NativeRuntime::discover(&edition, home).unwrap().unwrap();
    runtime.start(port, &progress).unwrap();
    runtime
}

fn progress(message: Progress) {
    eprintln!("{} {}", message.stream, message.line);
}

fn fixture_log(fixture: &Fixture) -> String {
    fs::read_to_string(fixture.0.join("host.log")).unwrap_or_default()
}

fn psql(runtime: &NativeRuntime, sql: &str) -> String {
    let services = runtime.services.as_ref().unwrap();
    let (_, server) = services.database.split_once('@').unwrap();
    let socket: SocketAddr = server.split_once('/').unwrap().0.parse().unwrap();
    let password =
        fs::read_to_string(runtime.state_directory().join("private/postgres-password")).unwrap();
    let mut command = Command::new(runtime.edition.join("runtime/postgres/bin/psql.exe"));
    command
        .args(["-XAtw", "-v", "ON_ERROR_STOP=1", "-h", "127.0.0.1", "-p"])
        .arg(socket.port().to_string())
        .args(["-U", "finboard", "-d", "postgres", "-c", sql])
        .env("PGPASSWORD", password);
    let result = Job::capture(&command, &[], Duration::from_secs(20)).unwrap();
    assert_eq!(
        result.exit_code, 0,
        "psql failed to access the isolated database"
    );
    String::from_utf8(result.stdout).unwrap().trim().to_owned()
}
