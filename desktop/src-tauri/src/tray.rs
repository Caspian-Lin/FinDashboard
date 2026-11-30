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

    let show = MenuItem::with_id(app, "show-manager", "打开 FinDashboard", true, None::<&str>)?;
    let quit = MenuItem::with_id(app, "quit-research", "彻底退出", true, None::<&str>)?;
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
        let result = tauri::async_runtime::spawn_blocking(move || stop_instance(&worker_app)).await;
        if matches!(result, Ok(Ok(()))) {
            app.exit(0);
        } else {
            notify_failure(&app, "stop_failed");
        }
    });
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
    if state.docker == "missing" || state.docker == "wrong_engine" {
        return Ok(());
    }
    if state.docker != "linux" && state.runtime.as_deref() != Some("windows-native") {
        return Err("无法确认本机研究服务是否已停止。".into());
    }
    let result = execute_desktop(app, &Invocation::Stop, |_| {})?;
    if result.exit_code == 0 {
        Ok(())
    } else {
        Err("当前实例停止失败。".into())
    }
}
