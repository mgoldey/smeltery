// Smeltery as a desktop app.
//
// The window shows Bench, which is a local web server. This process owns that server: it finds the Python the app
// carries, starts the server on loopback, waits until the interface is there, and points the window at it. Nothing is
// installed on, or taken from, the computer the app runs on.

#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod pages;
mod runtime;
mod server;

use std::collections::HashMap;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicU16, Ordering};
use std::sync::{Arc, Mutex};

use serde_json::Value;
use tauri::menu::{Menu, MenuBuilder, MenuItemBuilder, SubmenuBuilder};
use tauri::webview::{DownloadEvent, NewWindowResponse};
use tauri::{AppHandle, Manager, RunEvent, Url, WebviewUrl, WebviewWindowBuilder, WindowEvent, Wry};
use tauri_plugin_dialog::{DialogExt, MessageDialogButtons, MessageDialogKind, MessageDialogResult};

use runtime::Runtime;
use server::{Server, WorkspaceLock};

const MAIN: &str = "main";
const ENGINES: &str = "engines";
const DOCS: &str = "https://github.com/mgoldey/smeltery/blob/main/docs/install.md";

/// What the window, the menu and the way out all need.
#[derive(Default)]
struct Shared {
    /// The app's own pages by name, served at smeltery://localhost/NAME.
    pages: Mutex<HashMap<String, String>>,
    runtime: Mutex<Option<Runtime>>,
    server: Mutex<Option<Server>>,
    lock: Mutex<Option<WorkspaceLock>>,
    port: AtomicU16,
    /// The person was asked about their runs, or there were none: the next close is a real one.
    leaving: AtomicBool,
    asking: AtomicBool,
}

impl Shared {
    fn set_page(&self, name: &str, html: String) {
        self.pages.lock().unwrap().insert(name.to_string(), html);
    }
}

/// Webview2 has no custom schemes, so there the same page is at http://smeltery.localhost/NAME.
fn page_url(name: &str) -> Url {
    let base = if cfg!(windows) { "http://smeltery.localhost/" } else { "smeltery://localhost/" };
    format!("{base}{name}").parse().expect("a page name is a valid URL path")
}

fn is_own_page(url: &Url) -> bool {
    url.scheme() == "smeltery" || url.host_str() == Some("smeltery.localhost")
}

// ---------------------------------------------------------------------------------------------- starting

fn show(app: &AppHandle, shared: &Shared, name: &str, html: String) {
    shared.set_page(name, html);
    navigate(app, page_url(name));
}

fn navigate(app: &AppHandle, url: Url) {
    if let Some(window) = app.get_webview_window(MAIN) {
        if let Err(e) = window.navigate(url) {
            eprintln!("[smeltery] could not open the page: {e}");
        }
    }
}

/// Everything between the window opening on "Starting" and the window showing Bench. Runs off the main thread.
fn start(app: &AppHandle, shared: &Arc<Shared>, root: &Path) -> Result<(), String> {
    let resources = app.path().resource_dir().map_err(|e| format!("could not find the app's own files: {e}"))?;
    let resources = runtime::plain(resources);
    std::fs::create_dir_all(root).map_err(|e| format!("could not create {}: {e}", root.display()))?;
    match server::lock(root).map_err(|e| format!("could not write in {}: {e}", root.display()))? {
        Some(lock) => *shared.lock.lock().unwrap() = Some(lock),
        None => {
            show(app, shared, "open", pages::already_open(&root.display().to_string()));
            return Ok(());
        }
    }
    let runtime = runtime::resolve(&resources)?;
    *shared.runtime.lock().unwrap() = Some(runtime.clone());
    let first = !root.join("pipelines").is_dir();
    // Only the first start stops to say what is missing, so only it asks; both take a second or two, so side by side.
    let engines = first.then(|| {
        let runtime = runtime.clone();
        std::thread::spawn(move || read_engines(&runtime))
    });
    let mut server = Server::spawn(&runtime, root)?;
    let ready = server.wait_until_ready();
    shared.port.store(server.port(), Ordering::SeqCst);
    let landing = server.landing();
    eprintln!("[smeltery] server at http://127.0.0.1:{}/", server.port());
    if ready.is_err() {
        server.shutdown();
    }
    *shared.server.lock().unwrap() = Some(server);
    ready?;
    let missing = engines
        .and_then(|t| t.join().ok())
        .and_then(Result::ok)
        .filter(|items| items.as_array().is_some_and(|a| a.iter().any(|i| i["ready"] != true)));
    match missing {
        Some(items) => show(app, shared, "welcome", pages::engines(&items, Some(&landing))),
        None => navigate(app, landing.parse().map_err(|e| format!("the server gave a bad address: {e}"))?),
    }
    Ok(())
}

