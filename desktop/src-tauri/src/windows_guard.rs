//! Scope the desktop's lifetime to its own sidecar and descendants.
//! The PyInstaller bootloader and the process listening on 8787 have different PIDs.
use std::{
    io,
    mem::size_of,
    os::windows::io::{AsRawHandle, FromRawHandle, OwnedHandle},
    process::Child,
    ptr::null,
};
use windows_sys::Win32::{
    Foundation::{
        GetLastError, ERROR_ALREADY_EXISTS, ERROR_INSUFFICIENT_BUFFER, HANDLE,
        INVALID_HANDLE_VALUE, WAIT_OBJECT_0,
    },
    NetworkManagement::IpHelper::{
        GetExtendedTcpTable, MIB_TCPROW_OWNER_PID, TCP_TABLE_OWNER_PID_LISTENER,
    },
    Networking::WinSock::AF_INET,
    System::{
        Diagnostics::ToolHelp::{
            CreateToolhelp32Snapshot, Thread32First, Thread32Next, TH32CS_SNAPTHREAD, THREADENTRY32,
        },
        JobObjects::{
            AssignProcessToJobObject, CreateJobObjectW, IsProcessInJob,
            JobObjectExtendedLimitInformation, SetInformationJobObject,
            JOBOBJECT_EXTENDED_LIMIT_INFORMATION, JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
        },
        Threading::{
            CreateEventW, GetProcessIdOfThread, OpenProcess, OpenThread, ResumeThread, SetEvent,
            WaitForSingleObject, PROCESS_QUERY_LIMITED_INFORMATION,
            THREAD_QUERY_LIMITED_INFORMATION, THREAD_SUSPEND_RESUME,
        },
    },
};

use super::sidecar::SIDECAR_PORT;

// All handles passed here are newly opened, non-inherited kernel handles.
fn own(handle: HANDLE) -> io::Result<OwnedHandle> {
    if handle.is_null() || handle == INVALID_HANDLE_VALUE {
        return Err(io::Error::last_os_error());
    }
    // SAFETY: the kernel handed ownership to this process. OwnedHandle closes it exactly once.
    Ok(unsafe { OwnedHandle::from_raw_handle(handle) })
}

pub struct Instance(OwnedHandle);

impl Instance {
    pub fn first() -> io::Result<Option<Self>> {
        // Local\ limits the notification to one Windows session. No arguments,
        // target URLs, or application data cross between processes.
        let name = windows_sys::core::w!("Local\\AgentStateGuard.Desktop.Restore.1");
        Self::using_name(name)
    }

    fn using_name(name: windows_sys::core::PCWSTR) -> io::Result<Option<Self>> {
        unsafe {
            let raw = CreateEventW(null(), 0, 0, name);
            let existing = GetLastError() == ERROR_ALREADY_EXISTS;
            let handle = own(raw)?;
            if existing {
                if SetEvent(handle.as_raw_handle()) == 0 {
                    return Err(io::Error::last_os_error());
                }
                return Ok(None);
            }
            Ok(Some(Self(handle)))
        }
    }

    pub fn restore_requested(&self) -> bool {
        unsafe { WaitForSingleObject(self.0.as_raw_handle(), 0) == WAIT_OBJECT_0 }
    }
}

pub struct Job(OwnedHandle);

impl Job {
    pub fn new() -> io::Result<Self> {
        let mut limits = JOBOBJECT_EXTENDED_LIMIT_INFORMATION::default();
        limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
        unsafe {
            let job = own(CreateJobObjectW(null(), null()))?;
            if SetInformationJobObject(
                job.as_raw_handle(),
                JobObjectExtendedLimitInformation,
                (&limits as *const JOBOBJECT_EXTENDED_LIMIT_INFORMATION).cast(),
                size_of::<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>() as u32,
            ) == 0
            {
                return Err(io::Error::last_os_error());
            }
            Ok(Self(job))
        }
    }

