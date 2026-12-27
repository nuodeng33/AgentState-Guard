//! Own the bundled Core process and its descendants. Only the desktop may
//! replace this handle. Other applications on the same port are never adopted.
use std::fs::{File, OpenOptions};
use std::path::PathBuf;
use std::process::{Child, Command, Stdio};

pub const SIDECAR_PORT: u16 = 8787;
const SIDECAR_HOST: &str = "127.0.0.1";
#[cfg(windows)]
const CREATE_NO_WINDOW: u32 = 0x0800_0000;

pub struct Sidecar {
    child: Child,
    #[cfg(windows)]
    job: crate::windows_guard::Job,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Listener {
    Absent,
    Owned,
    Conflict,
}

pub fn port_is_free() -> bool {
    #[cfg(windows)]
    return matches!(crate::windows_guard::listener(), Ok(None));
    #[cfg(not(windows))]
    return std::net::TcpListener::bind((SIDECAR_HOST, SIDECAR_PORT)).is_ok();
}

impl Sidecar {
    pub fn alive(&mut self) -> bool {
        matches!(self.child.try_wait(), Ok(None))
    }

    pub fn listener(&self) -> Listener {
        #[cfg(windows)]
        return match crate::windows_guard::listener() {
            Ok(None) => Listener::Absent,
            Ok(Some(pid)) if self.job.owns(pid) => Listener::Owned,
            _ => Listener::Conflict,
        };
        #[cfg(not(windows))]
        return if port_is_free() {
            Listener::Absent
        } else {
            Listener::Owned
        };
    }
}

#[cfg(not(windows))]
impl Drop for Sidecar {
    fn drop(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

fn open_sidecar_logs(data_dir: &str) -> Result<(File, File), String> {
    let log_dir = PathBuf::from(data_dir).join("logs");
    std::fs::create_dir_all(&log_dir)
        .map_err(|e| format!("Failed to create sidecar log directory: {}", e))?;
    let log_path = log_dir.join("sidecar.log");
    let stdout = OpenOptions::new()
        .create(true)
        .append(true)
        .open(&log_path)
        .map_err(|e| format!("Failed to open sidecar log: {}", e))?;
    let stderr = stdout
        .try_clone()
        .map_err(|e| format!("Failed to clone sidecar log handle: {}", e))?;
    Ok((stdout, stderr))
}

pub(crate) fn configure_no_window(command: &mut Command) {
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        command.creation_flags(CREATE_NO_WINDOW);
    }
}

/// Resolve the sidecar binary relative to the current executable,
/// not the working directory. This works whether the app is run
/// from a build directory, an artifact download, or an MSI install.
fn resolve_sidecar() -> Result<PathBuf, String> {
    let exe_dir = std::env::current_exe()
        .map_err(|e| format!("Failed to get executable path: {}", e))?
        .parent()
        .ok_or_else(|| "Executable has no parent directory".to_string())?
        .to_path_buf();

    // On Windows Tauri 2 appends the target triple to externalBin names.
    // Try the triple-suffixed variant first, then the plain name.
    let candidates: &[&str] = if cfg!(target_os = "windows") {
        &[
            "agentguard-sidecar-x86_64-pc-windows-msvc.exe",
            "agentguard-sidecar.exe",
        ]
    } else if cfg!(target_os = "macos") {
        &[
            "agentguard-sidecar-aarch64-apple-darwin",
            "agentguard-sidecar-x86_64-apple-darwin",
            "agentguard-sidecar",
        ]
    } else {
        &[
            "agentguard-sidecar-x86_64-unknown-linux-gnu",
            "agentguard-sidecar",
        ]
    };

    for name in candidates {
        let path = exe_dir.join(name);
        if path.exists() {
            eprintln!("[sidecar] resolved: {}", path.display());
            return Ok(path);
        }
    }

    // Diagnostic: list the directory contents
    eprintln!("[sidecar] ERROR: not found in {}", exe_dir.display());
    if let Ok(entries) = std::fs::read_dir(&exe_dir) {
        for entry in entries.flatten() {
            eprintln!("[sidecar]   {}", entry.file_name().to_string_lossy());
        }
    }

    Err(format!("Sidecar binary not found in {}", exe_dir.display()))
}

pub fn spawn(data_dir: &str) -> Result<Sidecar, String> {
    let sidecar_path = resolve_sidecar()?;
    let desktop_executable = std::env::current_exe()
        .and_then(|path| path.canonicalize())
        .map_err(|e| format!("Failed to resolve desktop executable: {}", e))?;
    let (stdout, stderr) = open_sidecar_logs(data_dir)?;
    let mut command = Command::new(&sidecar_path);
    command
        .arg("--directory")
        .arg(data_dir)
        .arg("serve")
        .arg("--host")
        .arg(SIDECAR_HOST)
        .arg("--port")
        .arg(SIDECAR_PORT.to_string())
        .env("ASG_DESKTOP_EXECUTABLE", desktop_executable)
        .stdout(Stdio::from(stdout))
        .stderr(Stdio::from(stderr));

    #[cfg(windows)]
    let job = {
        use std::os::windows::process::CommandExt;
        use windows_sys::Win32::System::Threading::CREATE_SUSPENDED;
        command.creation_flags(CREATE_NO_WINDOW | CREATE_SUSPENDED);
        crate::windows_guard::Job::new().map_err(|e| format!("Cannot own Core: {e}"))?
    };
    #[allow(unused_mut)]
    let mut child = command
        .spawn()
        .map_err(|e| format!("Cannot start Core: {e}"))?;
    #[cfg(windows)]
    if let Err(e) = job.start_suspended_child(&child) {
        // No taskkill or PID traversal: only the handle returned by spawn().
        let _ = child.kill();
        let _ = child.wait();
        return Err(format!("Cannot start owned Core: {e}"));
    }
    Ok(Sidecar {
        child,
        #[cfg(windows)]
        job,
    })
}