fn read_engines(runtime: &Runtime) -> Result<Value, String> {
    let mut cmd = runtime.command();
    cmd.arg("engines");
    if let Some(home) = &runtime.home {
        cmd.arg(home.join("manifest.json"));
    }
    let out = cmd.output().map_err(|e| e.to_string())?;
    serde_json::from_slice(&out.stdout).map_err(|e| format!("{e}\n\n{}", String::from_utf8_lossy(&out.stderr)))
}

// ---------------------------------------------------------------------------------------------- leaving

/// Whether the app may close now. When runs are still computing, it may not until the person has said what should
/// happen to them: closing a window must neither throw away hours of work nor leave it running unannounced.
fn may_close(app: &AppHandle, shared: &Arc<Shared>) -> bool {
    if shared.leaving.load(Ordering::SeqCst) {
        return true;
    }
    let live = shared.server.lock().unwrap().as_ref().and_then(Server::live_tasks).unwrap_or_default();
    if live.is_empty() {
        shared.leaving.store(true, Ordering::SeqCst);
        return true;
    }
    if !shared.asking.swap(true, Ordering::SeqCst) {
        let (app, shared) = (app.clone(), Arc::clone(shared));
        std::thread::spawn(move || {
            if let Some(keep) = keep_running(&app, live.len()) {
                if !keep {
                    if let Some(server) = shared.server.lock().unwrap().as_ref() {
                        live.iter().for_each(|id| server.cancel(id));
                    }
                }
                shared.leaving.store(true, Ordering::SeqCst);
                app.exit(0);
            }
            shared.asking.store(false, Ordering::SeqCst);
        });
    }
    false
}

/// The answer given in advance, for running the app unattended: SMELTERY_APP_ON_CLOSE=keep or stop.
fn answered() -> Option<bool> {
    match std::env::var("SMELTERY_APP_ON_CLOSE").as_deref() {
        Ok("keep") => Some(true),
        Ok("stop") => Some(false),
        _ => None,
    }
}

/// Some(true) to leave the runs computing, Some(false) to stop them, None to stay.
fn keep_running(app: &AppHandle, n: usize) -> Option<bool> {
    if let Some(keep) = answered() {
        return Some(keep);
    }
    const KEEP: &str = "Keep computing";
    const STOP: &str = "Stop computing";
    let text = if n == 1 {
        "One run is still computing. It can carry on after Smeltery closes, and its result will be here when you open \
         it again. Stopping it discards what is not finished."
            .to_string()
    } else {
        format!(
            "{n} runs are still computing or waiting to. They can carry on after Smeltery closes, and their results \
             will be here when you open it again. Stopping them discards what is not finished."
        )
    };
    // An AppImage is a disk that exists while its window does: a run left behind would lose the files it runs from.
    let can_stay = std::env::var_os("APPDIR").is_none();
    let (text, buttons) = if can_stay {
        (text, MessageDialogButtons::YesNoCancelCustom(KEEP.into(), STOP.into(), "Cancel".into()))
    } else {
        let what = if n == 1 { "One run is".to_string() } else { format!("{n} runs are") };
        let text = format!(
            "{what} still computing or waiting to. Closing the single-file version of Smeltery stops that, and discards \
             what is not finished. The installed version can leave runs going."
        );
        (text, MessageDialogButtons::OkCancelCustom(STOP.into(), "Cancel".into()))
    };
    let answer = app
        .dialog()
        .message(text)
        .title("Close Smeltery?")
        .kind(MessageDialogKind::Warning)
        .buttons(buttons)
        .blocking_show_with_result();
    match answer {
        MessageDialogResult::Yes => Some(true),
        MessageDialogResult::No | MessageDialogResult::Ok => Some(false),
        MessageDialogResult::Custom(s) if s == KEEP => Some(true),
        MessageDialogResult::Custom(s) if s == STOP => Some(false),
        _ => None,
    }
}

// ---------------------------------------------------------------------------------------------- windows and menu

/// Hand a folder, a file or a web address to the program the person uses for it.
fn open_outside(target: &str) {
    let mut cmd = if cfg!(target_os = "macos") {
        std::process::Command::new("open")
    } else if cfg!(windows) {
        std::process::Command::new("explorer")
    } else {
        let mut c = std::process::Command::new("xdg-open");
        // The AppImage's libraries are not the ones the person's own programs were built with.
        c.env_remove("LD_LIBRARY_PATH").env_remove("PYTHONHOME").env_remove("PYTHONPATH");
        c
    };
    if let Err(e) = cmd.arg(target).spawn() {
        eprintln!("[smeltery] could not open {target}: {e}");
    }
}

