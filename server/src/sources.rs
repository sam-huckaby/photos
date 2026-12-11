//! Read-only source indexing and explicitly requested, journaled same-filesystem Trash moves.
use crate::{auth::Auth, db, id, now, storage, App, Error, Result};
use axum::{
    extract::{Path, Query, State},
    Json,
};
use serde::Deserialize;
use serde_json::{json, Value};
use sqlx::Row;
use std::path::{Component, Path as FsPath, PathBuf};

async fn owner(app: &App, a: &Auth, library: &str) -> Result<()> {
    a.account()?;
    a.library(app, library, "read").await?;
    let user: Option<String> = db::query_scalar("SELECT owner_id FROM libraries WHERE id=?")
        .bind(library)
        .fetch_one(&app.db)
        .await?;
    if user.as_deref() != Some(a.user.as_str()) {
        return Err(Error::forbidden());
    }
    crate::libraries::active(app, library).await?;
    Ok(())
}
async fn source_admin(app: &App, a: &Auth, library: &str) -> Result<()> {
    owner(app, a, library).await?;
    if !a.admin {
        return Err(Error::forbidden());
    }
    Ok(())
}
#[derive(Deserialize)]
pub struct Name {
    name: String,
}
pub async fn rename_library(
    State(app): State<App>,
    a: Auth,
    Path(library): Path<String>,
    Json(v): Json<Name>,
) -> Result<Json<Value>> {
    owner(&app, &a, &library).await?;
    if v.name.trim().is_empty() || v.name.len() > 200 {
        return Err(Error::bad("Library name must be 1–200 bytes"));
    }
    db::query("UPDATE libraries SET name=? WHERE id=?")
        .bind(v.name.trim())
        .bind(library)
        .execute(&app.db)
        .await?;
    Ok(Json(json!({"updated":true})))
}
#[derive(Deserialize)]
pub struct Member {
    email: String,
}
pub async fn add_member(
    State(app): State<App>,
    a: Auth,
    Path(library): Path<String>,
    Json(v): Json<Member>,
) -> Result<Json<Value>> {
    owner(&app, &a, &library).await?;
    let user: String = db::query_scalar("SELECT id FROM users WHERE lower(email)=lower(?)")
        .bind(v.email.trim())
        .fetch_optional(&app.db)
        .await?
        .ok_or_else(|| Error::bad("No account with that email; create the account first"))?;
    db::query("INSERT INTO memberships VALUES(?,?) ON CONFLICT DO NOTHING")
        .bind(user)
        .bind(library)
        .execute(&app.db)
        .await?;
    Ok(Json(json!({"added":true})))
}
pub async fn remove_member(
    State(app): State<App>,
    a: Auth,
    Path((library, user)): Path<(String, String)>,
) -> Result<Json<Value>> {
    owner(&app, &a, &library).await?;
    if user == a.user {
        return Err(Error::bad("The library owner cannot be removed"));
    }
    db::query("DELETE FROM memberships WHERE library_id=? AND user_id=?")
        .bind(library)
        .bind(user)
        .execute(&app.db)
        .await?;
    Ok(Json(json!({"removed":true})))
}
fn plain_absolute(path: &FsPath) -> bool {
    path.is_absolute()
        && path
            .components()
            .all(|c| matches!(c, Component::RootDir | Component::Normal(_)))
        && !path.components().any(|c| c.as_os_str() == ".photos-trash")
}
fn exact_path(path: &FsPath) -> anyhow::Result<()> {
    anyhow::ensure!(
        path.canonicalize()? == path,
        "Symlinked or noncanonical source path is not allowed"
    );
    Ok(())
}
fn identity(path: &FsPath) -> anyhow::Result<(i64, i64)> {
    exact_path(path)?;
    let metadata = std::fs::metadata(path)?;
    anyhow::ensure!(metadata.is_dir(), "Source must be a directory");
    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        Ok((metadata.dev() as i64, metadata.ino() as i64))
    }
    #[cfg(not(unix))]
    {
        anyhow::bail!("Indexed sources require Unix filesystem safeguards")
    }
}
pub async fn source_ready(app: &App, source: &str) -> anyhow::Result<PathBuf> {
    let row = db::query("SELECT * FROM library_sources WHERE id=?")
        .bind(source)
        .fetch_one(&app.db)
        .await?;
    anyhow::ensure!(
        !row.get::<bool, _>("retired"),
        "Source registration was retired after library removal"
    );
    let path = PathBuf::from(row.get::<String, _>("path"));
    anyhow::ensure!(
        app.config
            .ingest_roots
            .iter()
            .filter_map(|p| p.canonicalize().ok())
            .any(|root| path.starts_with(root)),
        "Source is outside configured PHOTOS_INGEST_ROOTS"
    );
    let (device, inode) = identity(&path)?;
    anyhow::ensure!(
        device == row.get::<i64, _>("device") && inode == row.get::<i64, _>("inode"),
        "Source mount/folder identity changed; no files were removed from the catalog"
    );
    Ok(path)
}
/// Deliberate offline recovery for a legitimately remounted directory. The
/// registered path never changes, and every verified resource must still match.
pub async fn rebind_identity(app: &App, source: &str, execute: bool) -> anyhow::Result<Value> {
    let row = db::query("SELECT * FROM library_sources WHERE id=?")
        .bind(source)
        .fetch_one(&app.db)
        .await?;
    anyhow::ensure!(
        !row.get::<bool, _>("retired"),
        "Retired sources cannot be rebound"
    );
    let path = PathBuf::from(row.get::<String, _>("path"));
    anyhow::ensure!(
        app.config
            .ingest_roots
            .iter()
            .filter_map(|p| p.canonicalize().ok())
            .any(|root| path.starts_with(root)),
        "Source is outside approved PHOTOS_INGEST_ROOTS"
    );
    let before = identity(&path)?;
    let pending:i64=db::query_scalar("SELECT count(*) FROM source_operations o JOIN assets a ON a.id=o.asset_id WHERE a.source_id=? AND o.state<>'done'")
        .bind(source).fetch_one(&app.db).await?;
    anyhow::ensure!(
        pending == 0,
        "Recover unfinished moves before rebinding a source"
    );
    let rows=db::query("SELECT r.path,r.size,r.sha256 FROM resources r JOIN assets a ON a.id=r.asset_id WHERE a.source_id=? AND r.status='verified'")
        .bind(source).fetch_all(&app.db).await?;
    anyhow::ensure!(
        !rows.is_empty(),
        "No verified resources: cannot establish a matching source identity"
    );
    for resource in &rows {
        let file = PathBuf::from(resource.get::<String, _>("path"));
        anyhow::ensure!(file.starts_with(&path), "Resource escaped source");
        exact_path(&file)?;
        let metadata = std::fs::metadata(&file)?;
        anyhow::ensure!(
            metadata.is_file() && metadata.len() == resource.get::<i64, _>("size") as u64,
            "Resource missing or changed"
        );
        anyhow::ensure!(
            storage::sha256(&file).await? == resource.get::<String, _>("sha256"),
            "Source bytes differ; mount identity was not updated"
        );
    }
    anyhow::ensure!(
        identity(&path)? == before,
        "Source identity changed during verification"
    );
    if execute {
        db::query("UPDATE library_sources SET device=?,inode=? WHERE id=?")
            .bind(before.0)
            .bind(before.1)
            .bind(source)
            .execute(&app.db)
            .await?;
    }
    Ok(json!({"source_id":source,"verified_resources":rows.len(),"identity_updated":execute}))
}
pub async fn guard_asset(app: &App, asset: &str) -> anyhow::Result<()> {
    let row = db::query("SELECT source_id,file_state,current_version FROM assets WHERE id=?")
        .bind(asset)
        .fetch_one(&app.db)
        .await?;
    anyhow::ensure!(
        row.get::<String, _>("file_state") == "ready",
        "Asset has an unfinished file operation"
    );
    if let Some(source) = row.get::<Option<String>, _>("source_id") {
        let root = source_ready(app, &source).await?;
        for r in db::query("SELECT path,size,sha256 FROM resources WHERE asset_id=? AND version=? AND status='verified'").bind(asset).bind(row.get::<i64,_>("current_version")).fetch_all(&app.db).await? {
            let path=PathBuf::from(r.get::<String,_>("path"));
            anyhow::ensure!(path.starts_with(&root),"Indexed resource escaped source");
            exact_path(&path)?;
            let info=std::fs::metadata(&path)?;
            anyhow::ensure!(info.is_file()&&info.len()==r.get::<i64,_>("size") as u64,"Indexed source is missing or externally changed");
            anyhow::ensure!(storage::sha256(&path).await?==r.get::<String,_>("sha256"),"Indexed source bytes changed outside Photos");
        }
    }
    Ok(())
}
#[derive(Deserialize)]
pub struct SourceInput {
    path: String,
}
pub async fn add_source(
    State(app): State<App>,
    a: Auth,
    Path(library): Path<String>,
    Json(v): Json<SourceInput>,
) -> Result<Json<Value>> {
    source_admin(&app, &a, &library).await?;
    let path = PathBuf::from(v.path.trim());
    if !plain_absolute(&path) {
        return Err(Error::bad(
            "Use an absolute, canonical server folder, outside .photos-trash",
        ));
    }
    let (device, inode) = identity(&path).map_err(|e| Error::bad(e.to_string()))?;
    if !app
        .config
        .ingest_roots
        .iter()
        .filter_map(|p| p.canonicalize().ok())
        .any(|root| path.starts_with(root))
    {
        return Err(Error::bad(
            "Folder is outside the server's approved PHOTOS_INGEST_ROOTS",
        ));
    }
    for protected in [&app.config.data, &app.config.cache, &app.config.originals] {
        let protected = protected.canonicalize()?;
        crate::source_backup::separate(&path, &protected).map_err(|_| {
            Error::bad(
                "Source must not overlap or alias application state, cache, or managed originals",
            )
        })?;
    }
    let _guard = app.writes.lock().await;
    for existing in db::query("SELECT path,device,inode FROM library_sources WHERE NOT retired")
        .fetch_all(&app.db)
        .await?
    {
        if device == existing.get::<i64, _>("device") && inode == existing.get::<i64, _>("inode") {
            return Err(Error::bad("Source overlaps an existing configured source"));
        }
        let existing = PathBuf::from(existing.get::<String, _>("path"));
        crate::source_backup::separate(&path, &existing)
            .map_err(|_| Error::bad("Source overlaps or aliases an existing configured source"))?;
    }
    let source = id();
    db::query("INSERT INTO library_sources(id,library_id,path,device,inode,created_at) VALUES(?,?,?,?,?,?)")
        .bind(&source)
        .bind(library)
        .bind(path.to_string_lossy().as_ref())
        .bind(device)
        .bind(inode)
        .bind(now())
        .execute(&app.db)
        .await?;
    Ok(Json(json!({"id":source})))
}
fn run_json(r: &db::postgres::PgRow) -> Value {
    json!({"id":r.get::<String,_>("id"),"source_id":r.get::<String,_>("source_id"),"library_id":r.get::<String,_>("library_id"),
        "library_name":r.get::<String,_>("library_name"),"path":r.get::<String,_>("path"),
        "phase":r.get::<String,_>("phase"),"state":r.get::<String,_>("state"),"error":r.get::<Option<String>,_>("error"),
        "files":r.get::<i64,_>("files"),"bytes":r.get::<i64,_>("bytes"),"indexed":r.get::<i64,_>("indexed"),"skipped":r.get::<i64,_>("skipped"),
        "failed":r.get::<i64,_>("failed"),"updated_at":r.get::<i64,_>("updated_at")})
}
const RUNS:&str="SELECT i.*,s.path,s.library_id,l.name AS library_name,
 (SELECT count(*) FROM index_files f WHERE f.run_id=i.id) AS files,
 (SELECT COALESCE(sum(size),0)::bigint FROM index_files f WHERE f.run_id=i.id) AS bytes,
 (SELECT count(*) FROM index_files f WHERE f.run_id=i.id AND f.state='indexed') AS indexed,
 (SELECT count(*) FROM index_files f WHERE f.run_id=i.id AND f.state='skipped') AS skipped,
 (SELECT count(*) FROM index_files f WHERE f.run_id=i.id AND f.state='failed') AS failed
 FROM library_ingests i JOIN library_sources s ON s.id=i.source_id JOIN libraries l ON l.id=s.library_id";
