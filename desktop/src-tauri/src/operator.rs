use std::{
    collections::BTreeMap,
    path::Path,
    process::{Command, Stdio},
    sync::OnceLock,
};

use regex::Regex;
use serde::{Deserialize, Serialize};

#[derive(Clone, Copy, Default, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "lowercase")]
pub enum Harness {
    #[default]
    Codex,
    Dsh,
    Opencode,
    Claude,
    Gemini,
    Antigravity,
}

impl Harness {
    fn arg(self) -> &'static str {
        match self {
            Self::Codex => "codex",
            Self::Dsh => "dsh",
            Self::Opencode => "opencode",
            Self::Claude => "claude",
            Self::Gemini => "gemini",
            Self::Antigravity => "antigravity",
        }
    }
}

#[derive(Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
pub enum Operation {
    Status {},
    Install {
        port: u16,
    },
    Stop {},
    Attach {
        #[serde(default)]
        client: Harness,
        profile: Option<String>,
        installation: Option<String>,
    },
    Detach {
        client: Harness,
    },
    ClientWorkspace {
        client: Harness,
        open: bool,
    },
    WorkspaceSave {
        path: Option<String>,
    },
    WorkspaceOpen {},
    ClientConfig {
        name: String,
    },
    ClientRevoke {
        name: String,
    },
    SourceStatus {},
    SourceConfigure {
        token: String,
    },
    UninstallPreserve {},
    UninstallPurge {
        confirmation: String,
    },
}

pub enum Invocation {
    Status,
    Install(u16),
    Stop,
    Attach(Harness, Option<String>, Option<String>),
    Detach(Harness),
    ClientWorkspace(Harness, bool),
    WorkspaceSave(Option<String>),
    WorkspaceOpen,
    ClientConfig(String),
    ClientRevoke(String),
    SourceStatus,
    SourceConfigure(String),
    UninstallPreserve,
    UninstallPurge,
}

const PURGE_CONFIRMATION: &str = "DELETE-THIS-INSTANCE";

fn valid_profile(name: &str) -> bool {
    !name.is_empty()
        && name.len() <= 64
        && name
            .bytes()
            .all(|byte| byte.is_ascii_alphanumeric() || matches!(byte, b'-' | b'_'))
}

fn valid_client_name(name: &str) -> bool {
    name.len() <= 32
        && name
            .bytes()
            .next()
            .is_some_and(|byte| byte.is_ascii_lowercase() || byte.is_ascii_digit())
        && name.bytes().all(|byte| {
            byte.is_ascii_lowercase() || byte.is_ascii_digit() || matches!(byte, b'-' | b'_')
        })
}

impl TryFrom<Operation> for Invocation {
    type Error = String;

    fn try_from(operation: Operation) -> Result<Self, Self::Error> {
        Ok(match operation {
            Operation::Status {} => Self::Status,
            Operation::Install { port } if port >= 1024 => Self::Install(port),
            Operation::Install { .. } => return Err("请输入 1024 至 65535 的端口。".into()),
            Operation::Stop {} => Self::Stop,
            Operation::Attach {
                client,
                profile,
                installation,
            } => {
                if (client == Harness::Dsh && !profile.as_deref().is_some_and(valid_profile))
                    || (client != Harness::Dsh && profile.is_some())
                {
                    return Err("请选择已有的 DSH profile。".into());
                }
                if installation.as_ref().is_some_and(|path| {
                    path.is_empty() || path.len() > 4096 || path.chars().any(char::is_control)
                }) {
                    return Err("请选择有效的客户端安装位置。".into());
                }
                Self::Attach(client, profile, installation)
            }
            Operation::Detach { client } => Self::Detach(client),
            Operation::ClientWorkspace { client, open }
                if matches!(
                    client,
                    Harness::Dsh | Harness::Opencode | Harness::Antigravity
                ) =>
            {
                Self::ClientWorkspace(client, open)
            }
            Operation::ClientWorkspace { .. } => {
                return Err("请选择 DSH、OpenCode 或 Antigravity 工作区。".into())
            }
            Operation::WorkspaceSave { path }
                if path.as_ref().is_none_or(|path| {
                    !path.is_empty() && path.len() <= 4096 && !path.chars().any(char::is_control)
                }) =>
            {
                Self::WorkspaceSave(path)
            }
            Operation::WorkspaceSave { .. } => return Err("请输入有效的工作区目录。".into()),
            Operation::WorkspaceOpen {} => Self::WorkspaceOpen,
            Operation::ClientConfig { name } if valid_client_name(&name) => {
                Self::ClientConfig(name)
            }
            Operation::ClientRevoke { name } if valid_client_name(&name) => {
                Self::ClientRevoke(name)
            }
            Operation::ClientConfig { .. } | Operation::ClientRevoke { .. } => {
                return Err(
                    "客户端名称使用 1–32 个小写字母、数字、短横线或下划线，以字母或数字开头。"
                        .into(),
                )
            }
            Operation::SourceStatus {} => Self::SourceStatus,
            Operation::SourceConfigure { token }
                if !token.is_empty()
                    && token.len() <= 256
                    && token.bytes().all(|byte| byte.is_ascii_graphic()) =>
            {
                Self::SourceConfigure(token)
            }
            Operation::SourceConfigure { .. } => return Err("请输入有效的 Tushare Token。".into()),
            Operation::UninstallPreserve {} => Self::UninstallPreserve,
            Operation::UninstallPurge { confirmation } if confirmation == PURGE_CONFIRMATION => {
                Self::UninstallPurge
            }
            Operation::UninstallPurge { .. } => return Err("请逐字输入卸载确认文字。".into()),
        })
    }
}

