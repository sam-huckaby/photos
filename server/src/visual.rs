//! Optional offline image/text retrieval. No originals or automatic model downloads.
use crate::{auth::Auth, collection, db, now, storage, App, Error, Result};
use axum::{
    extract::{Path, State},
    http::StatusCode,
    Json,
};
use serde::Deserialize;
use serde_json::{json, Value};
use sqlx::Row;
use std::{path::PathBuf, process::Stdio, sync::Arc, time::Duration};
use tokio::{
    io::{AsyncBufReadExt, AsyncReadExt, AsyncWriteExt, BufReader},
    process::{Child, ChildStdin, ChildStdout, Command},
    sync::Mutex,
    time::{timeout, Instant},
};

pub const MODEL_KEY: &str = "openai-clip-b32-3d74acf9-clip224-v1";

#[derive(Clone, Debug)]
pub struct Config {
    pub python: PathBuf,
    pub script: PathBuf,
    pub model: PathBuf,
    pub threads: u32,
    pub max_rss_mib: u32,
}
#[derive(Default)]
pub struct Runtime {
    process: Mutex<Option<Worker>>,
    indexing: Mutex<()>,
    failed_until: std::sync::Mutex<Option<Instant>>,
}
impl Runtime {
    pub(crate) fn cooling_down(&self) -> bool {
        self.failed_until
            .lock()
            .unwrap()
            .is_some_and(|until| until > Instant::now())
    }
    fn failed(&self) {
        *self.failed_until.lock().unwrap() = Some(Instant::now() + Duration::from_secs(60));
    }
}
struct Worker {
    child: Child,
    input: ChildStdin,
    output: BufReader<ChildStdout>,
    used: Instant,
}
impl Worker {
    fn start(config: &Config) -> anyhow::Result<Self> {
        // No inherited credentials, database URL, or HF access token.
        let mut command = Command::new(&config.python);
        command
            .env_clear()
            .env("PATH", "/usr/bin:/bin:/opt/homebrew/bin")
            .env("HF_HUB_OFFLINE", "1")
            .env("TRANSFORMERS_OFFLINE", "1")
            .env("HF_HUB_DISABLE_TELEMETRY", "1")
            .env("DO_NOT_TRACK", "1")
            .arg("-u")
            .arg(&config.script)
            .arg("--model")
            .arg(&config.model)
            .arg("--threads")
            .arg(config.threads.to_string())
            .arg("--max-rss-mib")
            .arg(config.max_rss_mib.to_string())
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .kill_on_drop(true);
        let mut child = command.spawn()?;
        Ok(Self {
            input: child.stdin.take().unwrap(),
            output: BufReader::new(child.stdout.take().unwrap()),
            child,
            used: Instant::now(),
        })
    }
    async fn request(&mut self, request: Value) -> anyhow::Result<Vec<f32>> {
        anyhow::ensure!(self.child.try_wait()?.is_none(), "Visual worker exited");
        let mut line = serde_json::to_vec(&request)?;
        anyhow::ensure!(line.len() < 16384, "Visual request too large");
        line.push(b'\n');
        self.input.write_all(&line).await?;
        self.input.flush().await?;
        let mut response = Vec::new();
        // Never trust a worker to return an unbounded line.
        (&mut self.output)
            .take(65536)
            .read_until(b'\n', &mut response)
            .await?;
        anyhow::ensure!(response.last() == Some(&b'\n'), "Invalid worker response");
        let response: Value = serde_json::from_slice(&response)?;
        anyhow::ensure!(
            response["model_key"] == MODEL_KEY && response.get("error").is_none(),
            "Visual inference failed"
        );
        let vector: Vec<f32> = serde_json::from_value(response["embedding"].clone())?;
        validate_vector(&vector)?;
        self.used = Instant::now();
        Ok(vector)
    }
}
pub fn validate_vector(vector: &[f32]) -> anyhow::Result<()> {
    anyhow::ensure!(vector.len() == 512, "Expected 512 embedding dimensions");
    anyhow::ensure!(vector.iter().all(|v| v.is_finite()), "Nonfinite embedding");
    let norm: f32 = vector.iter().map(|v| v * v).sum();
    anyhow::ensure!((norm - 1.).abs() < 0.01, "Embedding must be normalized");
    Ok(())
}
fn vector_literal(vector: &[f32]) -> String {
    format!(
        "[{}]",
        vector
            .iter()
            .map(f32::to_string)
            .collect::<Vec<_>>()
            .join(",")
    )
}
fn configured(app: &App) -> Result<&Config> {
    app.config.visual.as_ref().ok_or_else(|| {
        Error(
            StatusCode::CONFLICT,
            "Visual search is disabled on this server; configure a local model first".into(),
        )
    })
}
async fn inference(app: &App, request: Value) -> Result<Vec<f32>> {
    let config = configured(app)?;
    let mut process = timeout(Duration::from_secs(2), app.visual.process.lock())
        .await
        .map_err(|_| Error(StatusCode::SERVICE_UNAVAILABLE, "Visual worker busy".into()))?;
    if app.visual.cooling_down() {
        return Err(Error(
            StatusCode::SERVICE_UNAVAILABLE,
            "Visual worker cooling down after failure; verify configuration and retry".into(),
        ));
    }
    if process.is_none() {
        *process = Some(Worker::start(config).map_err(|error| {
            app.visual.failed();
            tracing::error!(%error, "start visual worker");
            Error(
                StatusCode::SERVICE_UNAVAILABLE,
                "Visual worker unavailable".into(),
            )
        })?);
    }
    let response = timeout(
        Duration::from_secs(60),
        process.as_mut().unwrap().request(request),
    )
    .await;
    match response {
        Ok(Ok(vector)) => Ok(vector),
        other => {
            tracing::warn!(error=?other, "visual request failed; unloading worker");
            *process = None; // kill_on_drop, including on timeout/protocol failure.
            app.visual.failed();
            Err(Error(
                StatusCode::SERVICE_UNAVAILABLE,
                "Visual worker failed or exceeded its budget; check configuration and retry".into(),
            ))
        }
    }
}
async fn owner(app: &App, a: &Auth, library: &str) -> Result<()> {
    a.account()?;
    a.library(app, library, "upload").await?;
    let owner: Option<String> = db::query_scalar("SELECT owner_id FROM libraries WHERE id=?")
        .bind(library)
        .fetch_one(&app.db)
        .await?;
    if owner.as_deref() != Some(a.user.as_str()) {
        return Err(Error::forbidden());
    }
    Ok(())
}
pub async fn status(
    State(app): State<App>,
    a: Auth,
    Path(library): Path<String>,
) -> Result<Json<Value>> {
    a.account()?;
    a.library(&app, &library, "read").await?;
    let settings = db::query("SELECT * FROM visual_settings WHERE library_id=?")
        .bind(&library)
        .fetch_optional(&app.db)
        .await?;
    let counts = db::query(
        "SELECT count(*) AS eligible,
         count(*) FILTER(WHERE p.asset_id IS NULL) AS waiting_previews,
         count(*) FILTER(WHERE j.status='done' AND e.generation=j.generation) AS indexed,
         count(*) FILTER(WHERE j.status IN ('pending','running')) AS pending,
         count(*) FILTER(WHERE j.status='failed') AS failed
         FROM assets a
         LEFT JOIN previews p ON p.asset_id=a.id AND p.version=a.current_version AND p.kind='preview'
         LEFT JOIN visual_jobs j ON j.asset_id=a.id AND j.version=a.current_version AND j.model_key=?
         LEFT JOIN visual_embeddings e ON e.asset_id=j.asset_id AND e.version=j.version AND e.model_key=j.model_key
         WHERE a.library_id=? AND a.media_type='photo' AND a.current_version>0
          AND a.deleted_at IS NULL AND a.file_state='ready'",
    )
    .bind(MODEL_KEY)
    .bind(&library)
    .fetch_one(&app.db)
    .await?;
    let failed = db::query(
        "SELECT j.asset_id,j.error FROM visual_jobs j JOIN assets a ON a.id=j.asset_id
        WHERE a.library_id=? AND j.model_key=? AND j.status='failed' AND j.version=a.current_version
        AND a.deleted_at IS NULL ORDER BY j.updated_at DESC LIMIT 10",
    )
    .bind(&library)
    .bind(MODEL_KEY)
    .fetch_all(&app.db)
    .await?;
    let low_space = fs2::available_space(&app.config.data)? < app.config.reserve_bytes;
    Ok(Json(json!({
        "available":app.config.visual.is_some(), "model_key":MODEL_KEY,
        "enabled":settings.as_ref().is_some_and(|s| s.get::<bool,_>("enabled")),
        "paused":settings.as_ref().is_some_and(|s| s.get::<bool,_>("paused")),
        "discovering":settings.as_ref().is_some_and(|s| s.get::<bool,_>("backfill_pending")),
        "can_manage":db::query_scalar::<Option<String>>("SELECT owner_id FROM libraries WHERE id=?").bind(&library).fetch_one(&app.db).await?.as_deref()==Some(a.user.as_str()),
        "eligible":counts.get::<i64,_>("eligible"), "waiting_previews":counts.get::<i64,_>("waiting_previews"),
        "indexed":counts.get::<i64,_>("indexed"), "pending":counts.get::<i64,_>("pending"),
        "failed":counts.get::<i64,_>("failed"), "blocked_low_space":low_space,
        "worker_cooling_down":app.visual.cooling_down(),
        "failures":failed.iter().map(|r|json!({"asset_id":r.get::<String,_>("asset_id"),"error":r.get::<Option<String>,_>("error")})).collect::<Vec<_>>(),
        "threads":app.config.visual.as_ref().map(|c|c.threads),
        "max_rss_mib":app.config.visual.as_ref().map(|c|c.max_rss_mib)
    })))
}
#[derive(Deserialize)]
pub struct Control {
    pub action: String,
}
pub async fn control(
    State(app): State<App>,
    a: Auth,
    Path(library): Path<String>,
    Json(input): Json<Control>,
) -> Result<Json<Value>> {
    owner(&app, &a, &library).await?;
    crate::libraries::active(&app, &library).await?;
    if !["enable", "disable", "pause", "resume", "index", "retry"].contains(&input.action.as_str())
    {
        return Err(Error::bad("Unknown visual indexing action"));
    }
    if input.action != "disable" {
        configured(&app)?;
    }
    let mut tx = app.db.begin().await?;
    // Serialize controls, including the initial enable/backfill.
    db::query("SELECT id FROM libraries WHERE id=? FOR UPDATE")
        .bind(&library)
        .fetch_one(&mut *tx)
        .await?;
    if input.action == "enable" {
        db::query("INSERT INTO visual_settings(library_id,enabled,paused,model_key,updated_at,backfill_pending) VALUES(?,true,false,?,?,true)
            ON CONFLICT(library_id) DO UPDATE SET enabled=true,paused=false,model_key=excluded.model_key,updated_at=excluded.updated_at,backfill_pending=true,backfill_after=''")
            .bind(&library).bind(MODEL_KEY).bind(now()).execute(&mut *tx).await?;
    } else {
        let clause = match input.action.as_str() {
            "disable" => "enabled=false",
            "pause" => "paused=true",
            "resume" => "paused=false",
            _ => "paused=paused",
        };
        let changed = db::query(&format!(
            "UPDATE visual_settings SET {clause},updated_at=? WHERE library_id=?"
        ))
        .bind(now())
        .bind(&library)
        .execute(&mut *tx)
        .await?;
        if changed.rows_affected() == 0 {
            return Err(Error::conflict(
                "Enable visual search for this library first",
            ));
        }
    }
    if ["enable", "index"].contains(&input.action.as_str()) {
        db::query(
            "UPDATE visual_settings SET backfill_pending=true,backfill_after='' WHERE library_id=?",
        )
        .bind(&library)
        .execute(&mut *tx)
        .await?;
    }
    if input.action == "retry" {
        db::query("UPDATE visual_jobs j SET status='pending',error=NULL,attempts=0,updated_at=? FROM assets a
            WHERE a.id=j.asset_id AND a.library_id=? AND j.version=a.current_version AND j.model_key=? AND j.status='failed'")
            .bind(now()).bind(&library).bind(MODEL_KEY).execute(&mut *tx).await?;
    }
    tx.commit().await?;
    // Commit the opt-in BEFORE taking the preview snapshot so concurrent preview
    // producers either see the gate or are included by the subsequent backfill.
    if ["enable", "index"].contains(&input.action.as_str()) {
        backfill(&app, Some(&library)).await?;
    }
    if input.action == "retry" {
        *app.visual.failed_until.lock().unwrap() = None;
    }
    if input.action == "disable" {
        // Do not wait behind a model request merely to toggle the durable gate.
        if let Ok(mut process) = app.visual.process.try_lock() {
            *process = None;
        }
    }
    Ok(Json(json!({"action":input.action,"library_id":library})))
}
#[derive(Deserialize)]
pub struct Search {
    pub query: String,
    pub filter: collection::Filter,
    pub limit: Option<i64>,
}
pub async fn search(
    State(app): State<App>,
    a: Auth,
    Json(mut input): Json<Search>,
) -> Result<Json<Value>> {
    configured(&app)?;
    let query = input.query.trim();
    if query.is_empty() || query.len() > 1000 {
        return Err(Error::bad("Visual query must be 1–1000 UTF-8 bytes"));
    }
    if input.filter.trash || input.filter.q.is_some() || input.filter.cursor.is_some() {
        return Err(Error::bad(
            "Visual search does not support Trash, filename q, or cursor",
        ));
    }
    let limit = input.limit.unwrap_or(100);
    if !(1..=200).contains(&limit) {
        return Err(Error::bad("Visual search limit must be 1–200"));
    }
    let library = input
        .filter
        .library_id
        .as_deref()
        .ok_or_else(|| Error::bad("library_id required"))?;
    collection::validate(&app, &a, &input.filter, "read").await?;
    let enabled: bool = db::query_scalar("SELECT EXISTS(SELECT 1 FROM visual_settings WHERE library_id=? AND enabled AND model_key=?)")
        .bind(library).bind(MODEL_KEY).fetch_one(&app.db).await?;
    if !enabled {
        return Err(Error::conflict(
            "Enable visual search for this library in Settings → Processing and Imports",
        ));
    }
    input.filter.sort = None;
    let vector = inference(&app, json!({"kind":"text","text":query})).await?;
    let rows = collection::filtered(&a, &input.filter, "")
        .wrap(
            "WITH permitted AS MATERIALIZED (",
            ") SELECT a.*,1-(e.embedding <=> ?::public.vector) AS similarity FROM permitted a
             JOIN visual_settings s ON s.library_id=a.library_id AND s.enabled AND s.model_key=?
             JOIN visual_jobs j ON j.asset_id=a.id AND j.version=a.current_version AND j.model_key=s.model_key AND j.status='done'
             JOIN visual_embeddings e ON e.asset_id=j.asset_id AND e.version=j.version AND e.model_key=j.model_key AND e.generation=j.generation
             WHERE a.media_type='photo' ORDER BY similarity DESC,a.id LIMIT ?",
        )
        .bind(vector_literal(&vector))
        .bind(MODEL_KEY)
        .bind(limit)
        .fetch_all(&app.db)
        .await?;
    let items: Vec<Value> = rows
        .iter()
        .map(|row| {
            let mut asset = crate::api::asset_json(row);
            asset["similarity"] = json!(row.get::<f64, _>("similarity"));
            asset
        })
        .collect();
    Ok(Json(
        json!({"items":items,"next_cursor":null,"limit":limit,"model_key":MODEL_KEY}),
    ))
}
pub async fn recover(app: &App) -> anyhow::Result<()> {
    db::query("UPDATE visual_jobs SET status='pending',error=NULL WHERE status='running'")
        .execute(&app.db)
        .await?;
    Ok(())
}
async fn backfill(app: &App, library: Option<&str>) -> anyhow::Result<()> {
    if fs2::available_space(&app.config.data)? < app.config.reserve_bytes {
        return Ok(());
    }
    let mut tx = app.db.begin().await?;
    let setting = db::query("SELECT s.* FROM visual_settings s WHERE s.enabled AND NOT s.paused
        AND s.backfill_pending AND s.model_key=? AND (?::text IS NULL OR s.library_id=?)
        AND (SELECT count(*) FROM visual_jobs j JOIN assets a ON a.id=j.asset_id AND a.current_version=j.version
         WHERE a.library_id=s.library_id AND a.deleted_at IS NULL AND a.file_state='ready'
          AND j.model_key=s.model_key AND j.status IN ('pending','running')) < 256
        ORDER BY s.updated_at,s.library_id LIMIT 1 FOR UPDATE OF s SKIP LOCKED")
        .bind(MODEL_KEY).bind(library).bind(library).fetch_optional(&mut *tx).await?;
    if let Some(setting) = setting {
        let library: String = setting.get("library_id");
        let rows = db::query(
            "SELECT a.id,a.current_version FROM assets a
            JOIN previews p ON p.asset_id=a.id AND p.version=a.current_version AND p.kind='preview'
            WHERE a.library_id=? AND a.id>? AND a.media_type='photo' AND a.current_version>0
             AND a.deleted_at IS NULL AND a.file_state='ready' ORDER BY a.id LIMIT 256",
        )
        .bind(&library)
        .bind(setting.get::<String, _>("backfill_after"))
        .fetch_all(&mut *tx)
        .await?;
        if !rows.is_empty() {
            let ids: Vec<String> = rows.iter().map(|r| r.get("id")).collect();
            let versions: Vec<i64> = rows.iter().map(|r| r.get("current_version")).collect();
            db::query("INSERT INTO visual_jobs(asset_id,version,model_key)
                SELECT item.asset_id,item.version,? FROM unnest(?::text[],?::bigint[]) AS item(asset_id,version)
                ON CONFLICT DO NOTHING").bind(MODEL_KEY).bind(ids).bind(versions).execute(&mut *tx).await?;
        }
        db::query("UPDATE visual_settings SET backfill_after=?,backfill_pending=?,updated_at=? WHERE library_id=?")
            .bind(rows.last().map(|r|r.get::<String,_>("id")).unwrap_or_default())
            .bind(rows.len()==256).bind(now()).bind(library).execute(&mut *tx).await?;
    }
    tx.commit().await?;
    Ok(())
}
pub async fn tick(app: &App) -> anyhow::Result<bool> {
    let _lifecycle = app.lifecycle.read().await;
    if app.config.visual.is_none()
        || app.visual.cooling_down()
        || fs2::available_space(&app.config.data)? < app.config.reserve_bytes
    {
        return Ok(false);
    }
    let _guard = app.visual.indexing.lock().await;
    // A transient database error during completion must not strand a running
    // claim until the next server restart. Requests time out at 60 seconds.
    db::query("UPDATE visual_jobs SET status='pending',error=NULL WHERE status='running' AND updated_at<?")
        .bind(now()-300).execute(&app.db).await?;
    backfill(app, None).await?;
    let mut tx = app.db.begin().await?;
    let job = db::query("SELECT j.*,p.path FROM visual_jobs j
        JOIN assets a ON a.id=j.asset_id AND a.current_version=j.version
        JOIN visual_settings s ON s.library_id=a.library_id AND s.enabled AND NOT s.paused AND s.model_key=j.model_key
        JOIN previews p ON p.asset_id=j.asset_id AND p.version=j.version AND p.kind='preview'
        WHERE j.status='pending' AND j.model_key=? AND a.deleted_at IS NULL AND a.file_state='ready' AND a.media_type='photo'
        ORDER BY j.updated_at,j.asset_id LIMIT 1 FOR UPDATE OF j SKIP LOCKED")
        .bind(MODEL_KEY).fetch_optional(&mut *tx).await?;
    let Some(job) = job else {
        return Ok(false);
    };
    let asset: String = job.get("asset_id");
    let version: i64 = job.get("version");
    let generation: i64 = job.get("generation");
    db::query("UPDATE visual_jobs SET status='running',attempts=attempts+1,updated_at=? WHERE asset_id=? AND version=? AND model_key=?")
        .bind(now()).bind(&asset).bind(version).bind(MODEL_KEY).execute(&mut *tx).await?;
    tx.commit().await?;
    let result = index_preview(app, job.get("path")).await;
    match result {
        Ok(None) => {
            db::query("UPDATE visual_jobs SET status='pending',attempts=GREATEST(attempts-1,0),updated_at=?
                WHERE asset_id=? AND version=? AND model_key=? AND generation=? AND status='running'")
                .bind(now()).bind(&asset).bind(version).bind(MODEL_KEY).bind(generation).execute(&app.db).await?;
        }
        Ok(Some((hash, vector))) => {
            let mut tx = app.db.begin().await?;
            // Gate commit as well as claim: a changed rendition/preview or disable
            // cannot publish an obsolete in-flight result.
            let inserted = db::query("INSERT INTO visual_embeddings(asset_id,version,model_key,generation,preview_sha256,embedding,updated_at)
                SELECT j.asset_id,j.version,j.model_key,j.generation,?,?::public.vector,?
                FROM visual_jobs j JOIN assets a ON a.id=j.asset_id AND a.current_version=j.version
                JOIN visual_settings s ON s.library_id=a.library_id AND s.enabled AND s.model_key=j.model_key
                WHERE j.asset_id=? AND j.version=? AND j.model_key=? AND j.generation=? AND j.status='running'
                 AND a.deleted_at IS NULL AND a.file_state='ready'
                ON CONFLICT(asset_id,version,model_key) DO UPDATE SET generation=excluded.generation,
                 preview_sha256=excluded.preview_sha256,embedding=excluded.embedding,updated_at=excluded.updated_at")
                .bind(hash).bind(vector_literal(&vector)).bind(now()).bind(&asset).bind(version)
                .bind(MODEL_KEY).bind(generation).execute(&mut *tx).await?;
            db::query("UPDATE visual_jobs SET status=?,error=NULL,updated_at=? WHERE asset_id=? AND version=? AND model_key=? AND generation=? AND status='running'")
                .bind(if inserted.rows_affected()>0 {"done"} else {"pending"}).bind(now())
                .bind(&asset).bind(version).bind(MODEL_KEY).bind(generation).execute(&mut *tx).await?;
            tx.commit().await?;
        }
        Err(error) => {
            tracing::warn!(%error, asset_id=%asset, "visual indexing failed");
            db::query("UPDATE visual_jobs SET status='failed',error='Preview/model unavailable or inference budget exceeded; verify configuration and retry',updated_at=?
                WHERE asset_id=? AND version=? AND model_key=? AND generation=? AND status='running'")
                .bind(now()).bind(&asset).bind(version).bind(MODEL_KEY).bind(generation).execute(&app.db).await?;
        }
    }
    Ok(true)
}
async fn index_preview(app: &App, path: String) -> anyhow::Result<Option<(String, Vec<f32>)>> {
    let path = tokio::fs::canonicalize(path).await?;
    let cache = tokio::fs::canonicalize(&app.config.cache).await?;
    anyhow::ensure!(
        path.starts_with(cache) && path.is_file(),
        "Preview outside cache"
    );
    anyhow::ensure!(
        tokio::fs::metadata(&path).await?.len() <= 16 * 1024 * 1024,
        "Preview too large"
    );
    let before = storage::sha256(&path).await?;
    let vector = match inference(app, json!({"kind":"image","path":path})).await {
        Ok(vector) => vector,
        Err(error)
            if error.1 == "Visual worker busy"
                || error.1.starts_with("Visual worker cooling down") =>
        {
            return Ok(None)
        }
        Err(error) => return Err(anyhow::anyhow!("{}", error.1)),
    };
    anyhow::ensure!(
        storage::sha256(&path).await? == before,
        "Preview changed during inference"
    );
    Ok(Some((before, vector)))
}
pub async fn worker(app: App) {
    if app.config.visual.is_none() {
        return;
    }
    if let Err(error) = recover(&app).await {
        tracing::error!(%error, "visual indexing recovery failed");
        return;
    }
    loop {
        if let Err(error) = tick(&app).await {
            tracing::error!(%error, "visual indexing tick failed");
        }
        // Release model memory after a minute without any indexing or queries.
        if let Ok(mut process) = app.visual.process.try_lock() {
            if process
                .as_ref()
                .is_some_and(|p| p.used.elapsed() > Duration::from_secs(60))
            {
                *process = None;
            }
        }
        tokio::time::sleep(Duration::from_millis(500)).await;
    }
}
pub fn runtime() -> Arc<Runtime> {
    Arc::new(Runtime::default())
}
#[cfg(test)]
mod tests {
    #[test]
    fn rejects_invalid_embeddings() {
        assert!(super::validate_vector(&vec![0.; 512]).is_err());
        assert!(super::validate_vector(&[1.]).is_err());
        assert!(super::validate_vector(&vec![f32::NAN; 512]).is_err());
        let mut valid = vec![0.; 512];
        valid[0] = 1.;
        assert!(super::validate_vector(&valid).is_ok());
    }
}
