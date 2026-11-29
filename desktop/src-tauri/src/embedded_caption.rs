use std::mem::size_of;
use std::ptr::null_mut;
use std::sync::mpsc;
use std::time::Duration;

use tauri::{Url, WebviewWindow};
use webview2_com::Microsoft::Web::WebView2::Win32::ICoreWebView2Settings9;
use windows_core::Interface;
use windows_sys::Win32::{
    Foundation::{HWND, LPARAM, LRESULT, POINT, RECT, WPARAM},
    Graphics::{
        Dwm::{
            DwmDefWindowProc, DwmExtendFrameIntoClientArea, DwmGetWindowAttribute,
            DWMWA_CAPTION_BUTTON_BOUNDS,
        },
        Gdi::{CombineRgn, CreateRectRgn, DeleteObject, ScreenToClient, SetWindowRgn, RGN_DIFF},
    },
    UI::{
        Controls::MARGINS,
        HiDpi::{GetDpiForWindow, GetSystemMetricsForDpi},
        Shell::{DefSubclassProc, GetWindowSubclass, RemoveWindowSubclass, SetWindowSubclass},
        WindowsAndMessaging::{
            GetClientRect, GetWindowRect, IsIconic, IsWindow, IsWindowVisible, SetWindowPos,
            HTCLOSE, HTMAXBUTTON, HTMINBUTTON, NCCALCSIZE_PARAMS, SM_CXPADDEDBORDER, SM_CYFRAME,
            SWP_FRAMECHANGED, SWP_NOACTIVATE, SWP_NOMOVE, SWP_NOSIZE, SWP_NOZORDER, WM_DPICHANGED,
            WM_NCCALCSIZE, WM_NCDESTROY, WM_NCHITTEST, WM_SIZE, WM_WINDOWPOSCHANGED,
        },
    },
};

const CAPTION_SUBCLASS: usize = 1;
const CAPTION_HEIGHT: i32 = 32;

/// The WebView owns draggable HTML regions. Its child HWND is clipped around
/// the DWM buttons so the top-level window receives their real mouse input.
pub(crate) async fn open(window: &WebviewWindow, destination: Url) -> Result<(), String> {
    let owner = window.clone();
    let (sender, receiver) = mpsc::sync_channel(1);
    window
        .with_webview(move |platform| {
            let opened = owner.show().and_then(|()| {
                let controller = platform.controller();
                let mut child: HWND = null_mut();
                let settings = unsafe {
                    controller
                        .ParentWindow((&mut child as *mut HWND).cast())
                        .and_then(|()| controller.CoreWebView2())
                        .and_then(|web| web.Settings())
                };
                if let (Ok(hwnd), Ok(settings)) = (owner.hwnd(), settings) {
                    if let Ok(regions) = settings.cast::<ICoreWebView2Settings9>() {
                        if install(hwnd.0, child) {
                            let enabled = unsafe {
                                regions
                                    .SetIsNonClientRegionSupportEnabled(true)
                                    .and_then(|()| settings.SetIsZoomControlEnabled(false))
                            };
                            if enabled.is_err() {
                                restore(hwnd.0, child);
                            }
                        }
                    }
                }
                owner.navigate(destination)
            });
            let _ = sender.send(opened);
        })
        .map_err(|error| error.to_string())?;
    tauri::async_runtime::spawn_blocking(move || receiver.recv_timeout(Duration::from_secs(8)))
        .await
        .map_err(|error| error.to_string())?
        .map_err(|error| error.to_string())?
        .map_err(|error| error.to_string())
}

pub(crate) fn sync(window: &WebviewWindow) {
    let owner = window.clone();
    let _ = window.run_on_main_thread(move || {
        let Ok(hwnd) = owner.hwnd() else { return };
        let mut child = 0;
        if !visible(hwnd.0)
            || unsafe {
                GetWindowSubclass(hwnd.0, Some(caption_window), CAPTION_SUBCLASS, &mut child)
            } == 0
        {
            return;
        }
        if let Some((width, height)) = clip_webview(hwnd.0, child as HWND) {
            let _ = owner.eval(format!("window.finboardPlaceCaption?.({width}, {height});"));
        } else {
            restore(hwnd.0, child as HWND);
            let _ = owner.eval("window.finboardPlaceCaption?.(0, 0);");
        }
    });
}

fn visible(hwnd: HWND) -> bool {
    unsafe { IsWindowVisible(hwnd) != 0 && IsIconic(hwnd) == 0 }
}

fn extend_frame(hwnd: HWND, height: i32) -> bool {
    let dpi = unsafe { GetDpiForWindow(hwnd) };
    let margins = MARGINS {
        cxLeftWidth: 0,
        cxRightWidth: 0,
        cyTopHeight: height * dpi as i32 / 96,
        cyBottomHeight: 0,
    };
    unsafe { DwmExtendFrameIntoClientArea(hwnd, &margins) >= 0 }
}

fn install(hwnd: HWND, child: HWND) -> bool {
    if !visible(hwnd) || child.is_null() || child == hwnd || !extend_frame(hwnd, CAPTION_HEIGHT) {
        return false;
    }
    if unsafe { SetWindowSubclass(hwnd, Some(caption_window), CAPTION_SUBCLASS, child as usize) }
        == 0
    {
        extend_frame(hwnd, 0);
        return false;
    }
    refresh_frame(hwnd);
    if clip_webview(hwnd, child).is_some() {
        true
    } else {
        restore(hwnd, child);
        false
    }
}

