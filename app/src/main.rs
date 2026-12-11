//! pentagon-app: the desktop app for pentagon's dossiers. Reads ~/.pentagon/pentagon.db (or $PENTAGON_HOME's)
//! read-only; pentagon.py is the only writer.
#![cfg_attr(windows, windows_subsystem = "windows")]

use std::path::PathBuf;

use rusqlite::{Connection, OpenFlags, Row};
use serde_json::{Map, Value, json};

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

fn list_dossiers(path: &PathBuf) -> Result<Vec<Value>, String> {
    let Some(con) = open(path)? else { return Ok(vec![]) };
    query(
        &con,
        "select d.id, d.topic, d.created, \
           (select count(*) from findings where dossier = d.id) findings, \
           (select count(*) from gaps where dossier = d.id) gaps, d.brief is not null briefed, \
           (select max(t) from (select added t from findings where dossier = d.id \
                                union all select added from gaps where dossier = d.id)) last \
         from dossiers d order by d.id desc",
        [],
    )
}

fn load_dossier(path: &PathBuf, id: i64) -> Result<Value, String> {
    let con = open(path)?.ok_or("no dossiers yet")?;
    let mut d = query(&con, "select * from dossiers where id = ?", [id])?.pop().ok_or(format!("no dossier {id}"))?;
    d["findings"] = json!(query(&con, "select * from findings where dossier = ? order by source, coalesce(at, added) desc", [id])?);
    d["gaps"] = json!(query(&con, "select * from gaps where dossier = ? order by source", [id])?);
    // calls and links come with pentagon.py's hook; a db written before it has neither table yet
    let calls = "select c.tool, c.input, c.at from calls c join links l on l.session = c.session \
                 where l.dossier = ?1 and c.at >= ?2 order by c.at";
    d["calls"] = json!(query(&con, calls, rusqlite::params![id, d["created"].as_str()]).unwrap_or_default());
    Ok(d)
}

#[tauri::command]
fn dossiers() -> Result<Vec<Value>, String> {
    list_dossiers(&db_path())
}

#[tauri::command]
fn dossier(id: i64) -> Result<Value, String> {
    load_dossier(&db_path(), id)
}

fn main() {
    tauri::Builder::default()
        .plugin(tauri_plugin_opener::init())
        .invoke_handler(tauri::generate_handler![dossiers, dossier])
        .run(tauri::generate_context!())
        .expect("pentagon-app failed to start");
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::process::Command;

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
        std::fs::remove_dir_all(&home).unwrap();
    }
}
