use std::sync::atomic::{AtomicU16, Ordering};

use tauri::{Manager, WebviewWindow};

pub(crate) const WORKBENCH_UNAVAILABLE: &str = "https://tauri.localhost/workbench-unavailable.html";

#[derive(Default)]
pub(crate) struct WorkbenchPort(AtomicU16);

impl WorkbenchPort {
    pub(crate) fn get(&self) -> u16 {
        self.0.load(Ordering::Relaxed)
    }

    pub(crate) fn set(&self, port: u16) {
        self.0.store(port, Ordering::Relaxed);
    }
}

#[derive(Debug, Default, PartialEq, serde::Deserialize, serde::Serialize)]
#[serde(rename_all = "lowercase")]
enum DesktopTheme {
    #[default]
    Dark,
    Light,
}

#[derive(Debug, Default, PartialEq, serde::Deserialize, serde::Serialize)]
#[serde(rename_all = "lowercase")]
enum DesktopLanguage {
    #[default]
    Zh,
    En,
}

#[derive(Debug, Default, PartialEq, serde::Deserialize, serde::Serialize)]
pub(crate) struct DesktopAppearance {
    theme: DesktopTheme,
    language: DesktopLanguage,
}

impl DesktopAppearance {
    pub(crate) fn workbench_title(&self) -> &'static str {
        match self.language {
            DesktopLanguage::Zh => "FinDashboard 研究工作台",
            DesktopLanguage::En => "FinDashboard Research Workspace",
        }
    }
}

pub(crate) fn initialization(
    window: &str,
    origin: &str,
    appearance: Option<DesktopAppearance>,
) -> String {
    let args = serde_json::json!({
        "window": window,
        "origin": origin,
        "recovery": (window == "research").then_some(WORKBENCH_UNAVAILABLE),
        "recoveryAppearance": appearance,
        "stylesheet": include_str!("../../ui/window-frame.css"),
    });
    format!("({})({args});", include_str!("../../ui/window-frame.js"))
}

#[derive(serde::Deserialize)]
#[serde(rename_all = "snake_case")]
pub(crate) enum WindowAction {
    IsMaximized,
    Minimize,
    ToggleMaximize,
    Close,
    StartDragging,
    GetCloseToTray,
    SetCloseToTray,
    SetQuitOnClose,
}

#[tauri::command]
pub(crate) async fn desktop_window_action(
    window: WebviewWindow,
    action: WindowAction,
) -> Result<Option<bool>, String> {
    crate::authorize(&window)?;

    if matches!(
        action,
        WindowAction::GetCloseToTray | WindowAction::SetCloseToTray | WindowAction::SetQuitOnClose
    ) {
        let preference = window.state::<crate::tray::ClosePreference>();
        if !matches!(action, WindowAction::GetCloseToTray) {
            preference.set(matches!(action, WindowAction::SetCloseToTray))?;
        }
        return Ok(Some(preference.get()));
    }

    perform_window_action(&window, action).map_err(|_| "窗口操作未完成。".into())
}

pub(crate) fn perform_window_action(
    window: &WebviewWindow,
    action: WindowAction,
) -> tauri::Result<Option<bool>> {
    // Tauri 注入调用方窗口。请求参数只指定动作，无法指定目标窗口。
    match action {
        WindowAction::IsMaximized => window.is_maximized().map(Some),
        WindowAction::Minimize => window.minimize().map(|_| None),
        WindowAction::ToggleMaximize => window.is_maximized().and_then(|maximized| {
            if maximized {
                window.unmaximize().map(|_| Some(false))
            } else {
                window.maximize().map(|_| Some(true))
            }
        }),
        WindowAction::Close => window.close().map(|_| None),
        WindowAction::StartDragging => window.start_dragging().map(|_| None),
        WindowAction::GetCloseToTray
        | WindowAction::SetCloseToTray
        | WindowAction::SetQuitOnClose => unreachable!(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn recovery_appearance_only_accepts_desktop_themes_and_languages() {
        let prefs: DesktopAppearance =
            serde_json::from_str(r#"{"theme":"light","language":"en"}"#).unwrap();
        assert_eq!(prefs.theme, DesktopTheme::Light);
        assert_eq!(prefs.language, DesktopLanguage::En);
        assert_eq!(prefs.workbench_title(), "FinDashboard Research Workspace");
        assert_eq!(DesktopAppearance::default().theme, DesktopTheme::Dark);
        assert_eq!(DesktopAppearance::default().language, DesktopLanguage::Zh);
        assert!(
            serde_json::from_str::<DesktopAppearance>(r#"{"theme":"custom","language":"en"}"#)
                .is_err()
        );
        assert!(
            serde_json::from_str::<DesktopAppearance>(r#"{"theme":"light","language":"fr"}"#)
                .is_err()
        );
    }
}
