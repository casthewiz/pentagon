//! pentagon-app: the desktop app for pentagon's dossiers. Reads ~/.pentagon/pentagon.db (or $PENTAGON_HOME's)
//! read-only; pentagon.py is the only writer.
#![cfg_attr(windows, windows_subsystem = "windows")]

use std::path::{Path, PathBuf};
use std::process::Command;

use pulldown_cmark::{Options, Parser, html};
use rusqlite::{Connection, OpenFlags, Row};
use serde_json::{Map, Value, json};
use tauri_plugin_opener::OpenerExt;

fn db_path() -> PathBuf {
    let home = std::env::var_os("PENTAGON_HOME")
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from(std::env::var_os("HOME").unwrap_or_default()).join(".pentagon"));
    home.join("pentagon.db")
}

fn open(path: &PathBuf) -> Result<Option<Connection>, String> {
    if !path.exists() {
        return Ok(None); // nothing canvassed yet
    }
    Connection::open_with_flags(path, OpenFlags::SQLITE_OPEN_READ_ONLY).map(Some).map_err(|e| e.to_string())
}

/// Every column of a row, by name, as JSON.
fn row_json(row: &Row) -> rusqlite::Result<Value> {
    let stmt = row.as_ref();
    let mut m = Map::new();
    for (i, name) in stmt.column_names().into_iter().enumerate() {
        let v = match row.get_ref(i)? {
            rusqlite::types::ValueRef::Null => Value::Null,
            rusqlite::types::ValueRef::Integer(n) => json!(n),
            rusqlite::types::ValueRef::Real(f) => json!(f),
            rusqlite::types::ValueRef::Text(t) => json!(String::from_utf8_lossy(t)),
            rusqlite::types::ValueRef::Blob(_) => Value::Null,
        };
        m.insert(name.to_string(), v);
    }
    Ok(Value::Object(m))
}

fn query(con: &Connection, sql: &str, params: impl rusqlite::Params) -> Result<Vec<Value>, String> {
    let mut stmt = con.prepare(sql).map_err(|e| e.to_string())?;
    let rows = stmt.query_map(params, row_json).map_err(|e| e.to_string())?;
    rows.collect::<Result<_, _>>().map_err(|e| e.to_string())
}

/// Each dossier with its counts, prism watch and mood. `last` is its latest write: a finding, a gap, or an MCP call
/// from a session that wrote to it. Moods, first match wins: working (written in the last 2 minutes), listening
/// (prism follows it), failed (no brief and idle 15 minutes: the canvass stopped), waiting (no brief yet), gaps
/// (briefed, some source had nothing), done.
const DOSSIERS: &str = "with s as (select d.id, d.topic, d.created, w.aliases, w.last_swept, \
    exists (select 1 from outputs where dossier = d.id and name = 'brief') briefed, \
    (select count(*) from findings where dossier = d.id) findings, \
    (select count(*) from gaps where dossier = d.id) gaps, \
    (select count(*) from candidates where dossier = d.id and classified is null) unsorted, \
    (select max(t) from (select added t from findings where dossier = d.id \
       union all select added from gaps where dossier = d.id \
       union all select c.at from calls c join links l on l.session = c.session \
                 where l.dossier = d.id and c.at >= d.created)) last \
  from dossiers d left join watches w on w.dossier = d.id) \
  select *, case \
    when julianday('now') - julianday(last) < 2.0 / 1440 then 'working' \
    when aliases is not null then 'listening' \
    when not briefed and julianday('now') - julianday(coalesce(last, created)) >= 15.0 / 1440 then 'failed' \
    when not briefed then 'waiting' \
    when gaps > 0 then 'gaps' else 'done' end mood \
  from s";

fn list_dossiers(path: &PathBuf) -> Result<Vec<Value>, String> {
    let Some(con) = open(path)? else { return Ok(vec![]) };
    query(&con, &format!("{DOSSIERS} order by id desc"), [])
}