#[derive(Deserialize)]
pub struct LibraryQuery {
    library_id: Option<String>,
}
pub async fn ingests(
    State(app): State<App>,
    a: Auth,
    Query(q): Query<LibraryQuery>,
) -> Result<Json<Value>> {
    a.account()?;
    let rows=db::query(&format!("{RUNS} WHERE EXISTS(SELECT 1 FROM memberships m WHERE m.library_id=s.library_id AND m.user_id=?) AND (?::text IS NULL OR s.library_id=?) ORDER BY i.sequence DESC LIMIT 50"))
        .bind(a.user).bind(q.library_id.clone()).bind(q.library_id).fetch_all(&app.db).await?;
    Ok(Json(json!(rows.iter().map(run_json).collect::<Vec<_>>())))
}
pub async fn library(
    State(app): State<App>,
    a: Auth,
    Path(library): Path<String>,
) -> Result<Json<Value>> {
    a.account()?;
    a.library(&app, &library, "read").await?;
    let row = db::query("SELECT * FROM libraries WHERE id=?")
        .bind(&library)
        .fetch_one(&app.db)
        .await?;
    let members=db::query("SELECT u.id,u.name,u.email FROM memberships m JOIN users u ON u.id=m.user_id WHERE m.library_id=? ORDER BY u.name").bind(&library).fetch_all(&app.db).await?;
    let mut sources = vec![];
    for s in db::query("SELECT * FROM library_sources WHERE library_id=? ORDER BY created_at,id")
        .bind(&library)
        .fetch_all(&app.db)
        .await?
    {
        let sid: String = s.get("id");
        let available = source_ready(&app, &sid).await;
        let path: String = s.get("path");
        sources.push(json!({"id":sid,"path":path,"trash_path":FsPath::new(&path).join(".photos-trash").join(&library),
            "available":available.is_ok(),"error":available.err().map(|e|e.to_string())}));
    }
    let runs = db::query(&format!(
        "{RUNS} WHERE s.library_id=? ORDER BY i.sequence DESC LIMIT 20"
    ))
    .bind(&library)
    .fetch_all(&app.db)
    .await?;
    let ops=db::query("SELECT o.*,a.name FROM source_operations o JOIN assets a ON a.id=o.asset_id WHERE a.library_id=? AND o.state<>'done' ORDER BY o.created_at LIMIT 50").bind(&library).fetch_all(&app.db).await?;
    let is_owner = row.get::<Option<String>, _>("owner_id").as_deref() == Some(a.user.as_str());
    Ok(Json(
        json!({"id":library,"name":row.get::<String,_>("name"),"state":row.get::<String,_>("state"),
         "lifecycle":crate::libraries::detail(&app,&library).await?,
         "owner":is_owner,"configure_sources":is_owner&&a.admin&&row.get::<String,_>("state")=="active",
        "approved_roots":if is_owner&&a.admin {app.config.ingest_roots.clone()}else{vec![]},
        "members":members.iter().map(|r|json!({"id":r.get::<String,_>("id"),"name":r.get::<String,_>("name"),"email":r.get::<String,_>("email"),"owner":r.get::<String,_>("id")==row.get::<Option<String>,_>("owner_id").unwrap_or_default()})).collect::<Vec<_>>(),
        "sources":sources,"ingests":runs.iter().map(run_json).collect::<Vec<_>>(),
        "operations":ops.iter().map(|r|json!({"id":r.get::<String,_>("id"),"name":r.get::<String,_>("name"),"operation":r.get::<String,_>("operation"),"state":r.get::<String,_>("state"),"error":r.get::<Option<String>,_>("error")})).collect::<Vec<_>>()}),
    ))
}
pub async fn queue_scan(
    State(app): State<App>,
    a: Auth,
    Path(source): Path<String>,
) -> Result<Json<Value>> {
    let lib: String = db::query_scalar("SELECT library_id FROM library_sources WHERE id=?")
        .bind(&source)
        .fetch_optional(&app.db)
        .await?
        .ok_or_else(Error::missing)?;
    source_admin(&app, &a, &lib).await?;
    source_ready(&app, &source)
        .await
        .map_err(|e| Error::bad(e.to_string()))?;
    let _guard = app.writes.lock().await;
    let active:i64=db::query_scalar("SELECT count(*) FROM library_ingests WHERE source_id=? AND state NOT IN ('done','cancelled')").bind(&source).fetch_one(&app.db).await?;
    if active != 0 {
        return Err(Error::conflict(
            "Finish, resume, or cancel the existing scan first",
        ));
    }
    let run = id();
    db::query("INSERT INTO library_ingests(id,source_id,created_at,updated_at) VALUES(?,?,?,?)")
        .bind(&run)
        .bind(source)
        .bind(now())
        .bind(now())
        .execute(&app.db)
        .await?;
    Ok(Json(json!({"id":run,"state":"queued"})))
}
pub async fn control(
    State(app): State<App>,
    a: Auth,
    Path((run, action)): Path<(String, String)>,
) -> Result<Json<Value>> {
    let r=db::query("SELECT i.*,s.library_id FROM library_ingests i JOIN library_sources s ON s.id=i.source_id WHERE i.id=?").bind(&run).fetch_optional(&app.db).await?.ok_or_else(Error::missing)?;
    source_admin(&app, &a, r.get("library_id")).await?;
    let state: String = r.get("state");
    let (next, phase) = match action.as_str() {
        "start" if state == "review" => ("queued", "index".to_owned()),
        "pause" if ["queued", "running"].contains(&state.as_str()) => ("paused", r.get("phase")),
        "resume" if ["paused", "failed"].contains(&state.as_str()) => ("queued", r.get("phase")),
        "cancel" if state != "done" => ("cancelled", r.get("phase")),
        _ => {
            return Err(Error::bad(
                "Action is not valid for the current ingestion state",
            ))
        }
    };
    if action == "resume" {
        db::query(
            "UPDATE index_files SET state='pending',error=NULL WHERE run_id=? AND state='failed'",
        )
        .bind(&run)
        .execute(&app.db)
        .await?;
    }
    let changed = db::query(
        "UPDATE library_ingests SET state=?,phase=?,error=NULL,updated_at=? WHERE id=? AND state=?",
    )
    .bind(next)
    .bind(phase)
    .bind(now())
    .bind(run)
    .bind(state)
    .execute(&app.db)
    .await?;
    if changed.rows_affected() == 0 {
        return Err(Error::conflict("Job state changed; refresh and try again"));
    }
    Ok(Json(json!({"state":next})))
}