/// The window stays on Bench and on the app's own pages. A web link opens in the person's browser.
fn stays_inside(url: &Url, port: u16) -> bool {
    match url.scheme() {
        "about" | "blob" | "data" => true,
        _ if is_own_page(url) => true,
        "http" => url.host_str() == Some("127.0.0.1") && url.port() == Some(port),
        _ => false,
    }
}

/// A name in `dir` that nothing has yet: "report.html", then "report (2).html".
fn unused(dir: &Path, name: &str) -> PathBuf {
    let path = Path::new(name);
    let stem = path.file_stem().and_then(|s| s.to_str()).unwrap_or("download");
    let ext = path.extension().and_then(|s| s.to_str()).map_or(String::new(), |e| format!(".{e}"));
    std::iter::once(dir.join(format!("{stem}{ext}")))
        .chain((2..).map(|n| dir.join(format!("{stem} ({n}){ext}"))))
        .find(|p| !p.exists())
        .expect("an endless list of names has an unused one")
}

fn open_main(app: &AppHandle, shared: &Arc<Shared>) -> tauri::Result<()> {
    let (nav, new) = (Arc::clone(shared), Arc::clone(shared));
    let handle = app.clone();
    WebviewWindowBuilder::new(app, MAIN, WebviewUrl::CustomProtocol(page_url("start")))
        .title("Smeltery")
        .inner_size(1440.0, 920.0)
        .min_inner_size(900.0, 600.0)
        .on_navigation(move |url| {
            let inside = stays_inside(url, nav.port.load(Ordering::SeqCst));
            if !inside && matches!(url.scheme(), "http" | "https") {
                open_outside(url.as_str());
            }
            inside
        })
        .on_new_window(move |url, _| {
            // One window: a link that asks for a new one opens here if it is Bench's, else in the browser.
            if stays_inside(&url, new.port.load(Ordering::SeqCst)) {
                navigate(&handle, url);
            } else if matches!(url.scheme(), "http" | "https") {
                open_outside(url.as_str());
            }
            NewWindowResponse::Deny
        })
        .on_download(|webview, event| {
            match event {
                DownloadEvent::Requested { destination, .. } => {
                    // A Linux without configured user folders has no Downloads: use the home folder, never wherever the
                    // app happened to be started.
                    let paths = webview.path();
                    if let Ok(dir) = paths.download_dir().or_else(|_| paths.home_dir()) {
                        let name = destination.file_name().and_then(|n| n.to_str()).unwrap_or("download").to_string();
                        *destination = unused(&dir, &name);
                    }
                }
                DownloadEvent::Finished { path, success, .. } => {
                    eprintln!("[smeltery] download {}: {path:?}", if success { "saved" } else { "failed" });
                    let text = match (success, &path) {
                        (true, Some(p)) => format!("Saved to {}", p.display()),
                        (true, None) => "Saved to your Downloads folder.".to_string(), // macOS does not say where
                        (false, _) => "The file could not be saved. Check that your Downloads folder can be written."
                            .to_string(),
                    };
                    webview.dialog().message(text).title("Smeltery").show(|_| {});
                }
                _ => {}
            }
            true
        })
        .build()?;
    Ok(())
}

fn open_engines(app: &AppHandle, shared: &Arc<Shared>) {
    let Some(runtime) = shared.runtime.lock().unwrap().clone() else { return };
    if let Some(window) = app.get_webview_window(ENGINES) {
        let _ = window.set_focus();
        return;
    }
    let (app, shared) = (app.clone(), Arc::clone(shared));
    std::thread::spawn(move || {
        let html = match read_engines(&runtime) {
            Ok(items) => pages::engines(&items, None),
            Err(e) => pages::failed(&e, &server::log_path(&server::workspace()).display().to_string()),
        };
        shared.set_page("engines", html);
        let made = WebviewWindowBuilder::new(&app, ENGINES, WebviewUrl::CustomProtocol(page_url("engines")))
            .title("What this install can run")
            .inner_size(720.0, 680.0)
            .build();
        if let Err(e) = made {
            eprintln!("[smeltery] could not open the window: {e}");
        }
    });
}

fn menu(app: &AppHandle) -> tauri::Result<Menu<Wry>> {
    let item = |id: &str, text: &str| MenuItemBuilder::with_id(id, text).build(app);
    // Not the ready-made Quit: on macOS and Windows that ends the app outright, without the question about live runs.
    let quit = |text: &str| MenuItemBuilder::with_id("quit", text).accelerator("CmdOrCtrl+Q").build(app);
    let mut file = SubmenuBuilder::new(app, "File")
        .item(&item("workspace", "Open workspace folder")?)
        .item(&item("log", "Show log")?);
    if !cfg!(target_os = "macos") {
        file = file.separator().item(&quit("Quit")?);
    }
    let file = file.build()?;
    // On macOS, copy and paste only work in a window whose app has these in its menu.
    let edit = SubmenuBuilder::new(app, "Edit").undo().redo().separator().cut().copy().paste().select_all().build()?;
    let help = SubmenuBuilder::new(app, "Help")
        .item(&item("engines", "What this install can run")?)
        .item(&item("docs", "Install guide")?)
        .build()?;
    let mut bar = MenuBuilder::new(app);
    if cfg!(target_os = "macos") {
        let own = SubmenuBuilder::new(app, "Smeltery").about(None).separator().hide().separator();
        bar = bar.item(&own.item(&quit("Quit Smeltery")?).build()?);
    }
    bar.item(&file).item(&edit).item(&help).build()
}