impl Invocation {
    pub fn closes_workbench(&self) -> bool {
        matches!(
            self,
            Self::Stop | Self::UninstallPreserve | Self::UninstallPurge
        )
    }

    pub(crate) fn args(&self) -> Vec<String> {
        let words: &[&str] = match self {
            Self::Status => &["desktop-status"],
            Self::Install(_) => &["desktop-install", "--port"],
            Self::Stop => &["desktop-stop"],
            Self::Attach(..) => &["desktop-attach"],
            Self::Detach(_) => &["desktop-detach", "--client"],
            Self::ClientWorkspace(_, _) => &["desktop-client-workspace", "--client"],
            Self::WorkspaceSave(Some(_)) => &["desktop-workspace-set", "--path"],
            Self::WorkspaceSave(None) => &["desktop-workspace-set"],
            Self::WorkspaceOpen => &["desktop-workspace-open"],
            Self::ClientConfig(_) => &["desktop-client-config", "--name"],
            Self::ClientRevoke(_) => &["desktop-client-revoke", "--name"],
            Self::SourceStatus => &["desktop-source-status"],
            Self::SourceConfigure(_) => &["desktop-source-configure"],
            Self::UninstallPreserve => &["desktop-uninstall", "--mode", "preserve"],
            Self::UninstallPurge => &[
                "desktop-uninstall",
                "--mode",
                "purge",
                "--confirm",
                PURGE_CONFIRMATION,
            ],
        };
        let mut args: Vec<_> = words.iter().map(|word| (*word).to_owned()).collect();
        match self {
            Self::Install(port) => args.push(port.to_string()),
            Self::Attach(client, profile, installation) => {
                if *client != Harness::Codex || installation.is_some() {
                    args.extend(["--client".into(), client.arg().into()]);
                }
                if let Some(profile) = profile {
                    args.extend(["--profile".into(), profile.clone()]);
                }
                if let Some(path) = installation {
                    args.extend(["--installation".into(), path.clone()]);
                }
            }
            Self::Detach(client) => args.push(client.arg().into()),
            Self::ClientWorkspace(client, open) => {
                args.extend([
                    client.arg().into(),
                    "--mode".into(),
                    if *open { "open" } else { "location" }.into(),
                ]);
            }
            Self::WorkspaceSave(Some(path)) => args.push(path.clone()),
            Self::ClientConfig(name) | Self::ClientRevoke(name) => args.push(name.clone()),
            _ => {}
        }
        args
    }
}