fn restore(hwnd: HWND, child: HWND) {
    unsafe {
        RemoveWindowSubclass(hwnd, Some(caption_window), CAPTION_SUBCLASS);
        SetWindowRgn(child, null_mut(), 1);
    }
    extend_frame(hwnd, 0);
    refresh_frame(hwnd);
}

fn refresh_frame(hwnd: HWND) {
    unsafe {
        SetWindowPos(
            hwnd,
            null_mut(),
            0,
            0,
            0,
            0,
            SWP_FRAMECHANGED | SWP_NOSIZE | SWP_NOMOVE | SWP_NOZORDER | SWP_NOACTIVATE,
        );
    }
}

fn caption_bounds(hwnd: HWND) -> Option<RECT> {
    let mut caption = RECT::default();
    let mut window = RECT::default();
    if !visible(hwnd)
        || unsafe {
            DwmGetWindowAttribute(
                hwnd,
                DWMWA_CAPTION_BUTTON_BOUNDS as u32,
                (&mut caption as *mut RECT).cast(),
                size_of::<RECT>() as u32,
            ) < 0
                || GetWindowRect(hwnd, &mut window) == 0
        }
    {
        return None;
    }
    Some(RECT {
        left: window.left + caption.left,
        right: window.left + caption.right,
        top: window.top + caption.top,
        bottom: window.top + caption.bottom,
    })
}

fn clip_webview(hwnd: HWND, child: HWND) -> Option<(i32, i32)> {
    let caption = caption_bounds(hwnd)?;
    let mut client = RECT::default();
    let dpi = unsafe { GetDpiForWindow(hwnd) } as i32;
    if dpi <= 0 || unsafe { IsWindow(child) == 0 || GetClientRect(child, &mut client) == 0 } {
        return None;
    }
    let mut edge = POINT {
        x: caption.left,
        y: caption.bottom,
    };
    if unsafe { ScreenToClient(child, &mut edge) } == 0
        || edge.x <= 0
        || edge.x >= client.right
        || edge.y <= 0
        || edge.y >= client.bottom
    {
        return None;
    }
    let complete = unsafe { CreateRectRgn(0, 0, client.right, client.bottom) };
    let buttons = unsafe { CreateRectRgn(edge.x, 0, client.right, edge.y) };
    let transferred = !complete.is_null()
        && !buttons.is_null()
        && unsafe {
            CombineRgn(complete, complete, buttons, RGN_DIFF) != 0
                && SetWindowRgn(child, complete, 1) != 0
        };
    if !buttons.is_null() {
        unsafe { DeleteObject(buttons) };
    }
    if !transferred && !complete.is_null() {
        unsafe { DeleteObject(complete) };
    }
    transferred.then(|| {
        let width = ((client.right - edge.x) * 96 + dpi - 1) / dpi;
        let height = (edge.y * 96 + dpi - 1) / dpi;
        (width, height)
    })
}

unsafe extern "system" fn caption_window(
    hwnd: HWND,
    message: u32,
    wparam: WPARAM,
    lparam: LPARAM,
    id: usize,
    child: usize,
) -> LRESULT {
    let mut result = 0;
    if unsafe { DwmDefWindowProc(hwnd, message, wparam, lparam, &mut result) } != 0 {
        return result;
    }
    if message == WM_NCHITTEST {
        let x = (lparam as u16 as i16) as i32;
        let y = ((lparam >> 16) as u16 as i16) as i32;
        if let Some(rect) = caption_bounds(hwnd) {
            if (rect.left..rect.right).contains(&x) && (rect.top..rect.bottom).contains(&y) {
                // Default non-client processing still drives Snap when DWM
                // declines this hit in the extended portion of the frame.
                let index = (x - rect.left) * 3 / (rect.right - rect.left);
                return [HTMINBUTTON, HTMAXBUTTON, HTCLOSE][index as usize] as LRESULT;
            }
        }
    }
    if message == WM_NCCALCSIZE && wparam != 0 && lparam != 0 {
        let frame = lparam as *mut NCCALCSIZE_PARAMS;
        let top = unsafe { (*frame).rgrc[0].top };
        unsafe { DefSubclassProc(hwnd, message, wparam, lparam) };
        let dpi = unsafe { GetDpiForWindow(hwnd) };
        if dpi > 0 {
            // Retain the resize edge and the default left, right, and bottom insets.
            unsafe {
                (*frame).rgrc[0].top = top
                    + GetSystemMetricsForDpi(SM_CYFRAME, dpi)
                    + GetSystemMetricsForDpi(SM_CXPADDEDBORDER, dpi);
            }
        }
        return 0;
    }
    if message == WM_NCDESTROY {
        unsafe { RemoveWindowSubclass(hwnd, Some(caption_window), id) };
    }
    let result = unsafe { DefSubclassProc(hwnd, message, wparam, lparam) };
    if message == WM_DPICHANGED {
        extend_frame(hwnd, CAPTION_HEIGHT);
    }
    if matches!(message, WM_SIZE | WM_WINDOWPOSCHANGED | WM_DPICHANGED) && visible(hwnd) {
        clip_webview(hwnd, child as HWND);
    }
    result
}
