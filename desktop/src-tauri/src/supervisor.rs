//! The supervisor can restart Core, never a model turn. Reconciliation and all
//! dispatch decisions belong to the journal in Core.
use crate::sidecar::{self, Listener, Sidecar};
use serde::{Deserialize, Serialize};
use std::sync::Mutex;
use std::time::{Duration, Instant};

const DELAYS: [u64; 3] = [1, 3, 8];
const STARTUP_TIMEOUT: Duration = Duration::from_secs(120);
const STABLE_UPTIME: Duration = Duration::from_secs(300);

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum Phase {
    Starting,
    Ready,
    Restarting,
    Stopped,
    Conflict,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
pub struct Snapshot {
    pub tray_available: bool,
    pub core_state: Phase,
    pub restart_count: u32,
    pub background_count: Option<u32>,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "UPPERCASE")]
pub struct Counts {
    pub attention: u32,
    pub running: u32,
    pub review: u32,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Deserialize)]
pub struct Inbox {
    pub background_count: u32,
    pub counts: Counts,
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Close {
    Exit,
    Tray,
    Minimize,
}

pub struct State {
    process: Option<Sidecar>,
    status: Snapshot,
    failures: usize,
    next_start: Instant,
    started: Instant,
    pub quitting: bool,
    pub closing: bool,
    pub inbox: Option<Inbox>,
}

impl State {
    pub fn new(tray_available: bool) -> Self {
        let now = Instant::now();
        Self {
            process: None,
            status: Snapshot {
                tray_available,
                core_state: Phase::Starting,
                restart_count: 0,
                background_count: None,
            },
            failures: 0,
            next_start: now,
            started: now,
            quitting: false,
            closing: false,
            inbox: None,
        }
    }

    #[cfg(windows)]
    pub fn set_tray(&mut self, available: bool) {
        self.status.tray_available = available;
    }

    pub fn quit(&mut self) {
        // Mark the stop before releasing the job, including while waiting for a retry.
        self.quitting = true;
        self.status.core_state = Phase::Stopped;
        self.process = None;
    }

    fn failed(&mut self, now: Instant) {
        self.process = None;
        if let Some(&seconds) = DELAYS.get(self.failures) {
            self.next_start = now + Duration::from_secs(seconds);
            self.status.core_state = Phase::Restarting;
            self.failures += 1;
        } else {
            self.status.core_state = Phase::Stopped;
        }
    }

    pub fn retry(&mut self) -> bool {
        if self.quitting || !matches!(self.status.core_state, Phase::Stopped | Phase::Conflict) {
            return false;
        }
        self.failures = 0;
        self.next_start = Instant::now();
        self.status.core_state = Phase::Restarting;
        true
    }

    pub fn poll(&mut self, now: Instant, data_dir: &str) {
        if self.quitting {
            return;
        }
        if let Some(child) = self.process.as_mut() {
            if !child.alive() {
                self.failed(now);
                return;
            }
            match child.listener() {
                Listener::Owned => {
                    if self.status.core_state != Phase::Ready {
                        self.started = now;
                    }
                    self.status.core_state = Phase::Ready;
                    if now.duration_since(self.started) >= STABLE_UPTIME {
                        self.failures = 0;
                    }
                }
                Listener::Absent
                    if self.status.core_state == Phase::Ready
                        || now.duration_since(self.started) >= STARTUP_TIMEOUT =>
                {
                    self.failed(now)
                }
                Listener::Absent => {}
                Listener::Conflict => {
                    self.process = None;
                    self.status.core_state = Phase::Conflict;
                }
            }
            return;
        }
        if now < self.next_start
            || !matches!(self.status.core_state, Phase::Starting | Phase::Restarting)
        {
            return;
        }
        if !sidecar::port_is_free() {
            self.status.core_state = Phase::Conflict;
            return;
        }
        if self.status.core_state == Phase::Restarting {
            self.status.restart_count = self.status.restart_count.saturating_add(1);
        }
        match sidecar::spawn(data_dir) {
            Ok(child) => {
                self.process = Some(child);
                self.started = now;
            }
            Err(message) => {
                eprintln!("[desktop] {message}");
                self.failed(now);
            }
        }
    }