/// An output as HTML, by its stored format. None for text, and for a format this build doesn't know: the UI shows those raw.
/// Not sanitized: the UI only ever puts it in a frame that can't run scripts.
fn render(format: &str, body: &str) -> Option<String> {
    match format {
        "markdown" => {
            let options = Options::ENABLE_TABLES | Options::ENABLE_STRIKETHROUGH | Options::ENABLE_TASKLISTS | Options::ENABLE_FOOTNOTES;
            let mut out = String::new();
            html::push_html(&mut out, Parser::new_ext(body, options));
            Some(out)
        }
        "html" => Some(body.to_string()),
        _ => None,
    }
}

fn load_dossier(path: &PathBuf, id: i64) -> Result<Value, String> {
    let con = open(path)?.ok_or("no dossiers yet")?;
    let mut d = query(&con, &format!("{DOSSIERS} where id = ?"), [id])?.pop().ok_or(format!("no dossier {id}"))?;
    let mut outputs = query(&con, "select name, format, body, added, structure, \
        (select url from published where dossier = o.dossier and output = o.name) published \
        from outputs o where dossier = ? order by name <> 'brief', name", [id])?;
    for o in &mut outputs {
        o["html"] = json!(render(o["format"].as_str().unwrap_or(""), o["body"].as_str().unwrap_or("")));
    }
    d["outputs"] = json!(outputs);
    d["findings"] = json!(query(&con, "select * from findings where dossier = ? order by source, coalesce(at, added) desc", [id])?);
    d["gaps"] = json!(query(&con, "select * from gaps where dossier = ? order by source", [id])?);
    d["candidates"] = json!(query(&con, "select * from candidates where dossier = ? and classified is null \
                                         order by coalesce(at, added) desc", [id])?);
    let calls = "select c.tool, c.input, c.at from calls c join links l on l.session = c.session \
                 where l.dossier = ?1 and c.at >= ?2 order by c.at";
    d["calls"] = json!(query(&con, calls, rusqlite::params![id, d["created"].as_str()])?);
    Ok(d)
}

/// Every structure with the outputs that follow it, from pentagon.py: it alone knows how to read and check them.
fn load_structures(script: &Path) -> Result<Value, String> {
    let out = Command::new("python3").arg(script).args(["structure", "list", "--json"]).output()
        .map_err(|e| format!("couldn't run python3: {e}"))?;
    serde_json::from_slice(&out.stdout).map_err(|_| format!("{} failed: {}", script.display(), String::from_utf8_lossy(&out.stderr).trim()))
}

#[tauri::command(async)] // off the main thread: it waits on a process
fn structures() -> Result<Value, String> {
    load_structures(&db_path().with_file_name("repo").join("pentagon.py"))
}

#[tauri::command]
fn dossiers() -> Result<Vec<Value>, String> {
    list_dossiers(&db_path())
}

#[tauri::command]
fn dossier(id: i64) -> Result<Value, String> {
    load_dossier(&db_path(), id)
}

/// The webview stays on the app. A link in a rendered output navigates the window, because WebKit fires no click handlers in
/// a frame without scripts; http(s) goes to the browser instead, and anything else goes nowhere.
fn links<R: tauri::Runtime>() -> tauri::plugin::TauriPlugin<R> {
    tauri::plugin::Builder::new("links")
        .on_navigation(|webview, url| match url.scheme() {
            "tauri" | "about" => true,
            "http" | "https" if url.host_str() == Some("tauri.localhost") => true, // the app itself, on Windows
            "http" | "https" => {
                if let Err(e) = webview.opener().open_url(url.as_str(), None::<&str>) {
                    eprintln!("couldn't open {url}: {e}");
                }
                false
            }
            _ => false,
        })
        .build()
}

