//! The few pages the app shows itself, before there is a server to show anything: starting, what this install can run,
//! and what went wrong. Colours and type follow ui/src/styles/tokens.css, so the hand-over to Bench is not a jump.

use serde_json::Value;

const STYLE: &str = r#"
:root { color-scheme: light dark; --ground:#f7f8f8; --panel:#fbfcfc; --sunken:#eef0f1; --hairline:#d8dcde;
  --ink:#15181a; --muted:#5b6368; --accent:#1b5e8c; --accent-ink:#fff; --ok:#2f6b3f; --pending:#7a6420; }
@media (prefers-color-scheme: dark) { :root { --ground:#15181a; --panel:#1b1e20; --sunken:#101213; --hairline:#2f3437;
  --ink:#eef0f1; --muted:#a3abb0; --accent:#6aa8d6; --accent-ink:#0d1114; --ok:#79b98a; --pending:#d1b56a; } }
* { box-sizing: border-box; }
body { margin:0; background:var(--ground); color:var(--ink); font:14px/1.5 "IBM Plex Sans", system-ui, sans-serif; }
main { max-width: 44rem; margin: 0 auto; padding: 4rem 2rem; }
h1 { font-size: 20px; font-weight: 600; margin: 0 0 .5rem; }
p { color: var(--muted); margin: 0 0 1rem; max-width: 64ch; }
code, pre { font-family: "IBM Plex Mono", ui-monospace, monospace; font-size: 12.5px; }
code { overflow-wrap: anywhere; }
pre { background: var(--sunken); border: 1px solid var(--hairline); padding: .8rem 1rem; white-space: pre-wrap;
  overflow-wrap: anywhere; max-height: 45vh; overflow: auto; }
ul { list-style: none; margin: 1.5rem 0; padding: 0; border-top: 1px solid var(--hairline); }
li { display: grid; grid-template-columns: 7.5rem 1fr; grid-template-rows: auto 1fr; gap: 0 1rem; padding: .7rem 0; border-bottom: 1px solid var(--hairline); }
li b { font-weight: 600; grid-row: 1 / span 2; } li small { grid-column: 2; color: var(--muted); font-size: 12.5px; }
.state { display: block; font-size: 12px; font-weight: 500; }
.ready .state { color: var(--ok); } .missing .state { color: var(--pending); }
a.button { display: inline-block; background: var(--accent); color: var(--accent-ink); text-decoration: none;
  padding: 7px 16px; border-radius: 3px; }
a:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
progress { width: 100%; height: 4px; accent-color: var(--accent); margin: .5rem 0 1.5rem; }
"#;

fn escape(s: &str) -> String {
    s.replace('&', "&amp;").replace('<', "&lt;").replace('>', "&gt;").replace('"', "&quot;")
}

fn page(title: &str, body: &str) -> String {
    format!(
        "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\"><title>{}</title><style>{STYLE}</style></head>\
         <body><main>{body}</main></body></html>",
        escape(title)
    )
}

pub fn starting(root: &str, first: bool) -> String {
    let more = if first {
        "The first start takes longer than the others: your computer checks the app's files, and a set of finished \
         example runs is copied in for you to open."
    } else {
        "Your pipelines and runs open in a moment."
    };
    page(
        "Starting Smeltery",
        &format!(
            "<h1>Starting Smeltery</h1><progress aria-label=\"Starting\"></progress><p>{more}</p>\
             <p>Everything is kept on this computer, in<br><code>{}</code></p>",
            escape(root)
        ),
    )
}

/// What this install can compute. With `next`, it is the first-start page and ends in the button that opens Bench.
pub fn engines(items: &Value, next: Option<&str>) -> String {
    let empty = Vec::new();
    let items = items.as_array().unwrap_or(&empty);
    let text = |i: &Value, k: &str| escape(i[k].as_str().unwrap_or_default());
    let missing = items.iter().filter(|i| i["ready"] != true).count();
    let (heading, lede) = match missing {
        0 => ("This install can run every stage", "Nothing else needs installing."),
        1 => ("One stage is not available on this computer", "Everything else runs, and any finished run opens."),
        _ => ("Some stages are not available on this computer", "The rest run, and any finished run opens."),
    };
    let rows: String = items
        .iter()
        .map(|i| {
            let (class, state) = if i["ready"] == true { ("ready", "Ready") } else { ("missing", "Not available") };
            format!(
                "<li class=\"{class}\"><b>{}<span class=\"state\">{state}</span></b><span>{}</span><small>{}</small></li>",
                text(i, "name"),
                text(i, "does"),
                text(i, "detail")
            )
        })
        .collect();
    let button = next.map_or(String::new(), |url| {
        format!(
            "<p>You can read this again under Help, What this install can run.</p>\
             <a class=\"button\" autofocus href=\"{}\">Open the example run</a>",
            escape(url)
        )
    });
    page("What this install can run", &format!("<h1>{heading}</h1><p>{lede}</p><ul>{rows}</ul>{button}"))
}

pub fn already_open(root: &str) -> String {
    page(
        "Smeltery is already open",
        &format!(
            "<h1>Smeltery is already open</h1><p>Another window is using this workspace. Switch to that one, or close \
             it and start Smeltery again.</p><p><code>{}</code></p>",
            escape(root)
        ),
    )
}

pub fn failed(detail: &str, log: &str) -> String {
    page(
        "Smeltery did not start",
        &format!(
            "<h1>Smeltery did not start</h1><p>Your pipelines and runs are untouched. This is what the app was told:</p>\
             <pre>{}</pre><p>The full log is at<br><code>{}</code></p>",
            escape(detail),
            escape(log)
        ),
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn a_missing_engine_is_named_with_its_reason_and_the_app_still_opens() {
        let items = json!([
            {"name": "Ferric", "does": "energies", "ready": true, "detail": "ferric 1"},
            {"name": "Vina", "does": "docking", "ready": false, "detail": "no <build> here"},
        ]);
        let html = engines(&items, Some("http://127.0.0.1:1/run/x"));
        assert!(html.contains("One stage is not available"));
        assert!(html.contains("no &lt;build&gt; here"));
        assert!(html.contains("href=\"http://127.0.0.1:1/run/x\""));
    }

    #[test]
    fn server_output_cannot_become_markup() {
        assert!(!failed("<script>x</script>", "/l").contains("<script>"));
    }
}