    // Gate packaged HTTP requests on *current* listener ownership, without an
    // HTTP roundtrip on the IPC thread or trusting a cached health response.
    pub fn snapshot(&mut self) -> Snapshot {
        let mut status = self.status;
        if status.core_state == Phase::Ready {
            if !self
                .process
                .as_mut()
                .is_some_and(|p| p.alive() && p.listener() == Listener::Owned)
            {
                status.core_state = Phase::Restarting;
            }
        }
        status
    }

    pub fn update_inbox(&mut self, inbox: Option<Inbox>) {
        self.inbox = inbox;
        self.status.background_count = inbox.map(|row| row.background_count);
    }

    pub fn close_action(&self, fresh: Option<Inbox>) -> Close {
        // A failed read of active work isn't evidence of an empty queue.
        let keep = fresh.map(|i| i.background_count > 0).unwrap_or(matches!(
            self.status.core_state,
            Phase::Starting | Phase::Ready | Phase::Restarting
        ));
        if self.quitting || !keep {
            Close::Exit
        } else if self.status.tray_available {
            Close::Tray
        } else {
            Close::Minimize
        }
    }
}

pub struct Host(pub Mutex<State>);

impl Host {
    pub fn state(&self) -> std::sync::MutexGuard<'_, State> {
        self.0.lock().unwrap_or_else(|e| e.into_inner())
    }

    pub fn read_inbox(&self, client: &ureq::Agent) -> Option<Inbox> {
        // No shared service credentials on disk, no redirects, and no proxy.
        // Do not hold the supervisor lock while waiting for HTTP.
        if self.state().snapshot().core_state != Phase::Ready {
            return None;
        }
        let session = client
            .get("http://127.0.0.1:8787/api/session")
            .call()
            .ok()?
            .body_mut()
            .with_config()
            .limit(8192)
            .read_to_string()
            .ok()?;
        #[derive(Deserialize)]
        struct Session {
            token: String,
        }
        let session: Session = serde_json::from_str(&session).ok()?;
        if self.state().snapshot().core_state != Phase::Ready {
            return None;
        }
        let inbox = client
            .get("http://127.0.0.1:8787/api/v1/works/inbox?limit=1")
            .header("X-Session-Token", &session.token)
            .call()
            .ok()?
            .body_mut()
            .with_config()
            .limit(256 * 1024)
            .read_to_string()
            .ok()?;
        serde_json::from_str(&inbox).ok()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    fn inbox(n: u32) -> Inbox {
        Inbox {
            background_count: n,
            counts: Counts {
                attention: n,
                running: 0,
                review: 3,
            },
        }
    }

    #[test]
    fn restart_budget_resets_only_on_user_retry_or_stable_operation() {
        let mut state = State::new(true);
        let now = Instant::now();
        for seconds in DELAYS {
            state.failed(now);
            assert_eq!(
                state.next_start.duration_since(now),
                Duration::from_secs(seconds)
            );
            assert_eq!(state.snapshot().core_state, Phase::Restarting);
            assert!(!state.retry());
        }
        state.failed(now);
        assert_eq!(state.snapshot().core_state, Phase::Stopped);
        assert!(state.retry());
        assert_eq!(state.failures, 0);
        state.quit();
        assert!(!state.retry());
        state.poll(now + STABLE_UPTIME, "unused");
        assert_eq!(state.snapshot().core_state, Phase::Stopped);
        assert!(state.process.is_none());
    }

    #[test]
    fn close_keeps_work_visible_or_accessible_and_honors_explicit_exit() {
        let mut state = State::new(true);
        assert_eq!(state.close_action(Some(inbox(1))), Close::Tray);
        state.update_inbox(Some(inbox(1)));
        assert_eq!(state.close_action(None), Close::Tray);
        assert_eq!(state.close_action(Some(inbox(0))), Close::Exit);
        state.status.core_state = Phase::Conflict;
        assert_eq!(state.close_action(None), Close::Exit);
        state.status.core_state = Phase::Ready;
        state.update_inbox(None);
        assert_eq!(state.status.background_count, None);
        state.status.tray_available = false;
        assert_eq!(state.close_action(Some(inbox(1))), Close::Minimize);
        state.quit();
        assert_eq!(state.close_action(Some(inbox(1))), Close::Exit);
    }
}
