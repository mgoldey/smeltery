//! Which Python runs Smeltery, and the environment it gets.
//!
//! A packaged app carries its own (`runtime/`, built by `app-tauri/bundle/build_runtime.py`) and uses nothing else.
//! Without one, a developer's build looks for an interpreter that can import smeltery, and checks that it can before
//! relying on it: a wrong interpreter is named in the window, not discovered as a timeout.

use std::ffi::OsString;
use std::path::{Path, PathBuf};
use std::process::Command;

#[derive(Debug, Clone)]
pub struct Runtime {
    pub python: PathBuf,
    /// The bundled `runtime/` directory; None when an interpreter outside the app is used.
    pub home: Option<PathBuf>,
    /// `serve.py`, the program the interpreter runs.
    pub serve: PathBuf,
}

/// `python -c` that succeeds only where smeltery is installed on a Python it supports.
const PROBE: &str = "import sys, importlib.util as u; \
    sys.exit(0 if sys.version_info[:2] in ((3, 11), (3, 12)) and u.find_spec('smeltery') else 3)";

pub fn bundled_python(home: &Path) -> Option<PathBuf> {
    let root = home.join("python");
    if cfg!(windows) {
        return Some(root.join("python.exe")).filter(|p| p.is_file());
    }
    // One interpreter, named by its version (`python3.12`): the plain `python3` was a link, and links do not survive
    // being packaged.
    let entries = std::fs::read_dir(root.join("bin")).ok()?;
    entries
        .flatten()
        .map(|e| e.path())
        .find(|p| p.file_name().and_then(|n| n.to_str()).is_some_and(|n| n.starts_with("python3.")))
}

/// `C:\Users\x` for Windows' long form `\\?\C:\Users\x`, which Tauri answers with and not every program understands.
pub fn plain(path: PathBuf) -> PathBuf {
    match path.to_str().and_then(|p| p.strip_prefix(r"\\?\")) {
        Some(rest) if rest.as_bytes().get(1) == Some(&b':') => PathBuf::from(rest),
        _ => path,
    }
}

/// Find the interpreter. `resources` is where the installed app keeps its files.
pub fn resolve(resources: &Path) -> Result<Runtime, String> {
    let serve = [resources.join("server/serve.py"), resources.join("serve.py")]
        .into_iter()
        .chain(checkout().map(|r| r.join("app-tauri/server/serve.py")))
        .find(|p| p.is_file())
        .ok_or_else(|| format!("the app is incomplete: no serve.py under {}", resources.display()))?;

    if let Some(chosen) = std::env::var_os("SMELTERY_PYTHON").filter(|v| !v.is_empty()) {
        let python = PathBuf::from(chosen);
        probe(&python).map_err(|why| format!("SMELTERY_PYTHON is set to {}, but {why}", python.display()))?;
        return Ok(Runtime { python, home: None, serve });
    }
    let home = resources.join("runtime");
    if let Some(python) = bundled_python(&home) {
        return Ok(Runtime { python, home: Some(home), serve });
    }
    let mut tried = Vec::new();
    let venv = if cfg!(windows) { ".venv/Scripts/python.exe" } else { ".venv/bin/python" };
    let candidates = checkout().map(|r| r.join(venv)).into_iter().chain([PathBuf::from(if cfg!(windows) {
        "python"
    } else {
        "python3"
    })]);
    for python in candidates {
        match probe(&python) {
            Ok(()) => return Ok(Runtime { python, home: None, serve }),
            Err(why) => tried.push(format!("{}: {why}", python.display())),
        }
    }
    Err(format!(
        "this build of the app does not carry its own Python, and none on this computer has Smeltery installed.\n\n{}",
        tried.join("\n")
    ))
}

/// The source checkout this binary was built in, found by walking up from the binary. Looked up when the app runs, so
/// no path of the machine that built it is ever compiled in.
fn checkout() -> Option<PathBuf> {
    let exe = std::env::current_exe().ok()?;
    exe.ancestors().find(|d| d.join("app-tauri/server/serve.py").is_file()).map(Path::to_path_buf)
}

fn probe(python: &Path) -> Result<(), String> {
    let mut cmd = Command::new(python);
    clean(&mut cmd);
    hide_console(&mut cmd);
    let out = cmd.args(["-c", PROBE]).output().map_err(|e| format!("it could not be started ({e})"))?;
    match out.status.code() {
        Some(0) => Ok(()),
        Some(3) => Err("it has no smeltery installed, or is not Python 3.11 or 3.12".into()),
        // Windows puts a stub named python.exe on PATH that opens the Store and exits 9009.
        _ => Err(format!("it is not a working Python ({})", out.status)),
    }
}

/// Undo what an AppImage, a shell profile or a server deployment left in the environment.
fn clean(cmd: &mut Command) {
    // An AppImage exports PYTHONHOME/PYTHONPATH pointing inside its own mount, and a child Python that inherits them
    // looks for its stdlib there, failing with "No module named 'encodings'" before it reaches smeltery.
    for (name, _) in std::env::vars_os() {
        let n = name.to_string_lossy();
        // SMELTERY_BENCH_* configures a server (its token, its host, read-only). A window that inherited a token would
        // show a sign-in refusal. The logging level is the one that is still useful.
        if n.starts_with("PYTHON") || (n.starts_with("SMELTERY_BENCH_") && n != "SMELTERY_BENCH_LOG_LEVEL") {
            cmd.env_remove(&name);
        }
    }
    // LD_LIBRARY_PATH is redirected into the mount as well. Dropping it wholesale would break a user who set it, so
    // remove only the AppImage's own entries. ferric is a compiled extension: loading it against the bundle's libraries
    // instead of the system's is a real hazard.
    if let (Some(appdir), Ok(libpath)) = (std::env::var_os("APPDIR"), std::env::var("LD_LIBRARY_PATH")) {
        let appdir = appdir.to_string_lossy().into_owned();
        let kept: Vec<&str> = libpath.split(':').filter(|p| !p.is_empty() && !p.starts_with(&appdir)).collect();
        if kept.is_empty() {
            cmd.env_remove("LD_LIBRARY_PATH");
        } else {
            cmd.env("LD_LIBRARY_PATH", kept.join(":"));
        }
    }
}

/// A console program started by a windowed one gets a console window of its own on Windows; this one must not.
pub fn hide_console(cmd: &mut Command) {
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;
        cmd.creation_flags(CREATE_NO_WINDOW);
    }
    #[cfg(not(windows))]
    let _ = cmd;
}

