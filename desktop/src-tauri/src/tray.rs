use std::{fs, path::PathBuf, sync::Mutex};

use tauri::{
    menu::{Menu, MenuItem},
    tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent},
    App, AppHandle, Manager, Window, WindowEvent,
};

use crate::{desktop_native_root, execute_desktop, Invocation, Operations};

pub(crate) struct ClosePreference {
    path: PathBuf,
    to_tray: Mutex<bool>,
}

impl ClosePreference {
    fn load(path: PathBuf) -> Self {
        let to_tray = fs::read_to_string(&path)
            .as_deref()
            .unwrap_or_default()
            .trim()
            != "quit";
        Self {
            path,
            to_tray: Mutex::new(to_tray),
        }
    }

    pub(crate) fn get(&self) -> bool {
        *self.to_tray.lock().expect("close preference lock")
    }

    pub(crate) fn set(&self, to_tray: bool) -> Result<(), String> {
        let mut current = self.to_tray.lock().expect("close preference lock");
        let save = || -> std::io::Result<()> {
            if let Some(directory) = self.path.parent() {
                fs::create_dir_all(directory)?;
            }
            let staged = self
                .path
                .with_extension(format!("{}.tmp", std::process::id()));
            fs::write(&staged, if to_tray { "tray" } else { "quit" })?;
            let result = fs::rename(&staged, &self.path);
            if result.is_err() {
                let _ = fs::remove_file(staged);
            }
            result
        };
        save().map_err(|_| "无法保存关闭行为设置。".to_owned())?;
        *current = to_tray;
        Ok(())
    }
}

pub(crate) fn setup(app: &App) -> tauri::Result<()> {
    let root = match desktop_native_root(app.handle()) {
        Some(root) => root,
        None => app.path().app_config_dir()?,
    };
    let preference = ClosePreference::load(root.join("close-behavior"));
    app.manage(preference);

    let show = MenuItem::with_id(
        app,
        "show-manager",
        "打开 FinDashboard / Open",
        true,
        None::<&str>,
    )?;
    let quit = MenuItem::with_id(
        app,
        "quit-research",
        "彻底退出 / Quit and stop service",
        true,
        None::<&str>,
    )?;
    let menu = Menu::with_items(app, &[&show, &quit])?;
    let mut tray = TrayIconBuilder::with_id("research-manager")
        .tooltip("FinDashboard Research")
        .menu(&menu)
        .show_menu_on_left_click(false)
        .on_menu_event(|app, event| match event.id().as_ref() {
            "show-manager" => show_manager(app),
            "quit-research" => request_quit(app),
            _ => {}
        })
        .on_tray_icon_event(|tray, event| {
            if matches!(
                event,
                TrayIconEvent::Click {
                    button: MouseButton::Left,
                    button_state: MouseButtonState::Up,
                    ..
                }
            ) {
                show_manager(tray.app_handle());
            }
        });
    if let Some(icon) = app.default_window_icon() {
        tray = tray.icon(icon.clone());
    }
    tray.build(app)?;
    Ok(())
}

pub(crate) fn window_event(window: &Window, event: &WindowEvent) {
    if window.label() != "management" {
        return;
    }
    if let WindowEvent::CloseRequested { api, .. } = event {
        api.prevent_close();
        let app = window.app_handle();
        if app.state::<ClosePreference>().get() {
            let _ = window.hide();
        } else {
            request_quit(app);
        }
    }
}

pub(crate) fn show_manager(app: &AppHandle) {
    if let Some(manager) = app.get_webview_window("management") {
        let _ = manager.show();
        let _ = manager.unminimize();
        let _ = manager.set_focus();
    }
}

fn notify_failure(app: &AppHandle, event: &'static str) {
    show_manager(app);
    if let Some(manager) = app.get_webview_window("management") {
        let _ = manager.eval(format!("window.finboardDesktopQuitFailed?.('{event}');"));
    }
}

fn request_quit(app: &AppHandle) {
    let operations = app.state::<Operations>();
    let Ok(permit) = operations.acquire() else {
        notify_failure(app, "busy");
        return;
    };

    let app = app.clone();
    tauri::async_runtime::spawn(async move {
        let _permit = permit;
        let worker_app = app.clone();
        let result = tauri::async_runtime::spawn_blocking(move || {
            if !confirm_quit(&worker_app) {
                return Ok(false);
            }
            stop_instance(&worker_app)?;
            Ok::<bool, String>(true)
        })
        .await;
        match result {
            Ok(Ok(true)) => app.exit(0),
            Ok(Ok(false)) => {}
            _ => notify_failure(&app, "stop_failed"),
        }
    });
}

#[cfg(any(windows, test))]
fn quit_warning(active: Option<usize>) -> Option<String> {
    let status = match active {
        Some(0) => return None,
        Some(count) => format!(
            "还有 {count} 个后台任务在执行或排队。\nBackground jobs running or queued: {count}."
        ),
        None => "无法确认后台任务状态。\nCould not check background jobs.".to_owned(),
    };
    Some(format!(
        "{status}\n\n退出会停止本机研究服务。重开后请在任务中心核对进度。确定退出吗？\n\
         Quitting stops the local service. Check your jobs after restarting. Quit now?"
    ))
}

#[test]
fn quitting_requires_confirmation_when_jobs_are_active_or_unknown() {
    assert!(quit_warning(Some(0)).is_none());
    let active = quit_warning(Some(3)).unwrap();
    assert!(active.contains("3 个后台任务") && active.contains("queued: 3"));
    let unknown = quit_warning(None).unwrap();
    assert!(unknown.contains("无法确认") && unknown.contains("Could not check"));
    for warning in [active, unknown] {
        assert!(warning.contains("任务中心") && warning.contains("stops the local service"));
    }
}

#[cfg(windows)]
fn confirm_quit(app: &AppHandle) -> bool {
    use windows_sys::Win32::UI::WindowsAndMessaging::{
        MessageBoxW, IDYES, MB_DEFBUTTON2, MB_ICONWARNING, MB_SETFOREGROUND, MB_YESNO,
    };

    let Some(message) = quit_warning(crate::desktop_active_research_jobs(app)) else {
        return true;
    };
    show_manager(app);
    let owner = app
        .get_webview_window("management")
        .and_then(|window| window.hwnd().ok());
    let title: Vec<u16> = "退出 / Quit FinDashboard"
        .encode_utf16()
        .chain([0])
        .collect();
    let message: Vec<u16> = message.encode_utf16().chain([0]).collect();
    let answer = unsafe {
        MessageBoxW(
            owner.map_or(std::ptr::null_mut(), |window| window.0),
            message.as_ptr(),
            title.as_ptr(),
            MB_YESNO | MB_ICONWARNING | MB_DEFBUTTON2 | MB_SETFOREGROUND,
        )
    };
    answer == IDYES
}

#[cfg(not(windows))]
fn confirm_quit(_app: &AppHandle) -> bool {
    true
}

fn stop_instance(app: &AppHandle) -> Result<(), String> {
    let result = execute_desktop(app, &Invocation::Status, |_| {})?;
    let state = result
        .status
        .filter(|_| result.exit_code == 0)
        .ok_or("无法读取当前实例状态。")?;
    if !state.installed {
        return Ok(());
    }
    let result = execute_desktop(app, &Invocation::Stop, |_| {})?;
    if result.exit_code == 0 {
        Ok(())
    } else {
        Err("当前实例停止失败。".into())
    }
}
