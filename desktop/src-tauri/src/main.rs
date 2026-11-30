#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

#[cfg(windows)]
mod embedded_caption;
#[cfg(windows)]
mod native_runtime;
mod operator;
mod tray;
mod window_frame;

use std::sync::{
    atomic::{AtomicBool, Ordering},
    Arc,
};

use operator::{
    execute, open_in_default_browser, Invocation, Operation, OperationResult, Progress, Status,
};
use serde::{Deserialize, Serialize};
use tauri::{
    ipc::Channel, webview::NewWindowResponse, AppHandle, Manager, State, Url, WebviewUrl,
    WebviewWindow, WebviewWindowBuilder,
};
use window_frame::WorkbenchPort;

#[derive(Default)]
struct Operations(Arc<AtomicBool>);

struct Permit(Arc<AtomicBool>);

impl Drop for Permit {
    fn drop(&mut self) {
        self.0.store(false, Ordering::Release);
    }
}

impl Operations {
    fn acquire(&self) -> Result<Permit, String> {
        self.0
            .compare_exchange(false, true, Ordering::Acquire, Ordering::Relaxed)
            .map_err(|_| "已有操作正在运行，请稍后重试。".to_owned())?;
        Ok(Permit(Arc::clone(&self.0)))
    }
}

fn is_management_page(url: &Url) -> bool {
    url.scheme() == "https"
        && url.host_str() == Some("tauri.localhost")
        && url.port().is_none()
        && url.username().is_empty()
        && url.password().is_none()
        && matches!(url.path(), "/" | "/index.html")
}

fn authorize(window: &WebviewWindow) -> Result<(), String> {
    let url = window.url().map_err(|_| "无法确认管理界面来源。")?;
    if window.label() == "management" && is_management_page(&url) {
        Ok(())
    } else {
        Err("当前视图无权执行主机操作。".into())
    }
}

fn operator_path(app: &AppHandle) -> Result<std::path::PathBuf, String> {
    let path = app
        .path()
        .resource_dir()
        .map_err(|_| "无法定位安装资源。")?
        .join("edition/finboard.ps1");
    if path.is_file() {
        return Ok(path);
    }
    #[cfg(debug_assertions)]
    {
        let development =
            std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("resources/edition/finboard.ps1");
        if development.is_file() {
            return Ok(development);
        }
    }
    Err("研究版安装资源缺失，请重新安装 MSI。".into())
}

#[cfg(windows)]
enum DesktopBackend {
    Docker,
    Native(std::sync::Mutex<native_runtime::NativeRuntime>),
    Invalid(String),
}

#[cfg(windows)]
impl DesktopBackend {
    fn discover(app: &AppHandle) -> Self {
        let discover = || {
            let edition = app
                .path()
                .resource_dir()
                .map_err(|_| "desktop_native_edition_unavailable")?
                .join("edition");
            let local_data = app
                .path()
                .local_data_dir()
                .map_err(|_| "desktop_native_state_unavailable")?;
            let backend = native_runtime::NativeRuntime::discover(&edition, &local_data)?;
            #[cfg(debug_assertions)]
            if backend.is_none() {
                let source =
                    std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("resources/edition");
                return native_runtime::NativeRuntime::discover(&source, &local_data);
            }
            Ok(backend)
        };
        match discover() {
            Ok(Some(runtime)) => Self::Native(std::sync::Mutex::new(runtime)),
            Ok(None) => Self::Docker,
            Err(error) => Self::Invalid(error),
        }
    }

    fn root(&self) -> Option<std::path::PathBuf> {
        match self {
            Self::Native(runtime) => runtime
                .lock()
                .ok()
                .map(|runtime| runtime.root().to_path_buf()),
            _ => None,
        }
    }
}

