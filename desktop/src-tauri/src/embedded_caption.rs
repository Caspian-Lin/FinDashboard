use std::sync::mpsc;
use std::time::Duration;

use tauri::{Url, WebviewWindow};
use webview2_com::{
    take_pwstr,
    Microsoft::Web::WebView2::Win32::{ICoreWebView2, ICoreWebView2Settings9},
    WebMessageReceivedEventHandler,
};
use windows_core::{w, Interface, PWSTR};

use crate::window_frame::{perform_window_action, WindowAction, WORKBENCH_UNAVAILABLE};

pub(crate) async fn open(window: &WebviewWindow, destination: Url) -> Result<(), String> {
    let owner = window.clone();
    let port = destination.port().ok_or("研究服务端口无效。")?;
    let (sender, receiver) = mpsc::sync_channel(1);
    window
        .with_webview(move |platform| {
            if let Ok(web) = unsafe { platform.controller().CoreWebView2() } {
                if let Ok(token) = enable_controls(&web, owner.clone(), port) {
                    if owner.set_decorations(false).is_err() {
                        let _ = unsafe { web.remove_WebMessageReceived(token) };
                    }
                }
            }
            let opened = owner.navigate(destination).and_then(|()| owner.show());
            let _ = sender.send(opened);
        })
        .map_err(|error| error.to_string())?;
    tauri::async_runtime::spawn_blocking(move || receiver.recv_timeout(Duration::from_secs(8)))
        .await
        .map_err(|error| error.to_string())?
        .map_err(|error| error.to_string())?
        .map_err(|error| error.to_string())
}

fn enable_controls(
    web: &ICoreWebView2,
    owner: WebviewWindow,
    port: u16,
) -> windows_core::Result<i64> {
    let settings = unsafe { web.Settings() }?.cast::<ICoreWebView2Settings9>()?;
    unsafe { settings.SetIsNonClientRegionSupportEnabled(true) }?;
    let handler = WebMessageReceivedEventHandler::create(Box::new(move |web, args| {
        let (Some(web), Some(args)) = (web, args) else {
            return Ok(());
        };
        let mut message = PWSTR::null();
        unsafe { args.TryGetWebMessageAsString(&mut message) }?;
        let action = match take_pwstr(message).as_str() {
            "finboard-window:is_maximized" => WindowAction::IsMaximized,
            "finboard-window:minimize" => WindowAction::Minimize,
            "finboard-window:toggle_maximize" => WindowAction::ToggleMaximize,
            "finboard-window:close" => WindowAction::Close,
            _ => return Ok(()),
        };

        let mut source = PWSTR::null();
        unsafe { args.Source(&mut source) }?;
        let source = take_pwstr(source);
        if source != WORKBENCH_UNAVAILABLE
            && !Url::parse(&source).is_ok_and(|url| crate::is_workbench_origin(&url, port))
        {
            return Ok(());
        }
        // This dispatch can only affect the workbench that owns the WebView.
        // Management commands retain their separate Tauri capability.
        let reply = match perform_window_action(&owner, action) {
            Ok(Some(true)) => w!("finboard-window:maximized"),
            Ok(Some(false)) => w!("finboard-window:normal"),
            Ok(None) => return Ok(()),
            Err(_) => w!("finboard-window:failed"),
        };
        unsafe { web.PostWebMessageAsString(reply) }
    }));
    let mut token = 0;
    unsafe { web.add_WebMessageReceived(&handler, &mut token) }?;
    Ok(token)
}