impl Runtime {
    /// `python serve.py`, in the environment Smeltery's own children inherit too.
    pub fn command(&self) -> Command {
        let mut cmd = Command::new(&self.python);
        clean(&mut cmd);
        hide_console(&mut cmd);
        cmd.args(["-I", "-X", "utf8"]).arg(&self.serve);
        // For the interpreters Smeltery starts itself, which do not get the flags above.
        cmd.env("PYTHONUTF8", "1").env("PYTHONNOUSERSITE", "1");
        if let Some(home) = &self.home {
            // An installed app's files are not ours to change: they may be read-only, and on macOS they are signed.
            cmd.env("PYTHONDONTWRITEBYTECODE", "1");
            let xtb = home.join("engines/xtb");
            if xtb.is_dir() {
                // `tiers._xtb_env` builds LD_LIBRARY_PATH from XTB_PREFIX with an x86_64-linux directory name. The
                // bundled binaries need no such directory, and the parameter files are named outright here.
                cmd.env("XTB_PREFIX", &xtb).env("XTBPATH", xtb.join("share/xtb"));
            }
            cmd.env("PATH", self.search_path(home));
        }
        cmd
    }

    /// The app's own programs first, so a run uses the versions the app was tested with; then the person's PATH; then,
    /// on macOS, where Homebrew puts things, because an app opened from the Finder does not get a terminal's PATH.
    fn search_path(&self, home: &Path) -> OsString {
        let mut dirs = vec![home.join("engines/xtb/bin")];
        dirs.push(home.join("python").join(if cfg!(windows) { "Scripts" } else { "bin" }));
        if let Some(path) = std::env::var_os("PATH") {
            dirs.extend(std::env::split_paths(&path));
        }
        if cfg!(target_os = "macos") {
            dirs.extend(["/opt/homebrew/bin", "/usr/local/bin"].map(PathBuf::from));
        }
        std::env::join_paths(dirs).unwrap_or_else(|_| std::env::var_os("PATH").unwrap_or_default())
    }
}