#[derive(Debug, Default, Deserialize, Serialize)]
pub struct Status {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub runtime: Option<String>,
    pub installed: bool,
    pub has_instance: bool,
    pub phase: String,
    pub running: bool,
    pub port: u16,
    pub preset: Option<String>,
    #[serde(default)]
    pub scopes: Vec<String>,
    #[serde(default)]
    pub pending_revocation: bool,
    pub credential_active: Option<bool>,
    pub repair: Option<String>,
    pub project: Option<String>,
    #[serde(default)]
    pub volumes: Vec<String>,
    #[serde(default)]
    pub clients: Vec<HarnessStatus>,
    #[serde(default)]
    pub generic_clients: Vec<GenericStatus>,
    #[serde(default)]
    pub dsh_profiles: Vec<String>,
    #[serde(default)]
    pub installed_harnesses: Vec<HarnessInstallation>,
    pub workspace_default: Option<String>,
    pub workspace_root: Option<String>,
    #[serde(default)]
    pub manual_configured: BTreeMap<String, Option<bool>>,
}

#[derive(Debug, Deserialize, Serialize)]
pub struct HarnessInstallation {
    #[serde(default)]
    pub attachable: bool,
    pub name: String,
    pub surface: String,
    pub source: String,
    pub path: Option<String>,
}

#[derive(Debug, Deserialize, Serialize)]
pub struct HarnessStatus {
    pub name: String,
    pub installation: Option<String>,
    pub preset: Option<String>,
    pub scopes: Vec<String>,
    pub profile: Option<String>,
    pub credential_active: Option<bool>,
    pub pending_revocation: bool,
    pub repair_required: bool,
    pub configured: Option<bool>,
    pub workspace: Option<String>,
}

#[derive(Debug, Deserialize, Serialize)]
pub struct GenericStatus {
    pub name: String,
    pub preset: String,
    pub scopes: Vec<String>,
    pub pending_revocation: bool,
}

/// Only fixed startup phases and aggregate counts cross the UI boundary.
#[cfg(windows)]
#[derive(Clone, Copy, Serialize)]
#[serde(tag = "stage", rename_all = "snake_case")]
pub enum StartupProgress {
    Verifying,
    Copy {
        component: &'static str,
        verified: usize,
        total: usize,
    },
    Initializing,
    Database,
    Migration,
    Gateway,
    Worker,
    Checking,
    Restoring,
}

#[derive(Clone, Serialize)]
pub struct Progress {
    pub stream: &'static str,
    pub line: String,
    #[cfg(windows)]
    #[serde(skip_serializing_if = "Option::is_none")]
    pub startup: Option<StartupProgress>,
}

#[derive(Serialize)]
pub struct OperationResult {
    pub exit_code: i32,
    pub elapsed_seconds: f64,
    pub command: String,
    pub status: Option<Status>,
    pub source: Option<SourceDiagnostic>,
    pub connection: Option<Connection>,
    pub workspace: Option<String>,
}

#[derive(Deserialize, Serialize)]
pub struct Connection {
    pub name: String,
    pub server: String,
    pub command: String,
    pub args: Vec<String>,
}

#[derive(Deserialize, Serialize)]
pub struct SourceDiagnostic {
    pub saved: bool,
    pub restart: SourceRestart,
    pub capabilities: BTreeMap<SourceCapability, SourceCheck>,
}

#[derive(Deserialize, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum SourceRestart {
    NotRequested,
    Ready,
    Failed,
}

#[derive(Deserialize, Eq, Ord, PartialEq, PartialOrd, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum SourceCapability {
    Daily,
    AdjFactor,
    IndexDaily,
    DailyBasic,
    FinaIndicator,
    TradeCal,
}

#[derive(Deserialize, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum SourceCheck {
    Available,
    CredentialsMissing,
    InvalidCredentials,
    PermissionDenied,
    QuotaExhausted,
    ConnectionFailed,
    CoverageInsufficient,
}

pub(crate) fn safe_line(raw: &str) -> String {
    static SENSITIVE: OnceLock<Regex> = OnceLock::new();
    let sensitive = SENSITIVE.get_or_init(|| {
        Regex::new(concat!(
            r"(?i)\bfbmc_MC-[a-f0-9]+_[a-z0-9_-]+",
            r"|\bbearer\s+[a-z0-9._~+/=-]+",
            r#"|(?:token|pass(?:word)?|authorization|credential|secret|api[_-]?key)["']?\s*[:=]\s*(?:"[^"]*"|'[^']*'|[^\s,}]+)"#,
            r"|://[^\s/@]+:[^\s/@]+@"
        ))
        .expect("redaction pattern must be valid")
    });
    sensitive
        .replace_all(raw, "[已脱敏]")
        .chars()
        .filter(|ch| !ch.is_control() || *ch == '\t')
        .take(1000)
        .collect()
}