fn main() {
    // running pentagon.py brings an older database up to date; until it has, the queries here can fail, and the UI retries
    std::thread::spawn(structures);
    tauri::Builder::default()
        .plugin(tauri_plugin_opener::init())
        .plugin(links())
        .invoke_handler(tauri::generate_handler![dossiers, dossier, structures])
        .run(tauri::generate_context!())
        .expect("pentagon-app failed to start");
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Seeds a db through pentagon.py itself, so a schema change on either side fails here.
    #[test]
    fn reads_what_pentagon_py_wrote() {
        let home = std::env::temp_dir().join(format!("pentagon-app-test-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&home);
        let py = |args: &[&str]| {
            let out = Command::new("python3").arg("../pentagon.py").args(args).env("PENTAGON_HOME", &home).output().unwrap();
            assert!(out.status.success(), "{}", String::from_utf8_lossy(&out.stderr));
            String::from_utf8(out.stdout).unwrap().trim().to_string()
        };
        assert_eq!(list_dossiers(&home.join("pentagon.db")).unwrap(), Vec::<Value>::new());
        let id = py(&["dossier", "new", "Acme rollout"]);
        py(&["finding", "add", &id, "--source", "slack", "--url", "https://x/1", "--excerpt", "paused"]);
        py(&["gap", "add", &id, "--source", "zoom", "--reason", "no Zoom MCP connected"]);
        let hook = |payload: String| {
            let mut child = Command::new("python3").args(["../pentagon.py", "hook"]).env("PENTAGON_HOME", &home)
                .stdin(std::process::Stdio::piped()).spawn().unwrap();
            std::io::Write::write_all(child.stdin.as_mut().unwrap(), payload.as_bytes()).unwrap();
            assert!(child.wait().unwrap().success());
        };
        hook(r#"{"session_id": "s1", "tool_name": "mcp__slack__search", "tool_input": {}}"#.into());
        hook(format!(r#"{{"session_id": "s1", "tool_name": "Bash", "tool_input": {{"command": "pentagon.py gap add {id}"}}}}"#));

        let list = list_dossiers(&home.join("pentagon.db")).unwrap();
        assert_eq!(list[0]["topic"], "Acme rollout");
        assert_eq!((list[0]["findings"].clone(), list[0]["gaps"].clone()), (json!(1), json!(1)));
        let d = load_dossier(&home.join("pentagon.db"), id.parse().unwrap()).unwrap();
        assert_eq!(d["findings"][0]["url"], "https://x/1");
        assert_eq!(d["gaps"][0]["reason"], "no Zoom MCP connected");
        assert_eq!(d["calls"][0]["tool"], "mcp__slack__search");
        assert!(load_dossier(&home.join("pentagon.db"), 999).unwrap_err().contains("no dossier 999"));

        // each output with its format, and HTML where there's a viewer for it
        let report = home.join("report");
        std::fs::write(&report, "[a](https://x/1)\n\n- one\n\n|h|\n|-|\n|c|\n").unwrap();
        for format in ["markdown", "html", "text"] {
            py(&["output", "add", &id, report.to_str().unwrap(), "--name", format, "--format", format]);
        }
        Connection::open(home.join("pentagon.db")).unwrap()
            .execute("insert into outputs (dossier, name, format, body, added) values (?, 'later', 'hologram', 'b', '2026-12-28')", [&id]).unwrap();
        let d = load_dossier(&home.join("pentagon.db"), id.parse().unwrap()).unwrap();
        let outputs: std::collections::HashMap<&str, &Value> =
            d["outputs"].as_array().unwrap().iter().map(|o| (o["name"].as_str().unwrap(), o)).collect();
        assert_eq!(outputs.len(), 4);
        for part in [r#"<a href="https://x/1">a</a>"#, "<li>one</li>", "<td>c</td>"] {
            assert!(outputs["markdown"]["html"].as_str().unwrap().contains(part), "{part}");
        }
        assert_eq!(outputs["html"]["html"], outputs["html"]["body"]);
        assert_eq!((&outputs["text"]["format"], &outputs["text"]["html"]), (&json!("text"), &Value::Null));
        assert_eq!((&outputs["later"]["body"], &outputs["later"]["html"]), (&json!("b"), &Value::Null));

        // a structure's users, from pentagon.py itself; it reads PENTAGON_HOME, which this process mustn't set, so a wrapper does
        std::fs::create_dir_all(home.join("structures")).unwrap();
        std::fs::write(home.join("structures/rfc.md"), "# RFC\n").unwrap();
        Connection::open(home.join("pentagon.db")).unwrap().execute("update outputs set structure = 'rfc' where name = 'markdown'", []).unwrap();
        let d = load_dossier(&home.join("pentagon.db"), id.parse().unwrap()).unwrap();
        assert!(d["outputs"].as_array().unwrap().iter().any(|o| o["structure"] == "rfc" && o["published"].is_null()));
        let wrapper = home.join("wrapper.py");
        std::fs::write(&wrapper, format!("import os, runpy, sys\nos.environ['PENTAGON_HOME'] = {home:?}\nsys.argv[0] = '../pentagon.py'\n\
                                          runpy.run_path('../pentagon.py', run_name='__main__')\n")).unwrap();
        let s = load_structures(&wrapper).unwrap();
        assert_eq!((&s[0]["name"], &s[0]["outputs"][0]["topic"]), (&json!("rfc"), &json!("Acme rollout")));
        assert!(s[0]["problems"].as_array().unwrap().len() > 1, "{s}");
        assert!(load_structures(&home.join("nope.py")).unwrap_err().contains("nope.py failed: "));

        // one dossier per mood, aged by rewriting its timestamps
        let brief = home.join("brief.md");
        std::fs::write(&brief, "b").unwrap();
        let ago = |table: &str, id: &str, minutes: i64| {
            let con = Connection::open(home.join("pentagon.db")).unwrap();
            let col = if table == "dossiers" { "created" } else { "added" };
            let key = if table == "dossiers" { "id" } else { "dossier" };
            con.execute(&format!("update {table} set {col} = strftime('%Y-%m-%dT%H:%M:%S+00:00', 'now', '-{minutes} minutes') \
                                  where {key} = ?"), [id]).unwrap();
        };
        let new = |topic: &str, minutes: i64, finding: bool, gap: bool, briefed: bool| {
            let id = py(&["dossier", "new", topic]);
            if finding { py(&["finding", "add", &id, "--source", "slack", "--excerpt", "x"]); }
            if gap { py(&["gap", "add", &id, "--source", "zoom", "--reason", "none"]); }
            if briefed { py(&["dossier", "brief", &id, brief.to_str().unwrap()]); }
            for t in ["dossiers", "findings", "gaps"] { ago(t, &id, minutes); }
            id
        };
        let cases = [
            (new("fresh", 0, true, false, false), "working"),
            (new("stalled", 20, true, false, false), "failed"),
            (new("never started", 20, false, false, false), "failed"),
            (new("slow source", 5, true, false, false), "waiting"),
            (new("report but no brief", 20, true, false, false), "failed"),
            (new("briefed with gaps", 60, true, true, true), "gaps"),
            (new("briefed", 60, true, false, true), "done"),
            (new("followed", 60, true, false, false), "listening"),
        ];
        py(&["output", "add", &cases[4].0, report.to_str().unwrap()]);
        let followed = &cases[7].0;
        py(&["prism", "follow", followed, "--alias", "acme"]);
        let con = Connection::open(home.join("pentagon.db")).unwrap();
        con.execute("insert into candidates (dossier, source, url, excerpt, added) values (?, 'slack', 'https://x/9', 'maybe', '2026-12-11')",
                    [followed]).unwrap();
        let moods: std::collections::HashMap<String, Value> = list_dossiers(&home.join("pentagon.db")).unwrap().into_iter()
            .map(|d| (d["id"].to_string(), d["mood"].clone())).collect();
        for (id, mood) in &cases {
            assert_eq!(moods[id], *mood, "dossier {id}");
        }
        let d = load_dossier(&home.join("pentagon.db"), followed.parse().unwrap()).unwrap();
        assert_eq!((d["aliases"].clone(), d["unsorted"].clone()), (json!(r#"["acme"]"#), json!(1)));
        assert_eq!(d["candidates"][0]["url"], "https://x/9");
        std::fs::remove_dir_all(&home).unwrap();
    }
}