    /// Attach before the bootloader can start an unowned child. Stable Rust's
    /// Command API exposes the child handle but not its primary thread handle.
    pub fn start_suspended_child(&self, child: &Child) -> io::Result<()> {
        unsafe {
            if AssignProcessToJobObject(self.0.as_raw_handle(), child.as_raw_handle()) == 0 {
                return Err(io::Error::last_os_error());
            }
            let snapshot = own(CreateToolhelp32Snapshot(TH32CS_SNAPTHREAD, 0))?;
            let mut entry = THREADENTRY32 {
                dwSize: size_of::<THREADENTRY32>() as u32,
                ..Default::default()
            };
            let mut present = Thread32First(snapshot.as_raw_handle(), &mut entry);
            while present != 0 {
                if entry.th32OwnerProcessID == child.id() {
                    let thread = own(OpenThread(
                        THREAD_QUERY_LIMITED_INFORMATION | THREAD_SUSPEND_RESUME,
                        0,
                        entry.th32ThreadID,
                    ))?;
                    if GetProcessIdOfThread(thread.as_raw_handle()) != child.id()
                        || ResumeThread(thread.as_raw_handle()) != 1
                    {
                        return Err(io::Error::other("Could not start the assigned sidecar"));
                    }
                    return Ok(());
                }
                present = Thread32Next(snapshot.as_raw_handle(), &mut entry);
            }
            Err(io::Error::last_os_error())
        }
    }

    pub fn owns(&self, pid: u32) -> bool {
        unsafe {
            let Ok(process) = own(OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, pid)) else {
                return false;
            };
            let mut belongs = 0;
            IsProcessInJob(
                process.as_raw_handle(),
                self.0.as_raw_handle(),
                &mut belongs,
            ) != 0
                && belongs != 0
        }
    }
}

/// A foreign or ambiguous listener must never become the WebView's server.
pub fn listener() -> io::Result<Option<u32>> {
    listener_at(SIDECAR_PORT)
}

fn listener_at(port: u16) -> io::Result<Option<u32>> {
    let mut bytes = 4096u32;
    for _ in 0..3 {
        let mut table = vec![0u32; (bytes as usize).div_ceil(4)];
        let status = unsafe {
            GetExtendedTcpTable(
                table.as_mut_ptr().cast(),
                &mut bytes,
                0,
                AF_INET as u32,
                TCP_TABLE_OWNER_PID_LISTENER,
                0,
            )
        };
        match status {
            ERROR_INSUFFICIENT_BUFFER if (4..=4_194_304).contains(&bytes) => continue,
            0 => {}
            code => return Err(io::Error::from_raw_os_error(code as i32)),
        }
        let count = table[0] as usize;
        if count > (table.len() - 1) * 4 / size_of::<MIB_TCPROW_OWNER_PID>() {
            break;
        }
        // SAFETY: MIB_TCPTABLE_OWNER_PID consists of a DWORD count followed by
        // DWORD-aligned rows. The row count was checked against the allocation.
        let rows = unsafe {
            std::slice::from_raw_parts(table[1..].as_ptr().cast::<MIB_TCPROW_OWNER_PID>(), count)
        };
        return loopback_owner(rows, port);
    }
    Err(io::Error::other("Cannot resolve the Core listener"))
}

