//! The local Bench server the window shows: starting it, knowing when it is ready, its runs, stopping it.

use std::fs::{File, OpenOptions, TryLockError};
use std::io::{Read, Write};
use std::net::{Ipv4Addr, SocketAddrV4, TcpListener, TcpStream};
use std::path::{Path, PathBuf};
use std::process::{Child, Stdio};
use std::time::{Duration, Instant};

use crate::runtime::Runtime;

/// How long the server may take to answer. The first start after an install is the slow one: the system scans every
/// new library as it loads.
const STARTUP_TIMEOUT: Duration = Duration::from_secs(180);
const POLL_INTERVAL: Duration = Duration::from_millis(150);
/// Longer than serve.py's own limit for giving up on a graceful stop.
const SHUTDOWN_TIMEOUT: Duration = Duration::from_secs(10);

/// Where the person's pipelines and runs live. The same rule as `smeltery bench` with no argument
/// (`bench/adapters/workspace_root.py`), so the app and the command line open the same workspace.
pub fn workspace() -> PathBuf {
    let var = |name: &str| std::env::var_os(name).filter(|v| !v.is_empty()).map(PathBuf::from);
    if let Some(root) = var("SMELTERY_BENCH_ROOT") {
        return root;
    }
    let home = || var(if cfg!(windows) { "USERPROFILE" } else { "HOME" }).unwrap_or_else(|| PathBuf::from("."));
    var("XDG_DATA_HOME").filter(|p| p.is_absolute()).unwrap_or_else(|| home().join(".local/share")).join("smeltery/bench")
}