pub(crate) fn powershell() -> Result<std::path::PathBuf, String> {
    let system = std::env::var_os("SystemRoot").ok_or("无法定位 Windows PowerShell。")?;
    Ok(Path::new(&system).join("System32/WindowsPowerShell/v1.0/powershell.exe"))
}

pub(crate) fn open_in_default_browser(url: &tauri::Url) -> Result<(), String> {
    let mut launcher = Command::new(powershell()?);
    launcher
        .args([
            "-NoLogo",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            "Start-Process -FilePath $env:FINBOARD_DESKTOP_WORKBENCH_URL -ErrorAction Stop",
        ])
        .env("FINBOARD_DESKTOP_WORKBENCH_URL", url.as_str())
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null());
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        launcher.creation_flags(0x0800_0000);
    }
    if launcher.status().is_ok_and(|exit_code| exit_code.success()) {
        Ok(())
    } else {
        Err("无法打开系统浏览器，请检查默认浏览器，或复制工作台地址。".into())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn operations_only_produce_fixed_arguments() {
        assert!(
            serde_json::from_str::<Operation>(r#"{"kind":"shell","command":"docker"}"#).is_err()
        );
        assert!(serde_json::from_str::<Operation>(r#"{"kind":"status","port":1234}"#).is_err());
        assert!(Invocation::try_from(Operation::Install { port: 80 }).is_err());
        assert!(Invocation::try_from(Operation::UninstallPurge {
            confirmation: "yes".into()
        })
        .is_err());
        let attach = Invocation::try_from(Operation::Attach {
            client: Harness::Codex,
            profile: None,
            installation: None,
        })
        .unwrap();
        assert_eq!(attach.args(), ["desktop-attach"]);
    }

    #[test]
    fn attach_passes_the_selected_installation_as_one_argument() {
        let path = "C:/Program Files/OpenCode";
        let attach = Invocation::try_from(Operation::Attach {
            client: Harness::Opencode,
            profile: None,
            installation: Some(path.into()),
        })
        .unwrap();
        assert_eq!(
            attach.args(),
            [
                "desktop-attach",
                "--client",
                "opencode",
                "--installation",
                path
            ]
        );
    }

    #[test]
    fn source_credential_is_never_returned_as_part_of_diagnostics() {
        let token = "tushare-fixture-not-a-real-token";
        let invocation = Invocation::try_from(Operation::SourceConfigure {
            token: token.into(),
        })
        .unwrap();
        assert_eq!(invocation.args(), ["desktop-source-configure"]);
        assert!(Invocation::try_from(Operation::SourceConfigure {
            token: "first\nsecond".into(),
        })
        .is_err());
    }

    #[test]
    fn client_configuration_accepts_only_managed_identifiers() {
        let configure =
            serde_json::from_str::<Operation>(r#"{"kind":"client_config","name":"report-reader"}"#)
                .unwrap();
        assert_eq!(
            Invocation::try_from(configure).unwrap().args(),
            ["desktop-client-config", "--name", "report-reader"]
        );
        for name in ["../outside", "--preset", "", "UPPER", "with spaces"] {
            assert!(Invocation::try_from(Operation::ClientRevoke { name: name.into() }).is_err());
        }
        assert!(Invocation::try_from(Operation::Attach {
            client: Harness::Dsh,
            profile: Some("../other-profile".into()),
            installation: None,
        })
        .is_err());
    }

    #[test]
    fn log_redaction_keeps_operational_context() {
        for input in [
            "Bearer VALUENOTTOLOG",
            "fbmc_MC-0123456789ab_VALUENOTTOLOG",
            "postgresql://user:VALUENOTTOLOG@localhost/db",
            "\"password\": \"VALUENOTTOLOG\"",
            "token=VALUENOTTOLOG",
        ] {
            let line = safe_line(&format!("Client check failed: {input}"));
            assert_eq!(line.find("Client check failed"), Some(0));
            assert!(!line.contains("VALUENOTTOLOG"));
        }
    }
}