fn loopback_owner(rows: &[MIB_TCPROW_OWNER_PID], port: u16) -> io::Result<Option<u32>> {
    let mut owner = None;
    for row in rows {
        if u16::from_be(row.dwLocalPort as u16) != port {
            continue;
        }
        if row.dwLocalAddr.to_ne_bytes() != [127, 0, 0, 1] || owner.is_some() {
            return Err(io::Error::other("Core port already in use"));
        }
        owner = Some(row.dwOwningPid);
    }
    Ok(owner)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::net::TcpListener;
    use std::os::windows::process::CommandExt;
    use std::process::{Command, Stdio};
    use std::time::{Duration, Instant};
    use windows_sys::Win32::System::Threading::{CREATE_NO_WINDOW, CREATE_SUSPENDED};

    #[test]
    fn second_launch_posts_one_restore_event_instead_of_opening_another_core() {
        let name = format!("Local\\ASG.tray.test.{}\0", std::process::id())
            .encode_utf16()
            .collect::<Vec<_>>();
        let original = Instance::using_name(name.as_ptr()).unwrap().unwrap();
        assert!(!original.restore_requested());
        assert!(Instance::using_name(name.as_ptr()).unwrap().is_none());
        assert!(original.restore_requested());
        assert!(!original.restore_requested());
        drop(original);
        assert!(Instance::using_name(name.as_ptr()).unwrap().is_some());
    }

    fn test_process(role: &str) -> Command {
        let mut child = Command::new(std::env::current_exe().unwrap());
        child
            .args([
                "--exact",
                "windows_guard::tests::hidden_listener_fixture",
                "--nocapture",
            ])
            .env("ASG_WINDOWS_FIXTURE", role)
            .creation_flags(CREATE_NO_WINDOW);
        child
    }

    #[test]
    fn hidden_listener_fixture() {
        // Model the PyInstaller bootloader: the serving process is a descendant.
        match std::env::var("ASG_WINDOWS_FIXTURE").as_deref() {
            Ok("wrapper") => {
                test_process("server").status().unwrap();
            }
            Ok("server") => {
                let listener = TcpListener::bind(("127.0.0.1", 0)).unwrap();
                println!("\nASG_LISTENER:{}", listener.local_addr().unwrap().port());
                std::thread::sleep(Duration::from_secs(30));
            }
            _ => {}
        }
    }

    #[test]
    fn job_tracks_the_serving_child_and_never_adopts_a_foreign_listener() {
        use std::io::{BufRead, BufReader};
        let job = Job::new().unwrap();
        let foreign = TcpListener::bind(("127.0.0.1", 0)).unwrap();
        let foreign_port = foreign.local_addr().unwrap().port();
        assert_eq!(listener_at(foreign_port).unwrap(), Some(std::process::id()));
        assert!(!job.owns(std::process::id()));
        let mut child = test_process("wrapper")
            .creation_flags(CREATE_NO_WINDOW | CREATE_SUSPENDED)
            .stdout(Stdio::piped())
            .spawn()
            .unwrap();
        if let Err(err) = job.start_suspended_child(&child) {
            let _ = child.kill();
            panic!("Failed to own test process: {err}");
        }
        let pipe = child.stdout.take().unwrap();
        let (tx, rx) = std::sync::mpsc::channel();
        std::thread::spawn(move || {
            for line in BufReader::new(pipe).lines().map_while(Result::ok) {
                if let Some(port) = line.trim().strip_prefix("ASG_LISTENER:") {
                    let _ = tx.send(port.parse::<u16>().unwrap());
                    break;
                }
            }
        });
        let port = rx.recv_timeout(Duration::from_secs(10)).unwrap();
        let pid = listener_at(port).unwrap().unwrap();
        assert_ne!(pid, child.id());
        assert!(job.owns(child.id()));
        assert!(job.owns(pid));
        child.kill().unwrap();
        child.wait().unwrap();
        assert_eq!(listener_at(port).unwrap(), Some(pid));
        drop(job);
        let deadline = Instant::now() + Duration::from_secs(5);
        while listener_at(port).unwrap().is_some() && Instant::now() < deadline {
            std::thread::sleep(Duration::from_millis(25));
        }
        assert!(listener_at(port).unwrap().is_none());
        assert_eq!(listener_at(foreign_port).unwrap(), Some(std::process::id()));
    }

    #[test]
    fn rejects_unverified_bindings_and_multiple_listeners() {
        let row = MIB_TCPROW_OWNER_PID {
            dwLocalAddr: u32::from_ne_bytes([127, 0, 0, 1]),
            dwLocalPort: 8787u16.to_be() as u32,
            dwOwningPid: 27,
            ..Default::default()
        };
        assert_eq!(loopback_owner(&[row], 8787).unwrap(), Some(27));
        assert_eq!(loopback_owner(&[row], 8788).unwrap(), None);
        assert!(loopback_owner(&[row, row], 8787).is_err());
        let wildcard = MIB_TCPROW_OWNER_PID {
            dwLocalAddr: 0,
            ..row
        };
        assert!(loopback_owner(&[wildcard], 8787).is_err());
    }
}