/// Held while the app has a workspace open, so a second copy says so instead of running a second server over it.
pub struct WorkspaceLock(#[allow(dead_code)] File);

/// Ok(None) when another copy of the app has it.
pub fn lock(root: &Path) -> std::io::Result<Option<WorkspaceLock>> {
    let dir = state_dir(root);
    std::fs::create_dir_all(&dir)?;
    let file = OpenOptions::new().create(true).truncate(false).write(true).open(dir.join("app.lock"))?;
    match file.try_lock() {
        Ok(()) => Ok(Some(WorkspaceLock(file))),
        Err(TryLockError::WouldBlock) => Ok(None),
        // A file system without locks (some network drives): carry on unguarded rather than refuse to open.
        Err(TryLockError::Error(_)) => Ok(Some(WorkspaceLock(file))),
    }
}

fn state_dir(root: &Path) -> PathBuf {
    root.join(".smeltery").join("bench")
}

pub fn log_path(root: &Path) -> PathBuf {
    state_dir(root).join("app.log")
}

/// A port the OS says is free. Something else could take it before the server binds it; that shows up as a start-up
/// failure with the server's own message, not as silence.
fn free_port() -> std::io::Result<u16> {
    Ok(TcpListener::bind(SocketAddrV4::new(Ipv4Addr::LOCALHOST, 0))?.local_addr()?.port())
}

pub struct Server {
    child: Child,
    port: u16,
    log: PathBuf,
}

impl Server {
    /// Start the server on `root`. A workspace with no pipelines gets the finished examples.
    pub fn spawn(runtime: &Runtime, root: &Path) -> Result<Self, String> {
        let port = free_port().map_err(|e| format!("could not find a free port: {e}"))?;
        let log = log_path(root);
        // A file and not a pipe: runs outlive the server and keep writing here, and it is what a person can send us.
        let _ = std::fs::rename(&log, log.with_extension("log.1"));
        let out = File::create(&log).map_err(|e| format!("could not write {}: {e}", log.display()))?;
        let err = out.try_clone().map_err(|e| format!("could not write {}: {e}", log.display()))?;
        let mut cmd = runtime.command();
        cmd.arg("serve").arg(root).arg(port.to_string());
        if !root.join("pipelines").is_dir() {
            cmd.arg("--demo");
        }
        let child = cmd
            .current_dir(root)
            .stdin(Stdio::piped()) // closing it is how the server is told to stop
            .stdout(out)
            .stderr(err)
            .spawn()
            .map_err(|e| format!("could not start {}: {e}", runtime.python.display()))?;
        Ok(Server { child, port, log })
    }

    /// Block until the interface itself is served, the process dies, or the timeout expires.
    pub fn wait_until_ready(&mut self) -> Result<(), String> {
        let deadline = Instant::now() + STARTUP_TIMEOUT;
        while Instant::now() < deadline {
            match self.child.try_wait() {
                Ok(Some(status)) => {
                    return Err(format!("the server stopped before it was ready ({status}).\n\n{}", self.recent_log()))
                }
                Ok(None) => {}
                Err(e) => return Err(format!("could not check on the server: {e}")),
            }
            // `/healthz` only says the process is up. The page is what the window is about to show.
            if self.get("/").is_some_and(|body| body.contains("<div id=\"root\"")) {
                return Ok(());
            }
            std::thread::sleep(POLL_INTERVAL);
        }
        Err(format!("the server did not answer within {}s.\n\n{}", STARTUP_TIMEOUT.as_secs(), self.recent_log()))
    }

    pub fn port(&self) -> u16 {
        self.port
    }

    /// Where the window goes first: the finished example run the server chose, when it seeded one, else the home page.
    pub fn landing(&self) -> String {
        let base = format!("http://127.0.0.1:{}/", self.port);
        let log = std::fs::read_to_string(&self.log).unwrap_or_default();
        landing_in(&log, &base).unwrap_or(base)
    }

    /// The ids of queued and running tasks. None when the server cannot say.
    pub fn live_tasks(&self) -> Option<Vec<String>> {
        let tasks: serde_json::Value = serde_json::from_str(&self.get("/api/tasks")?).ok()?;
        let live = |t: &&serde_json::Value| matches!(t["status"].as_str(), Some("queued" | "running"));
        Some(tasks.as_array()?.iter().filter(live).filter_map(|t| Some(t["id"].as_str()?.to_string())).collect())
    }

    pub fn cancel(&self, task: &str) {
        let _ = self.request("POST", &format!("/api/tasks/{task}/cancel"), Duration::from_secs(10));
    }

    fn get(&self, path: &str) -> Option<String> {
        self.request("GET", path, Duration::from_millis(1500))
    }

    /// One HTTP/1.0 request to our own server. The body of a 200, else None.
    fn request(&self, method: &str, path: &str, timeout: Duration) -> Option<String> {
        let addr = SocketAddrV4::new(Ipv4Addr::LOCALHOST, self.port);
        let mut stream = TcpStream::connect_timeout(&addr.into(), Duration::from_millis(500)).ok()?;
        stream.set_read_timeout(Some(timeout)).ok()?;
        let req = format!("{method} {path} HTTP/1.0\r\nHost: 127.0.0.1:{}\r\nContent-Length: 0\r\n\r\n", self.port);
        stream.write_all(req.as_bytes()).ok()?;
        let mut answer = Vec::new();
        stream.read_to_end(&mut answer).ok()?;
        let answer = String::from_utf8_lossy(&answer);
        let (head, body) = answer.split_once("\r\n\r\n")?;
        (head.split(' ').nth(1) == Some("200")).then(|| body.to_string())
    }

    fn recent_log(&self) -> String {
        let log = std::fs::read_to_string(&self.log).unwrap_or_default();
        let lines: Vec<&str> = log.lines().collect();
        if lines.is_empty() {
            return "It printed nothing.".into();
        }
        lines[lines.len().saturating_sub(15)..].join("\n")
    }

    /// Ask the server to stop by closing its standard input, and make sure it did.
    pub fn shutdown(&mut self) {
        drop(self.child.stdin.take());
        let deadline = Instant::now() + SHUTDOWN_TIMEOUT;
        while Instant::now() < deadline {
            if matches!(self.child.try_wait(), Ok(Some(_))) {
                return;
            }
            std::thread::sleep(Duration::from_millis(50));
        }
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

/// The address `smeltery bench --demo` prints for its finished run, if it is one of this server's.
fn landing_in(log: &str, base: &str) -> Option<String> {
    let line = log.lines().rev().find(|l| l.contains("the demo's finished run is at "))?;
    let url = line.rsplit_once(" is at ")?.1.trim();
    url.starts_with(base).then(|| url.to_string())
}

#[cfg(test)]
mod tests {
    use super::*;

    const BASE: &str = "http://127.0.0.1:4242/";

    #[test]
    fn the_first_start_opens_the_example_the_server_named() {
        let log = "smeltery bench: serving /w at http://127.0.0.1:4242/ (Ctrl+C stops)\n\
                   smeltery bench: the demo's finished run is at http://127.0.0.1:4242/run/ab12/results\n";
        assert_eq!(landing_in(log, BASE).as_deref(), Some("http://127.0.0.1:4242/run/ab12/results"));
    }

    #[test]
    fn an_address_that_is_not_this_server_is_never_opened() {
        assert_eq!(landing_in("the demo's finished run is at http://127.0.0.1:1/run/x", BASE), None);
        assert_eq!(landing_in("", BASE), None);
    }

    #[test]
    fn one_workspace_is_open_in_one_app_at_a_time() {
        let root = std::env::temp_dir().join(format!("smeltery-lock-{}", std::process::id()));
        let first = lock(&root).unwrap();
        assert!(first.is_some());
        assert!(lock(&root).unwrap().is_none());
        drop(first);
        assert!(lock(&root).unwrap().is_some());
        std::fs::remove_dir_all(root).unwrap();
    }
}
