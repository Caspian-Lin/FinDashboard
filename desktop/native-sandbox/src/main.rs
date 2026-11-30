use serde::{Deserialize, Serialize};
use std::io::{self, Read};
use std::path::PathBuf;
use std::process::ExitCode;
use std::time::Duration;

#[cfg(windows)]
mod windows;

const MAX_REQUEST_BYTES: u64 = 32 * 1024;
const MAX_CAPTURE_BYTES: usize = 64 * 1024;

#[derive(Deserialize)]
#[serde(rename_all = "snake_case")]
enum Mode {
    Factor,
    Strategy,
    FactorSeries,
}

impl Mode {
    fn as_str(&self) -> &'static str {
        match self {
            Self::Factor => "factor",
            Self::Strategy => "strategy",
            Self::FactorSeries => "factor_series",
        }
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Request {
    python: PathBuf,
    runtime_root: PathBuf,
    code_dir: PathBuf,
    data_dir: PathBuf,
    out_dir: PathBuf,
    mode: Mode,
    timeout_seconds: f64,
    memory_mb: usize,
    cpus: f64,
    pids_limit: u32,
}

#[derive(Serialize)]
struct ResultReport {
    exit_code: i64,
    stdout: String,
    stderr: String,
    timed_out: bool,
    oom_killed: bool,
    duration_seconds: f64,
    usage: Usage,
}

#[derive(Serialize)]
struct Usage {
    max_cpu_percent: f64,
    max_mem_mb: f64,
    stats_samples: u32,
    cpu_percent: f64,
    cpu_seconds: f64,
    memory_used_mb: f64,
    processes: u32,
    stdout_truncated: bool,
    stderr_truncated: bool,
}

impl Request {
    fn validate_limits(&self) -> io::Result<Duration> {
        // Windows wait durations are represented as a DWORD of milliseconds.
        let max_timeout = f64::from(u32::MAX - 1) / 1000.0;
        if !self.timeout_seconds.is_finite()
            || !(0.001..=max_timeout).contains(&self.timeout_seconds)
            || !self.cpus.is_finite()
            || self.cpus <= 0.0
            || self.memory_mb == 0
            || self.memory_mb.checked_mul(1024 * 1024).is_none()
            || self.pids_limit == 0
        {
            return Err(io::Error::new(
                io::ErrorKind::InvalidInput,
                "invalid sandbox limits",
            ));
        }
        Ok(Duration::from_secs_f64(self.timeout_seconds))
    }
}

fn parse_request(input: impl Read) -> io::Result<Request> {
    let mut content = Vec::new();
    input
        .take(MAX_REQUEST_BYTES + 1)
        .read_to_end(&mut content)?;
    if content.len() as u64 > MAX_REQUEST_BYTES {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "sandbox request is too large",
        ));
    }
    // Do not include submitted paths or other request contents in native diagnostics.
    serde_json::from_slice(&content)
        .map_err(|_| io::Error::new(io::ErrorKind::InvalidInput, "invalid sandbox request"))
}

fn main() -> ExitCode {
    #[cfg(not(windows))]
    {
        eprintln!("windows_native_sandbox_unavailable: requires Windows");
        ExitCode::FAILURE
    }
    #[cfg(windows)]
    {
        match parse_request(io::stdin().lock()).and_then(windows::run) {
            Ok(report) => match serde_json::to_writer(io::stdout().lock(), &report) {
                Ok(()) => ExitCode::SUCCESS,
                Err(_) => ExitCode::FAILURE,
            },
            Err(error) => {
                eprintln!("windows_native_sandbox_unavailable: {error}");
                ExitCode::FAILURE
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn request_uses_only_fixed_modes_and_bounded_limits() {
        let valid = r#"{
            "python":"python.exe", "runtime_root":"runtime", "code_dir":"code",
            "data_dir":"data", "out_dir":"out", "mode":"factor_series",
            "timeout_seconds":1.25, "memory_mb":256, "cpus":0.5, "pids_limit":1
        }"#;
        let request = parse_request(valid.as_bytes()).unwrap();
        assert_eq!(request.mode.as_str(), "factor_series");
        assert_eq!(request.validate_limits().unwrap().as_millis(), 1250);
        let invalid_mode = valid.replace("factor_series", "arbitrary_module");
        assert!(parse_request(invalid_mode.as_bytes()).is_err());
        let invalid = valid.replace(r#""memory_mb":256"#, r#""memory_mb":0"#);
        assert!(parse_request(invalid.as_bytes())
            .unwrap()
            .validate_limits()
            .is_err());
        let too_large = vec![b' '; MAX_REQUEST_BYTES as usize + 1];
        assert!(parse_request(too_large.as_slice()).is_err());
        let unexpected = valid.replace(r#""mode":"factor_series""#, r#""mode":"factor","env":{}"#);
        assert!(parse_request(unexpected.as_bytes()).is_err());
    }
}