fn execute_desktop(
    app: &AppHandle,
    invocation: &Invocation,
    emit: impl Fn(Progress) + Sync,
) -> Result<OperationResult, String> {
    #[cfg(windows)]
    match app.state::<DesktopBackend>().inner() {
        DesktopBackend::Native(runtime) => {
            return runtime
                .lock()
                .map_err(|_| "desktop_native_host_unavailable".to_owned())?
                .execute(invocation, emit);
        }
        DesktopBackend::Invalid(error) => return Err(error.clone()),
        DesktopBackend::Docker => {}
    }
    execute(&operator_path(app)?, invocation, emit)
}

fn desktop_native_root(app: &AppHandle) -> Option<std::path::PathBuf> {
    #[cfg(windows)]
    return app.state::<DesktopBackend>().root();
    #[cfg(not(windows))]
    {
        let _ = app;
        None
    }
}

fn with_local_webview_profile<'a, M: Manager<tauri::Wry>>(
    builder: WebviewWindowBuilder<'a, tauri::Wry, M>,
    app: &AppHandle,
) -> std::io::Result<WebviewWindowBuilder<'a, tauri::Wry, M>> {
    if let Some(root) = desktop_native_root(app) {
        return Ok(builder.data_directory(root.join("WebView2")));
    }
    if cfg!(feature = "standalone") {
        let profile = std::env::current_exe()?.with_file_name("webview2-profile");
        return Ok(builder.data_directory(dunce::simplified(&profile).to_owned()));
    }
    Ok(builder)
}

#[tauri::command]
async fn desktop_operation(
    app: AppHandle,
    window: WebviewWindow,
    operations: State<'_, Operations>,
    operation: Operation,
    on_progress: Channel<Progress>,
) -> Result<OperationResult, String> {
    authorize(&window)?;
    let _permit = operations.acquire()?;
    let invocation = Invocation::try_from(operation)?;
    let host = app.clone();
    let closes_workbench = invocation.closes_workbench();
    let removes_native_profile =
        matches!(invocation, Invocation::UninstallPurge) && desktop_native_root(&app).is_some();
    let result = tauri::async_runtime::spawn_blocking(move || {
        execute_desktop(&host, &invocation, |progress| {
            let _ = on_progress.send(progress);
        })
    })
    .await
    .map_err(|_| "本机操作意外终止，可刷新状态后重试。")??;
    if result.exit_code == 0 && closes_workbench {
        if let Some(workbench) = app.get_webview_window("research") {
            let _ = workbench.close();
        }
    }
    if result.exit_code == 0 && removes_native_profile {
        tauri::async_runtime::spawn(async move { app.exit(0) });
    }
    Ok(result)
}

fn is_workbench_origin(url: &Url, port: u16) -> bool {
    url.scheme() == "http"
        && url.host_str() == Some("127.0.0.1")
        && url.port() == Some(port)
        && url.username().is_empty()
        && url.password().is_none()
}

#[derive(Deserialize)]
#[serde(rename_all = "snake_case")]
enum WorkbenchAction {
    InApp,
    Browser,
    Address,
}

#[derive(Serialize)]
struct WorkbenchResult {
    status: Option<Status>,
    address: Option<String>,
    error: Option<String>,
}

fn workbench_url(status: &OperationResult) -> Result<Url, String> {
    let state = status
        .status
        .as_ref()
        .filter(|_| status.exit_code == 0)
        .ok_or_else(|| "无法确认研究服务状态。".to_owned())?;
    if !state.running {
        return Err("研究服务尚未就绪，请启动后重试。".into());
    }
    if state.port < 1024 {
        return Err("端口无效。".into());
    }
    Url::parse(&format!("http://127.0.0.1:{}/research", state.port))
        .map_err(|_| "端口无效。".into())
}