async fn scan(app: &App, run: &str, source: &str) -> anyhow::Result<()> {
    let root = source_ready(app, source).await?;
    db::query("DELETE FROM index_files WHERE run_id=?")
        .bind(run)
        .execute(&app.db)
        .await?;
    let (sender, mut receiver) = tokio::sync::mpsc::channel(32);
    let walk_root = root.clone();
    let walk = tokio::task::spawn_blocking(move || {
        for entry in walkdir::WalkDir::new(walk_root)
            .follow_links(false)
            .into_iter()
            .filter_entry(|e| e.file_name() != ".photos-trash")
        {
            let item = entry.map_err(|e| e.to_string()).and_then(|e| {
                if !e.file_type().is_file() {
                    return Ok(None);
                }
                e.metadata()
                    .map(|m| Some((e.path().to_owned(), m.len())))
                    .map_err(|e| e.to_string())
            });
            match item {
                Ok(None) => (),
                item => {
                    if sender.blocking_send(item).is_err() {
                        break;
                    }
                }
            }
        }
    });
    while let Some(item) = receiver.recv().await {
        let state: String = db::query_scalar("SELECT state FROM library_ingests WHERE id=?")
            .bind(run)
            .fetch_one(&app.db)
            .await?;
        if state != "running" {
            drop(receiver);
            walk.await?;
            return Ok(());
        }
        source_ready(app, source).await?;
        let (path, size) = item.map_err(anyhow::Error::msg)?.expect("file entry");
        exact_path(&path)?;
        app.capacity(&app.config.data, 4096)
            .map_err(|e| anyhow::anyhow!(e.1))?;
        let mime = storage::mime(&path);
        let supported = mime.starts_with("image/") || mime.starts_with("video/");
        db::query("INSERT INTO index_files(id,run_id,path,relative_path,size,mime,state,error) VALUES(?,?,?,?,?,?,?,?)")
            .bind(id()).bind(run).bind(path.to_string_lossy().as_ref()).bind(path.strip_prefix(&root)?.to_string_lossy().as_ref())
            .bind(size as i64).bind(mime).bind(if supported{"pending"}else{"skipped"}).bind(if supported{None}else{Some("Not a supported photo/video; source left untouched")}).execute(&app.db).await?;
    }
    walk.await?;
    db::query(
        "UPDATE library_ingests SET state='review',updated_at=? WHERE id=? AND state='running'",
    )
    .bind(now())
    .bind(run)
    .execute(&app.db)
    .await?;
    Ok(())
}
async fn index_file(
    app: &App,
    source: &str,
    file: &db::postgres::PgRow,
) -> anyhow::Result<&'static str> {
    let root = source_ready(app, source).await?;
    let path = PathBuf::from(file.get::<String, _>("path"));
    anyhow::ensure!(path.starts_with(&root), "File escaped source");
    exact_path(&path)?;
    anyhow::ensure!(
        std::fs::metadata(&path)?.is_file(),
        "Source is not a regular file"
    );
    let relative: String = file.get("relative_path");
    let existing=db::query("SELECT a.deleted_at,r.sha256,r.path FROM indexed_paths p JOIN assets a ON a.id=p.asset_id JOIN resources r ON r.asset_id=a.id AND r.version=a.current_version WHERE p.source_id=? AND p.relative_path=?")
        .bind(source).bind(&relative).fetch_optional(&app.db).await?;
    if existing
        .as_ref()
        .is_some_and(|r| r.get::<Option<i64>, _>("deleted_at").is_some())
    {
        return Ok("skipped");
    }
    let size = std::fs::metadata(&path)?.len();
    anyhow::ensure!(
        size == file.get::<i64, _>("size") as u64,
        "File changed since scan; cancel and scan again"
    );
    let hash = storage::sha256(&path).await?;
    exact_path(&path)?;
    source_ready(app, source).await?;
    if let Some(existing) = existing {
        anyhow::ensure!(hash==existing.get::<String,_>("sha256"),"Previously indexed source changed; original catalog entry preserved. Review the external edit before retrying");
        return Ok("skipped");
    }
    app.capacity(&app.config.data, 16384)
        .map_err(|e| anyhow::anyhow!(e.1))?;
    let _guard = app.writes.lock().await;
    let lib: String = db::query_scalar("SELECT library_id FROM library_sources WHERE id=?")
        .bind(source)
        .fetch_one(&app.db)
        .await?;
    let asset = id();
    let resource = id();
    let mime: String = file.get("mime");
    let name = path.file_name().unwrap().to_string_lossy();
    let mut tx = app.db.begin().await?;
    db::query("INSERT INTO assets(id,library_id,name,media_type,source_id,current_version) VALUES(?,?,?,?,?,1)").bind(&asset).bind(&lib).bind(name.as_ref()).bind(if mime.starts_with("video/"){"video"}else{"photo"}).bind(source).execute(&mut *tx).await?;
    db::query(
        "INSERT INTO renditions(asset_id,version,state,expected_resources) VALUES(?,1,'ready',1)",
    )
    .bind(&asset)
    .execute(&mut *tx)
    .await?;
    db::query("INSERT INTO resources(id,asset_id,version,role,name,mime,size,sha256,path,status,source_path) VALUES(?,?,1,?,?,?,?,?,?,'verified',?)")
        .bind(resource).bind(&asset).bind(if mime.starts_with("video/"){"video"}else{"still"}).bind(name.as_ref()).bind(mime).bind(size as i64).bind(hash).bind(path.to_string_lossy().as_ref()).bind(path.to_string_lossy().as_ref()).execute(&mut *tx).await?;
    db::query("INSERT INTO indexed_paths VALUES(?,?,?)")
        .bind(source)
        .bind(relative)
        .bind(&asset)
        .execute(&mut *tx)
        .await?;
    db::query("INSERT INTO jobs(id,asset_id,version) VALUES(?,?,1)")
        .bind(id())
        .bind(&asset)
        .execute(&mut *tx)
        .await?;
    db::query("INSERT INTO changes(library_id,asset_id,kind) VALUES(?,?,'stored')")
        .bind(lib)
        .bind(asset)
        .execute(&mut *tx)
        .await?;
    tx.commit().await?;
    Ok("indexed")
}
pub async fn recover(app: &App) -> anyhow::Result<()> {
    db::query("UPDATE library_ingests SET state='queued' WHERE state='running'")
        .execute(&app.db)
        .await?;
    Ok(())
}
pub async fn tick(app: &App) -> anyhow::Result<bool> {
    let _lifecycle = app.lifecycle.read().await;
    let _guard = app.ingest_writes.lock().await;
    if let Some(op) = db::query(
        "SELECT id FROM source_operations WHERE state='pending' ORDER BY created_at LIMIT 1",
    )
    .fetch_optional(&app.db)
    .await?
    {
        let _guard = app.writes.lock().await;
        if let Err(e) = complete_operation(app, op.get("id")).await {
            db::query("UPDATE source_operations SET state='failed',error=? WHERE id=?")
                .bind(e.to_string())
                .bind(op.get::<String, _>("id"))
                .execute(&app.db)
                .await?;
        }
        return Ok(true);
    }
    let Some(run)=db::query("SELECT i.* FROM library_ingests i JOIN library_sources s ON s.id=i.source_id JOIN libraries l ON l.id=s.library_id WHERE l.state='active' AND i.state IN ('queued','running') ORDER BY i.created_at,i.id LIMIT 1").fetch_optional(&app.db).await? else{return Ok(false)};
    let rid: String = run.get("id");
    let source: String = run.get("source_id");
    let phase: String = run.get("phase");
    let changed=db::query("UPDATE library_ingests SET state='running',updated_at=? WHERE id=? AND state IN ('queued','running')").bind(now()).bind(&rid).execute(&app.db).await?;
    if changed.rows_affected() == 0 {
        return Ok(true);
    }
    let result=async {
        source_ready(app,&source).await?;
        if phase=="scan" {scan(app,&rid,&source).await?;}
        else if let Some(file)=db::query("SELECT * FROM index_files WHERE run_id=? AND state='pending' ORDER BY relative_path LIMIT 1").bind(&rid).fetch_optional(&app.db).await? {
            match index_file(app,&source,&file).await {
                Ok(state)=>{db::query("UPDATE index_files SET state=?,error=NULL WHERE id=?").bind(state).bind(file.get::<String,_>("id")).execute(&app.db).await?;}
                Err(e)=>{
                    db::query("UPDATE index_files SET state='failed',error=? WHERE id=?").bind(e.to_string()).bind(file.get::<String,_>("id")).execute(&app.db).await?;
                    return Err(e);
                }
            }
        }else {db::query("UPDATE library_ingests SET state='done' WHERE id=? AND state='running'").bind(&rid).execute(&app.db).await?;}
        Ok::<_,anyhow::Error>(())
    }.await;
    if let Err(e) = result {
        db::query("UPDATE library_ingests SET state='failed',error=?,updated_at=? WHERE id=? AND state='running'").bind(e.to_string()).bind(now()).bind(rid).execute(&app.db).await?;
    }
    Ok(true)
}
pub async fn worker(app: App) {
    if let Err(e) = recover(&app).await {
        tracing::error!(%e,"source recovery failed");
    }
    loop {
        match tick(&app).await {
            Ok(true) => tokio::task::yield_now().await,
            Ok(false) => tokio::time::sleep(std::time::Duration::from_secs(1)).await,
            Err(e) => {
                tracing::error!(%e,"source worker failed");
                tokio::time::sleep(std::time::Duration::from_secs(5)).await;
            }
        }
    }
}

