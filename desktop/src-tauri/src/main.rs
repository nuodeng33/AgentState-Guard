//! Tauri host. Closing an active workspace keeps its owned Core in the tray.
//! Explicit quit always ends this desktop's own service, including pending retries.
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod firewall_helper;
mod sidecar;
mod supervisor;
#[cfg(windows)]
mod windows_guard;

use std::sync::Mutex;
use std::time::{Duration, Instant};
use supervisor::{Close, Host, Phase, Snapshot, State};
use tauri::{AppHandle, Manager};

#[tauri::command]
fn desktop_status(host: tauri::State<'_, Host>) -> Snapshot {
    host.state().snapshot()
}

#[tauri::command]
fn desktop_retry(host: tauri::State<'_, Host>) -> bool {
    host.state().retry()
}

#[tauri::command]
fn desktop_background(app: AppHandle) -> bool {
    #[cfg(windows)]
    if !confirm_tray(&app) {
        return false;
    }
    let status = app.state::<Host>().state().snapshot();
    status.tray_available
        && app
            .get_webview_window("main")
            .is_some_and(|w| w.hide().is_ok())
}

#[tauri::command]
fn desktop_quit(app: AppHandle) {
    app.state::<Host>().state().quit();
    app.exit(0);
}

#[cfg(windows)]
fn show(app: &AppHandle) {
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.show();
        let _ = window.unminimize();
        let _ = window.set_focus();
    }
}

#[cfg(windows)]
fn install_tray(app: &AppHandle) -> tauri::Result<()> {
    use tauri::menu::{Menu, MenuItem};
    use tauri::tray::{MouseButton, TrayIconBuilder, TrayIconEvent};
    let open = MenuItem::with_id(app, "open", "打开工作台 / Open ASG", true, None::<&str>)?;
    let quit = MenuItem::with_id(app, "quit", "退出并停止服务 / Quit ASG", true, None::<&str>)?;
    let menu = Menu::with_items(app, &[&open, &quit])?;
    if let Some(icon) = app.default_window_icon() {
        TrayIconBuilder::with_id("asg")
            .icon(icon.clone())
            .tooltip("AgentState Guard")
            .menu(&menu)
            .show_menu_on_left_click(false)
            .on_menu_event(|app, event| match event.id.as_ref() {
                "open" => show(app),
                "quit" => desktop_quit(app.clone()),
                _ => {}
            })
            .on_tray_icon_event(|tray, event| {
                if matches!(
                    event,
                    TrayIconEvent::DoubleClick {
                        button: MouseButton::Left,
                        ..
                    }
                ) {
                    show(tray.app_handle());
                }
            })
            .build(app)?;
    }
    Ok(())
}

#[cfg(windows)]
fn confirm_tray(app: &AppHandle) -> bool {
    let host = app.state::<Host>();
    let Some(tray) = app.tray_by_id("asg") else {
        return false;
    };
    let (phase, inbox) = {
        let mut state = host.state();
        (state.snapshot().core_state, state.inbox)
    };
    let state = match phase {
        Phase::Ready => match inbox {
            Some(i) => format!(
                "待处理 {} · 进行中 {} · 待验收 {}",
                i.counts.attention, i.counts.running, i.counts.review
            ),
            None => "正在读取工作进度".into(),
        },
        Phase::Starting => "正在启动本机服务".into(),
        Phase::Restarting => "服务意外中断，正在恢复".into(),
        Phase::Stopped => "服务已停止，双击打开后重试".into(),
        Phase::Conflict => "端口 8787 被占用，双击查看".into(),
    };
    // Registration alone can succeed while Explorer is unavailable. An
    // acknowledged tooltip update confirms the shell can address our icon.
    let visible = tray
        .set_tooltip(Some(format!("AgentState Guard\n{state}")))
        .is_ok();
    host.state().set_tray(visible);
    visible
}

fn monitor(app: AppHandle, data_dir: String, #[cfg(windows)] instance: windows_guard::Instance) {
    let host = app.state::<Host>();
    let config = ureq::Agent::config_builder()
        .proxy(None)
        .max_redirects(0)
        .timeout_global(Some(Duration::from_secs(2)))
        .build();
    let client = ureq::Agent::new_with_config(config);
    let mut next_read = Instant::now();
    let mut previous = None;
    loop {
        let (phase, closing) = {
            let mut state = host.state();
            if state.quitting {
                return;
            }
            state.poll(Instant::now(), &data_dir);
            (
                state.snapshot().core_state,
                std::mem::take(&mut state.closing),
            )
        };
        #[cfg(windows)]
        if instance.restore_requested() {
            show(&app);
        }
        if closing || previous != Some(phase) || Instant::now() >= next_read {
            let inbox = host.read_inbox(&client);
            host.state().update_inbox(inbox);
            next_read = Instant::now() + Duration::from_secs(5);
            #[cfg(windows)]
            confirm_tray(&app);
            previous = Some(phase);
        }
        if closing {
            let action = {
                let state = host.state();
                state.close_action(state.inbox)
            };
            match action {
                Close::Exit => {
                    desktop_quit(app.clone());
                    return;
                }
                Close::Tray if desktop_background(app.clone()) => {}
                _ => {
                    if let Some(window) = app.get_webview_window("main") {
                        let _ = window.minimize();
                    }
                }
            }
        }
        std::thread::sleep(Duration::from_millis(400));
    }
}

fn main() {
    if let Some(exit_code) = firewall_helper::run_if_requested() {
        std::process::exit(exit_code);
    }
    #[cfg(windows)]
    let instance = match windows_guard::Instance::first() {
        Ok(Some(instance)) => instance,
        Ok(None) => return,
        Err(_) => std::process::exit(1),
    };
    tauri::Builder::default()
        .plugin(tauri_plugin_shell::init())
        .manage(Host(Mutex::new(State::new(false))))
        .invoke_handler(tauri::generate_handler![
            desktop_status,
            desktop_retry,
            desktop_background,
            desktop_quit
        ])
        .setup(move |app| {
            let home = dirs_next::data_local_dir()
                .ok_or("Local application data is unavailable")?
                .join("AgentState Guard");
            std::fs::create_dir_all(&home)?;
            #[cfg(windows)]
            {
                if install_tray(app.handle()).is_ok() {
                    confirm_tray(app.handle());
                }
            }
            let handle = app.handle().clone();
            std::thread::Builder::new()
                .name("asg-core-host".into())
                .spawn(move || {
                    monitor(
                        handle,
                        home.to_string_lossy().into_owned(),
                        #[cfg(windows)]
                        instance,
                    );
                })?;
            Ok(())
        })
        .on_window_event(|window, event| {
            if window.label() != "main" {
                return;
            }
            let host = window.state::<Host>();
            match event {
                #[cfg(windows)]
                tauri::WindowEvent::CloseRequested { api, .. } => {
                    let mut state = host.state();
                    if !state.quitting {
                        api.prevent_close();
                        state.closing = true;
                    }
                }
                tauri::WindowEvent::Destroyed => host.state().quit(),
                _ => {}
            }
        })
        .build(tauri::generate_context!())
        .expect("Unable to start AgentState Guard")
        .run(|app, event| {
            if let tauri::RunEvent::Exit = event {
                app.state::<Host>().state().quit();
            }
        });
}