#[tauri::command]
async fn desktop_open_workbench(
    app: AppHandle,
    window: WebviewWindow,
    operations: State<'_, Operations>,
    workbench_port: State<'_, WorkbenchPort>,
    action: WorkbenchAction,
    appearance: Option<window_frame::DesktopAppearance>,
) -> Result<WorkbenchResult, String> {
    authorize(&window)?;
    let _permit = operations.acquire()?;
    let host = app.clone();
    let status = tauri::async_runtime::spawn_blocking(move || {
        execute_desktop(&host, &Invocation::Status, |_| {})
    })
    .await
    .map_err(|_| "无法确认研究服务状态。")??;
    let launch = async {
        let url = workbench_url(&status)?;
        match action {
            WorkbenchAction::Address => return Ok(Some(url.into())),
            WorkbenchAction::Browser => {
                tauri::async_runtime::spawn_blocking(move || open_in_default_browser(&url))
                    .await
                    .map_err(|_| "浏览器未能打开，可复制地址后重试。")??;
                return Ok(None);
            }
            WorkbenchAction::InApp => {}
        }
        show_workbench(&app, &workbench_port, url, appearance.unwrap_or_default()).await?;
        Ok(None)
    }
    .await;
    let (address, error) = match launch {
        Ok(address) => (address, None),
        Err(error) => (None, Some(error)),
    };
    Ok(WorkbenchResult {
        status: status
            .status
            .filter(|state| status.exit_code == 0 && state.port >= 1024),
        address,
        error,
    })
}

async fn show_workbench(
    app: &AppHandle,
    workbench_port: &WorkbenchPort,
    url: Url,
    appearance: window_frame::DesktopAppearance,
) -> Result<(), String> {
    let port = url.port().ok_or("端口无效。")?;
    if let Some(workbench) = app.get_webview_window("research") {
        let current = workbench.url().ok();
        let recovering = current.as_ref().is_some_and(|url| {
            url.as_str() == window_frame::WORKBENCH_UNAVAILABLE && workbench_port.get() == port
        });
        if recovering
            || current
                .as_ref()
                .is_some_and(|url| is_workbench_origin(url, port))
        {
            if recovering {
                workbench
                    .navigate(url)
                    .map_err(|_| "无法重新打开研究工作台。")?;
            }
            if workbench.is_minimized().unwrap_or(false) {
                workbench.unminimize().map_err(|_| "无法还原研究工作台。")?;
            }
            return workbench
                .set_focus()
                .map_err(|_| "无法切换到研究工作台。".into());
        }
        workbench.destroy().map_err(|_| "无法关闭旧研究工作台。")?;
    }
    let title = appearance.workbench_title();
    let frame = window_frame::initialization(
        "research",
        &url.origin().ascii_serialization(),
        Some(appearance),
    );
    #[cfg(windows)]
    let initial_url = Url::parse("about:blank").expect("static WebView startup URL");
    #[cfg(not(windows))]
    let initial_url = url.clone();
    let builder = WebviewWindowBuilder::new(app, "research", WebviewUrl::External(initial_url))
        .title(title)
        .inner_size(1240.0, 800.0)
        .min_inner_size(330.0, 240.0)
        // A plain Windows caption is also the fallback for older WebView2 runtimes.
        .decorations(true)
        .visible(!cfg!(windows))
        .use_https_scheme(true)
        .incognito(true)
        .initialization_script(frame)
        .on_navigation(move |url| {
            is_workbench_origin(url, port)
                || matches!(
                    url.as_str(),
                    "about:blank" | window_frame::WORKBENCH_UNAVAILABLE
                )
        })
        .on_new_window(|_, _| NewWindowResponse::Deny);
    let builder =
        with_local_webview_profile(builder, app).map_err(|_| "无法确定 WebView2 配置目录。")?;
    workbench_port.set(port);
    let window = builder.build().map_err(|_| {
        workbench_port.set(0);
        "无法打开研究工作台，请检查 WebView2。"
    })?;
    #[cfg(windows)]
    {
        if embedded_caption::open(&window, url).await.is_err() {
            let _ = window.destroy();
            workbench_port.set(0);
            return Err("无法初始化研究工作台窗口。".into());
        }
    }
    #[cfg(not(windows))]
    let _ = window;
    Ok(())
}