fn secure_dirs(root: &FsPath, parent: &FsPath) -> anyhow::Result<()> {
    let relative = parent.strip_prefix(root)?;
    let mut path = root.to_owned();
    for component in relative.components() {
        anyhow::ensure!(
            matches!(component, Component::Normal(_)),
            "Unsafe directory component"
        );
        path.push(component);
        match std::fs::create_dir(&path) {
            Ok(()) => std::fs::File::open(path.parent().unwrap())?.sync_all()?,
            Err(e) if e.kind() == std::io::ErrorKind::AlreadyExists => (),
            Err(e) => return Err(e.into()),
        }
        exact_path(&path)?;
        anyhow::ensure!(
            std::fs::symlink_metadata(&path)?.is_dir(),
            "Trash/restore parent is not a directory"
        );
    }
    Ok(())
}
fn rename_no_replace(from: &FsPath, to: &FsPath) -> anyhow::Result<()> {
    #[cfg(unix)]
    {
        use std::os::unix::{ffi::OsStrExt, fs::MetadataExt};
        anyhow::ensure!(
            std::fs::metadata(from)?.dev() == std::fs::metadata(to.parent().unwrap())?.dev(),
            "Trash moves require the same filesystem"
        );
        let from = std::ffi::CString::new(from.as_os_str().as_bytes())?;
        let to = std::ffi::CString::new(to.as_os_str().as_bytes())?;
        #[cfg(target_os = "linux")]
        let result = unsafe {
            libc::renameat2(
                libc::AT_FDCWD,
                from.as_ptr(),
                libc::AT_FDCWD,
                to.as_ptr(),
                libc::RENAME_NOREPLACE,
            )
        };
        #[cfg(target_os = "macos")]
        let result = unsafe { libc::renamex_np(from.as_ptr(), to.as_ptr(), libc::RENAME_EXCL) };
        #[cfg(not(any(target_os = "linux", target_os = "macos")))]
        anyhow::bail!("No safe no-overwrite rename available");
        #[cfg(any(target_os = "linux", target_os = "macos"))]
        anyhow::ensure!(
            result == 0,
            "No-overwrite rename failed: {}",
            std::io::Error::last_os_error()
        );
        Ok(())
    }
    #[cfg(not(unix))]
    {
        let _ = (from, to);
        anyhow::bail!("No safe rename available")
    }
}
async fn complete_operation(app: &App, operation: &str) -> anyhow::Result<()> {
    let op=db::query("SELECT o.*,a.source_id,a.library_id FROM source_operations o JOIN assets a ON a.id=o.asset_id WHERE o.id=?").bind(operation).fetch_one(&app.db).await?;
    if op.get::<String, _>("state") == "done" {
        return Ok(());
    }
    let root = source_ready(app, op.get("source_id")).await?;
    let moves = db::query("SELECT * FROM source_moves WHERE operation_id=? ORDER BY id")
        .bind(operation)
        .fetch_all(&app.db)
        .await?;
    for movement in moves {
        let from = PathBuf::from(movement.get::<String, _>("from_path"));
        let to = PathBuf::from(movement.get::<String, _>("to_path"));
        anyhow::ensure!(
            from.starts_with(&root) && to.starts_with(&root),
            "Move escaped source"
        );
        source_ready(app, op.get("source_id")).await?;
        let hash: String = movement.get("sha256");
        if movement.get::<String, _>("state") == "pending" {
            secure_dirs(&root, to.parent().unwrap())?;
            if from.try_exists()? {
                exact_path(&from)?;
                anyhow::ensure!(
                    !to.try_exists()?,
                    "Restore/trash destination already exists; nothing will be overwritten"
                );
                anyhow::ensure!(
                    storage::sha256(&from).await? == hash,
                    "Source bytes changed; move refused"
                );
                rename_no_replace(&from, &to)?;
                storage::sync_parent(&from).await?;
                storage::sync_parent(&to).await?;
            }
            exact_path(&to)?;
            anyhow::ensure!(
                storage::sha256(&to).await? == hash,
                "Moved file missing or checksum differs; operation retained for recovery"
            );
            std::fs::File::open(&to)?.sync_all()?;
            let mut tx = app.db.begin().await?;
            db::query("UPDATE resources SET path=? WHERE id=?")
                .bind(to.to_string_lossy().as_ref())
                .bind(movement.get::<String, _>("resource_id"))
                .execute(&mut *tx)
                .await?;
            db::query("UPDATE source_moves SET state='moved' WHERE id=?")
                .bind(movement.get::<String, _>("id"))
                .execute(&mut *tx)
                .await?;
            tx.commit().await?;
        } else {
            exact_path(&to)?;
            anyhow::ensure!(
                storage::sha256(&to).await? == hash,
                "Completed move target changed or disappeared"
            );
        }
    }
    let mut tx = app.db.begin().await?;
    db::query("UPDATE assets SET deleted_at=?,file_state='ready',updated_at=? WHERE id=?")
        .bind(if op.get::<String, _>("operation") == "trash" {
            Some(op.get::<i64, _>("created_at"))
        } else {
            None
        })
        .bind(now())
        .bind(op.get::<String, _>("asset_id"))
        .execute(&mut *tx)
        .await?;
    db::query("UPDATE source_operations SET state='done',error=NULL WHERE id=?")
        .bind(operation)
        .execute(&mut *tx)
        .await?;
    db::query("INSERT INTO changes(library_id,asset_id,kind) VALUES(?,?,?)")
        .bind(op.get::<String, _>("library_id"))
        .bind(op.get::<String, _>("asset_id"))
        .bind(if op.get::<String, _>("operation") == "trash" {
            "trashed"
        } else {
            "restored"
        })
        .execute(&mut *tx)
        .await?;
    tx.commit().await?;
    Ok(())
}
/// Caller must have authorized the asset. Serializes both managed logical trash and indexed moves.
pub async fn set_trash(app: &App, asset: &str, trash: bool) -> Result<()> {
    let _guard = app.writes.lock().await;
    let row = db::query("SELECT * FROM assets WHERE id=?")
        .bind(asset)
        .fetch_one(&app.db)
        .await?;
    if row.get::<Option<i64>, _>("purged_at").is_some()
        || row.get::<String, _>("file_state") == "purging"
    {
        return Err(Error::conflict(
            "Permanent deletion has already started; originals cannot be restored",
        ));
    }
    let purging: i64 =
        db::query_scalar("SELECT count(*) FROM indexed_purge_requests WHERE asset_id=?")
            .bind(asset)
            .fetch_one(&app.db)
            .await?;
    if purging > 0 {
        return Err(Error::conflict(
            "Permanent indexed deletion is queued; restore is no longer available",
        ));
    }
    let source: Option<String> = row.get("source_id");
    if let Some(source) = source {
        let pending = db::query(
            "SELECT * FROM source_operations WHERE asset_id=? AND state IN ('pending','failed')",
        )
        .bind(asset)
        .fetch_optional(&app.db)
        .await?;
        let operation = if let Some(pending) = pending {
            if (pending.get::<String, _>("operation") == "trash") != trash {
                return Err(Error::conflict(
                    "Finish the pending file operation in Library settings first",
                ));
            }
            pending.get::<String, _>("id")
        } else {
            if row.get::<Option<i64>, _>("deleted_at").is_some() == trash {
                return Ok(());
            }
            let root = source_ready(app, &source)
                .await
                .map_err(|e| Error::conflict(e.to_string()))?;
            let resources = db::query(
                "SELECT * FROM resources WHERE asset_id=? AND status='verified' ORDER BY id",
            )
            .bind(asset)
            .fetch_all(&app.db)
            .await?;
            if resources.is_empty() {
                return Err(Error::conflict("Originals are no longer available"));
            }
            let operation = id();
            let mut plans = vec![];
            for r in resources {
                let from = PathBuf::from(r.get::<String, _>("path"));
                let mut name: String = r
                    .get::<String, _>("name")
                    .chars()
                    .filter(|c| !c.is_control() && *c != '/' && *c != '\\')
                    .take(150)
                    .collect();
                while name.len() > 180 {
                    name.pop();
                }
                let to = if trash {
                    root.join(".photos-trash")
                        .join(row.get::<String, _>("library_id"))
                        .join(asset)
                        .join(format!("{}-{name}", r.get::<String, _>("id")))
                } else {
                    PathBuf::from(r.get::<String, _>("source_path"))
                };
                if !from.starts_with(&root) || !to.starts_with(&root) {
                    return Err(Error::conflict("Resource is outside its indexed source"));
                }
                exact_path(&from).map_err(|e| Error::conflict(e.to_string()))?;
                if to.try_exists()? {
                    return Err(Error::conflict(
                        "Destination exists; restore never overwrites files",
                    ));
                }
                let hash: String = r.get("sha256");
                if storage::sha256(&from).await? != hash {
                    return Err(Error::conflict("Source bytes changed; move refused"));
                }
                plans.push((r.get::<String, _>("id"), from, to, hash));
            }
            app.capacity(&root, 0).map_err(|_| {
                Error::conflict("Not enough filesystem reserve to safely journal the move")
            })?;
            app.capacity(&app.config.data, 16384).map_err(|_| {
                Error::conflict("Not enough application-state reserve to journal the move")
            })?;
            let mut tx = app.db.begin().await?;
            db::query(
                "INSERT INTO source_operations(id,asset_id,operation,created_at) VALUES(?,?,?,?)",
            )
            .bind(&operation)
            .bind(asset)
            .bind(if trash { "trash" } else { "restore" })
            .bind(now())
            .execute(&mut *tx)
            .await?;
            for (resource, from, to, hash) in plans {
                db::query("INSERT INTO source_moves(id,operation_id,resource_id,from_path,to_path,sha256) VALUES(?,?,?,?,?,?)")
                    .bind(id()).bind(&operation).bind(resource).bind(from.to_string_lossy().as_ref()).bind(to.to_string_lossy().as_ref()).bind(hash).execute(&mut *tx).await?;
            }
            db::query("UPDATE assets SET file_state='moving' WHERE id=?")
                .bind(asset)
                .execute(&mut *tx)
                .await?;
            tx.commit().await?;
            operation
        };
        if let Err(e) = complete_operation(app, &operation).await {
            db::query("UPDATE source_operations SET state='failed',error=? WHERE id=?")
                .bind(e.to_string())
                .bind(operation)
                .execute(&app.db)
                .await?;
            return Err(Error::conflict(format!(
                "File operation paused safely: {e}. Retry in Library settings"
            )));
        }
    } else {
        if !trash {
            let count: i64 = db::query_scalar(
                "SELECT count(*) FROM resources WHERE asset_id=? AND status='verified'",
            )
            .bind(asset)
            .fetch_one(&app.db)
            .await?;
            if count == 0 {
                return Err(Error::conflict(
                    "Retention expired; originals no longer available",
                ));
            }
        }
        db::query("UPDATE assets SET deleted_at=?,updated_at=? WHERE id=?")
            .bind(if trash {
                row.get::<Option<i64>, _>("deleted_at").or(Some(now()))
            } else {
                None
            })
            .bind(now())
            .bind(asset)
            .execute(&app.db)
            .await?;
        if !trash {
            db::query("INSERT INTO jobs(id,asset_id,version,status) SELECT ?,id,current_version,'pending' FROM assets WHERE id=? ON CONFLICT(asset_id,version) DO UPDATE SET status='pending',error=NULL").bind(id()).bind(asset).execute(&app.db).await?;
        }
        app.change(
            row.get("library_id"),
            asset,
            if trash { "trashed" } else { "restored" },
        )
        .await?;
    }
    Ok(())
}
pub async fn retry_operation(
    State(app): State<App>,
    a: Auth,
    Path(operation): Path<String>,
) -> Result<Json<Value>> {
    a.account()?;
    let row=db::query("SELECT o.asset_id,a.library_id FROM source_operations o JOIN assets a ON a.id=o.asset_id WHERE o.id=?").bind(&operation).fetch_optional(&app.db).await?.ok_or_else(Error::missing)?;
    a.library(&app, row.get("library_id"), "delete").await?;
    db::query(
        "UPDATE source_operations SET state='pending',error=NULL WHERE id=? AND state='failed'",
    )
    .bind(operation)
    .execute(&app.db)
    .await?;
    Ok(Json(json!({"queued":true})))
}