fn main() {
    let shared = Arc::new(Shared::default());
    let root = server::workspace();
    let first = !root.join("pipelines").is_dir();
    shared.set_page("start", pages::starting(&root.display().to_string(), first));

    let (serve, setup, chosen, events) =
        (Arc::clone(&shared), Arc::clone(&shared), Arc::clone(&shared), Arc::clone(&shared));
    let menu_root = root.clone();

    tauri::Builder::default()
        .plugin(tauri_plugin_dialog::init())
        .register_uri_scheme_protocol("smeltery", move |_, request| {
            let name = request.uri().path().trim_matches('/').to_string();
            let page = serve.pages.lock().unwrap().get(&name).cloned();
            tauri::http::Response::builder()
                .status(if page.is_some() { 200 } else { 404 })
                .header("content-type", "text/html; charset=utf-8")
                .header("cache-control", "no-store")
                .body(page.unwrap_or_default().into_bytes())
                .expect("a response built from constants is valid")
        })
        .menu(menu)
        .on_menu_event(move |app, event| match event.id().as_ref() {
            "workspace" => open_outside(&menu_root.display().to_string()),
            "log" => open_outside(&server::log_path(&menu_root).display().to_string()),
            "engines" => open_engines(app, &chosen),
            "docs" => open_outside(DOCS),
            "quit" if may_close(app, &chosen) => app.exit(0),
            _ => {}
        })
        .setup(move |app| {
            let handle = app.handle().clone();
            open_main(&handle, &setup)?;
            std::thread::spawn(move || {
                if let Err(detail) = start(&handle, &setup, &root) {
                    eprintln!("[smeltery] {detail}");
                    let log = server::log_path(&root).display().to_string();
                    show(&handle, &setup, "failed", pages::failed(&detail, &log));
                }
            });
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("the app's own configuration is valid")
        .run(move |app, event| match event {
            RunEvent::WindowEvent { label, event: WindowEvent::CloseRequested { api, .. }, .. } if label == MAIN => {
                if may_close(app, &events) {
                    app.exit(0); // the engines window may still be open
                } else {
                    api.prevent_close();
                }
            }
            RunEvent::ExitRequested { api, .. } => {
                if !may_close(app, &events) {
                    api.prevent_exit();
                }
            }
            RunEvent::Exit => {
                if let Some(mut server) = events.server.lock().unwrap().take() {
                    // Quit from the macOS Dock, or the system shutting down, comes straight here: no question can be
                    // asked, so runs carry on unless the answer was given in advance.
                    if !events.leaving.load(Ordering::SeqCst) && answered() == Some(false) {
                        server.live_tasks().unwrap_or_default().iter().for_each(|id| server.cancel(id));
                    }
                    server.shutdown();
                }
            }
            _ => {}
        });
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_long_form_windows_path_is_made_plain_and_nothing_else_is() {
        let plain = |p: &str| runtime::plain(PathBuf::from(p)).display().to_string();
        assert_eq!(plain(r"\\?\C:\Users\José\Smeltery"), r"C:\Users\José\Smeltery");
        assert_eq!(plain(r"\\?\UNC\server\share"), r"\\?\UNC\server\share");
        assert_eq!(plain("/usr/lib/Smeltery"), "/usr/lib/Smeltery");
    }

    #[test]
    fn only_this_server_and_the_apps_own_pages_open_in_the_window() {
        let inside = |u: &str| stays_inside(&u.parse().unwrap(), 4242);
        assert!(inside("http://127.0.0.1:4242/run/x"));
        assert!(inside("smeltery://localhost/start"));
        assert!(!inside("http://127.0.0.1:9999/"));
        assert!(!inside("https://example.org/"));
        assert!(!inside("file:///etc/passwd"));
    }

    #[test]
    fn a_download_never_replaces_a_file() {
        let dir = std::env::temp_dir().join(format!("smeltery-dl-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        assert_eq!(unused(&dir, "a.zip"), dir.join("a.zip"));
        std::fs::write(dir.join("a.zip"), "").unwrap();
        assert_eq!(unused(&dir, "a.zip"), dir.join("a (2).zip"));
        std::fs::remove_dir_all(dir).unwrap();
    }
}