fn main() {
    #[cfg(windows)]
    if let Some(exit_code) = native_runtime::detach_if_requested() {
        std::process::exit(exit_code);
    }
    #[cfg(windows)]
    if let Some(exit_code) = native_runtime::run_if_requested() {
        std::process::exit(exit_code);
    }
    #[cfg(windows)]
    if let Some(exit_code) = native_runtime::verify_if_requested() {
        std::process::exit(exit_code);
    }
    let builder = tauri::Builder::default();
    #[cfg(windows)]
    let builder = builder.plugin(tauri_plugin_single_instance::init(|app, _, _| {
        tray::show_manager(app);
    }));

    builder
        .manage(Operations::default())
        .manage(WorkbenchPort::default())
        .on_window_event(tray::window_event)
        .invoke_handler(tauri::generate_handler![
            desktop_operation,
            desktop_open_workbench,
            window_frame::desktop_window_action
        ])
        .setup(|app| {
            #[cfg(windows)]
            app.manage(DesktopBackend::discover(app.handle()));
            tray::setup(app)?;
            let builder = WebviewWindowBuilder::from_config(app, &app.config().app.windows[0])?;
            with_local_webview_profile(builder, app.handle())?
                .initialization_script(window_frame::initialization(
                    "management",
                    "https://tauri.localhost",
                    None,
                ))
                .on_navigation(is_management_page)
                .on_new_window(|_, _| NewWindowResponse::Deny)
                .build()?;
            Ok(())
        })
        .run(tauri::generate_context!())
        .expect("FinDashboard requires the Windows WebView2 runtime");
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn management_origin_excludes_loopback_and_external_navigation() {
        assert!(is_management_page(
            &Url::parse("https://tauri.localhost/").unwrap()
        ));
        for url in [
            "https://tauri.localhost/.well-known/",
            "http://127.0.0.1:8176/",
            "https://tauri.localhost.example.test/",
            "https://tauri.localhost:8180/",
        ] {
            assert!(!is_management_page(&Url::parse(url).unwrap()));
        }
        assert!(is_workbench_origin(
            &Url::parse("http://127.0.0.1:8176/research").unwrap(),
            8176
        ));
        for url in [
            "http://127.0.0.1:8177/",
            "http://127.0.0.1.example.test:8176/",
            "http://user@127.0.0.1:8176/",
        ] {
            assert!(!is_workbench_origin(&Url::parse(url).unwrap(), 8176));
        }
    }

    #[test]
    fn browser_and_clipboard_require_current_ready_instance() {
        let mut result = OperationResult {
            exit_code: 0,
            elapsed_seconds: 0.0,
            command: String::new(),
            source: None,
            connection: None,
            workspace: None,
            status: Some(
                serde_json::from_value(serde_json::json!({
                    "docker": "linux", "installed": true, "has_instance": true,
                    "phase": "ready", "running": true, "port": 8376
                }))
                .unwrap(),
            ),
        };
        assert_eq!(
            workbench_url(&result).unwrap().as_str(),
            "http://127.0.0.1:8376/research"
        );
        result.status.as_mut().unwrap().running = false;
        assert_eq!(
            workbench_url(&result).unwrap_err(),
            "研究服务尚未就绪，请启动后重试。"
        );
        let state = result.status.as_mut().unwrap();
        state.running = true;
        state.port = 9184;
        assert_eq!(
            workbench_url(&result).unwrap().as_str(),
            "http://127.0.0.1:9184/research"
        );
        result.status.as_mut().unwrap().port = 80;
        assert_eq!(workbench_url(&result).unwrap_err(), "端口无效。");
        result.status.as_mut().unwrap().port = 9184;
        result.exit_code = 1;
        assert_eq!(
            workbench_url(&result).unwrap_err(),
            "无法确认研究服务状态。"
        );
        assert!(serde_json::from_str::<WorkbenchAction>(r#""https://example.test""#).is_err());
    }

    #[test]
    fn only_one_host_operation_runs_at_a_time() {
        let operations = Operations::default();
        let permit = operations.acquire().unwrap();
        assert!(operations.acquire().is_err());
        drop(permit);
        assert!(operations.acquire().is_ok());
    }
}
