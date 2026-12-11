pub mod api;
pub mod auth;
pub mod backup;
pub mod collection;
pub mod db;
pub mod exports;
pub mod geo;
pub mod importer;
pub mod libraries;
pub mod media;
pub mod ops;
pub mod source_backup;
pub mod sources;
pub mod storage;
pub mod visual;

use axum::{
    http::StatusCode,
    response::{IntoResponse, Response},
    Json,
};
use serde::Serialize;
use sqlx::{postgres::PgPoolOptions, Connection, PgPool};
use std::{
    path::PathBuf,
    sync::Arc,
    time::{SystemTime, UNIX_EPOCH},
};
use tokio::sync::Mutex;

#[derive(Clone, Debug)]
pub struct Config {
    pub database_url: String,
    pub database_schema: String,
    pub data: PathBuf,
    pub originals: PathBuf,
    pub cache: PathBuf,
    pub reserve_bytes: u64,
    pub cache_limit_bytes: u64,
    pub require_marker: bool,
    pub bootstrap_token: Option<String>,
    pub ingest_roots: Vec<PathBuf>,
    pub visual: Option<visual::Config>,
}

#[derive(Clone)]
pub struct App {
    pub db: PgPool,
    pub config: Arc<Config>,
    pub writes: Arc<Mutex<()>>,
    pub lifecycle: Arc<tokio::sync::RwLock<()>>,
    pub cache_writes: Arc<Mutex<()>>,
    pub ingest_writes: Arc<Mutex<()>>,
    pub reservations: Arc<std::sync::Mutex<std::collections::HashMap<u64, u64>>>,
    pub cache_used: Arc<std::sync::atomic::AtomicU64>,
    pub visual: Arc<visual::Runtime>,
}

pub fn now() -> i64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs() as i64
}
pub fn id() -> String {
    uuid::Uuid::new_v4().to_string()
}

#[derive(Debug)]
pub struct Error(pub StatusCode, pub String);
impl Error {
    pub fn bad(message: impl Into<String>) -> Self {
        Self(StatusCode::BAD_REQUEST, message.into())
    }
    pub fn conflict(message: impl Into<String>) -> Self {
        Self(StatusCode::CONFLICT, message.into())
    }
    pub fn missing() -> Self {
        Self(StatusCode::NOT_FOUND, "Not found".into())
    }
    pub fn forbidden() -> Self {
        Self(StatusCode::FORBIDDEN, "Access denied".into())
    }
}
impl<E: Into<anyhow::Error>> From<E> for Error {
    fn from(error: E) -> Self {
        tracing::error!(error = %error.into(), "request failed");
        Self(
            StatusCode::INTERNAL_SERVER_ERROR,
            "Internal error; see server logs".into(),
        )
    }
}
impl IntoResponse for Error {
    fn into_response(self) -> Response {
        #[derive(Serialize)]
        struct Message {
            error: String,
        }
        (self.0, Json(Message { error: self.1 })).into_response()
    }
}
pub type Result<T> = std::result::Result<T, Error>;

impl App {
    pub async fn open(mut config: Config) -> anyhow::Result<Self> {
        if let Some(visual) = &config.visual {
            anyhow::ensure!(
                (1..=4).contains(&visual.threads),
                "Visual threads must be 1–4"
            );
            anyhow::ensure!(
                (512..=8192).contains(&visual.max_rss_mib),
                "Visual RSS budget must be 512–8192 MiB"
            );
            anyhow::ensure!(
                visual.script.is_file() && visual.model.join("visual-model.json").is_file(),
                "Visual worker/model artifact missing"
            );
        }
        tokio::fs::create_dir_all(&config.data).await?;
        tokio::fs::create_dir_all(&config.cache).await?;
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            tokio::fs::set_permissions(&config.data, std::fs::Permissions::from_mode(0o700))
                .await?;
            tokio::fs::set_permissions(&config.cache, std::fs::Permissions::from_mode(0o700))
                .await?;
        }
        // A production mount must be explicitly initialized; never create it accidentally.
        if config.require_marker {
            anyhow::ensure!(
                config.originals.join(".photos-library").is_file(),
                "Original storage is unavailable or uninitialized (.photos-library missing)"
            );
        } else {
            tokio::fs::create_dir_all(&config.originals).await?;
        }
        // Store canonical approved roots so resource paths and later safety checks
        // agree even on systems where /var is an alias for /private/var.
        config.data = config.data.canonicalize()?;
        config.cache = config.cache.canonicalize()?;
        config.originals = config.originals.canonicalize()?;
        anyhow::ensure!(
            !config.database_schema.is_empty()
                && config.database_schema.len() <= 60
                && config
                    .database_schema
                    .bytes()
                    .all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == b'_'),
            "Invalid PostgreSQL schema"
        );
        let mut setup = sqlx::PgConnection::connect(&config.database_url).await?;
        sqlx::query(&format!(
            "CREATE SCHEMA IF NOT EXISTS \"{}\"",
            config.database_schema
        ))
        .execute(&mut setup)
        .await?;
        let schema = config.database_schema.clone();
        let db = PgPoolOptions::new()
            .max_connections(5)
            .after_connect(move |connection, _| {
                let schema = schema.clone();
                Box::pin(async move {
                    sqlx::query(&format!("SET search_path TO \"{schema}\",public"))
                        .execute(&mut *connection)
                        .await?;
                    sqlx::query("SET statement_timeout='30s'")
                        .execute(&mut *connection)
                        .await?;
                    Ok(())
                })
            })
            .connect(&config.database_url)
            .await?;
        sqlx::migrate!("./pg_migrations").run(&db).await?;
        let cache = config.cache.clone();
        let cache_used = tokio::task::spawn_blocking(move || {
            walkdir::WalkDir::new(cache)
                .into_iter()
                .filter_map(|e| e.ok())
                .filter_map(|e| e.metadata().ok())
                .filter(|m| m.is_file())
                .map(|m| m.len())
                .sum()
        })
        .await?;
        Ok(Self {
            db,
            config: Arc::new(config),
            writes: Arc::new(Mutex::new(())),
            lifecycle: Arc::new(tokio::sync::RwLock::new(())),
            cache_writes: Arc::new(Mutex::new(())),
            ingest_writes: Arc::new(Mutex::new(())),
            reservations: Arc::new(std::sync::Mutex::new(std::collections::HashMap::new())),
            cache_used: Arc::new(std::sync::atomic::AtomicU64::new(cache_used)),
            visual: visual::runtime(),
        })
    }
    pub async fn change(&self, library: &str, asset: &str, kind: &str) -> Result<()> {
        db::query("INSERT INTO changes(library_id,asset_id,kind) VALUES(?,?,?)")
            .bind(library)
            .bind(asset)
            .bind(kind)
            .execute(&self.db)
            .await?;
        Ok(())
    }
}
