use crate::{
    api,
    auth::{self, Auth},
    collection::{self, Selection},
    db, id, now, App, Error, Result,
};
use axum::{
    extract::{Path, State},
    http::HeaderMap,
    response::Response,
    Json,
};
use serde::Deserialize;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use sqlx::Row;
use std::io::{Read, Write};
#[derive(Deserialize)]
pub struct ExportInput {
    selection: Selection,
}
struct BoundedFile {
    file: std::fs::File,
    written: u64,
    limit: u64,
}
impl Write for BoundedFile {
    fn write(&mut self, bytes: &[u8]) -> std::io::Result<usize> {
        if self.written.saturating_add(bytes.len() as u64) > self.limit {
            return Err(std::io::Error::other("Export byte budget exceeded"));
        }
        let n = self.file.write(bytes)?;
        self.written += n as u64;
        Ok(n)
    }
    fn flush(&mut self) -> std::io::Result<()> {
        self.file.flush()
    }
}
impl std::io::Seek for BoundedFile {
    fn seek(&mut self, pos: std::io::SeekFrom) -> std::io::Result<u64> {
        self.file.seek(pos)
    }
}
pub async fn create(
    State(app): State<App>,
    a: Auth,
    Json(v): Json<ExportInput>,
) -> Result<Json<Value>> {
    let ids = collection::resolve(&app, &a, &v.selection, "original").await?;
    if ids.is_empty() || ids.len() > 2000 {
        return Err(Error::bad("Export 1–2,000 assets per archive"));
    }
    app.check_originals()?;
    for asset in &ids {
        crate::sources::guard_asset(&app, asset)
            .await
            .map_err(|e| Error::conflict(e.to_string()))?;
    }
    let rows=db::query("SELECT r.* FROM resources r JOIN assets a ON a.id=r.asset_id AND a.current_version=r.version WHERE a.id=ANY(?) AND a.deleted_at IS NULL AND r.status='verified' ORDER BY a.id,r.id")
        .bind(ids.clone()).fetch_all(&app.db).await?;
    let available = rows
        .iter()
        .map(|r| r.get::<String, _>("asset_id"))
        .collect::<std::collections::HashSet<_>>();
    if available.len() != ids.len() {
        return Err(Error::conflict(
            "Restore trashed items and finish pending uploads before exporting",
        ));
    }
    let total = rows
        .iter()
        .try_fold(65536u64, |total, r| {
            total
                .checked_add(r.get::<i64, _>("size") as u64)?
                .checked_add(4096)
        })
        .ok_or_else(|| Error::bad("Export is too large"))?;
    let _guard = app.cache_writes.lock().await;
    let used = app.cache_used.load(std::sync::atomic::Ordering::Relaxed);
    if used.saturating_add(total) > app.config.cache_limit_bytes {
        return Err(Error::bad(
            "Export exceeds available cache budget; select a smaller batch",
        ));
    }
    let reservation = app.reserve_space(&app.config.cache, total)?;
    let export = id();
    let directory = app.config.cache.join("exports");
    tokio::fs::create_dir_all(&directory).await?;
    let path = directory.join(format!("{export}.zip"));
    let output = path.clone();
    let entries: Vec<_> = rows
        .iter()
        .map(|r| {
            (
                r.get::<String, _>("asset_id"),
                r.get::<String, _>("id"),
                r.get::<String, _>("name"),
                r.get::<String, _>("path"),
                r.get::<String, _>("sha256"),
            )
        })
        .collect();
    let result = tokio::task::spawn_blocking(move || -> anyhow::Result<u64> {
        let _reservation = reservation;
        let file = std::fs::OpenOptions::new()
            .write(true)
            .read(true)
            .create_new(true)
            .open(&output)?;
        let mut zip = zip::ZipWriter::new(BoundedFile {
            file,
            written: 0,
            limit: total,
        });
        let options = zip::write::SimpleFileOptions::default()
            .compression_method(zip::CompressionMethod::Stored)
            .large_file(true);
        let mut buffer = vec![0; 65536];
        for (asset, resource, name, path, expected) in entries {
            let name: String = name
                .chars()
                .filter(|c| !c.is_control() && *c != '/' && *c != '\\')
                .take(200)
                .collect();
            zip.start_file(format!("{asset}/{resource}-{name}"), options)?;
            let mut file = std::fs::File::open(path)?;
            let mut hash = Sha256::new();
            loop {
                let n = file.read(&mut buffer)?;
                if n == 0 {
                    break;
                }
                hash.update(&buffer[..n]);
                zip.write_all(&buffer[..n])?;
            }
            anyhow::ensure!(
                hex::encode(hash.finalize()) == expected,
                "Original integrity verification failed while exporting"
            );
        }
        let writer = zip.finish()?;
        writer.file.sync_all()?;
        Ok(writer.file.metadata()?.len())
    })
    .await?;
    let size = match result {
        Ok(size) => size,
        Err(error) => {
            let _ = tokio::fs::remove_file(&path).await;
            return Err(error.into());
        }
    };
    app.cache_used
        .fetch_add(size, std::sync::atomic::Ordering::Relaxed);
    let ticket = format!("{}{}", id().replace('-', ""), id().replace('-', ""));
    db::query("INSERT INTO exports VALUES(?,?,?,?,?,?,?)")
        .bind(&export)
        .bind(auth::hash(&ticket))
        .bind(&a.token_id)
        .bind(serde_json::to_string(&ids)?)
        .bind(path.to_string_lossy().as_ref())
        .bind(size as i64)
        .bind(now() + 3600)
        .execute(&app.db)
        .await?;
    Ok(Json(
        json!({"id":export,"size":size,"url":format!("/api/v1/exports/file/{ticket}"),"expires_at":now()+3600}),
    ))
}
pub async fn download(
    State(app): State<App>,
    Path(ticket): Path<String>,
    headers: HeaderMap,
) -> Result<Response> {
    let r=db::query("SELECT e.*,t.user_id,t.scopes,t.library_id,t.album_id,u.admin FROM exports e JOIN tokens t ON t.id=e.token_id JOIN users u ON u.id=t.user_id WHERE e.hash=? AND e.expires_at>? AND t.revoked=0 AND t.expires_at>?")
        .bind(auth::hash(&ticket)).bind(now()).bind(now()).fetch_optional(&app.db).await?.ok_or_else(Error::missing)?;
    let a = Auth {
        user: r.get("user_id"),
        token_id: r.get("token_id"),
        scopes: serde_json::from_str(r.get("scopes"))?,
        library: r.get("library_id"),
        album: r.get("album_id"),
        admin: r.get::<i64, _>("admin") != 0,
    };
    let ids: Vec<String> = serde_json::from_str(r.get("asset_ids"))?;
    for id in ids {
        let asset = a.asset(&app, &id, "original").await?;
        if asset.get::<Option<i64>, _>("deleted_at").is_some() {
            return Err(Error::missing());
        }
    }
    api::stream_file(
        r.get("path"),
        "application/zip",
        r.get("id"),
        Some("photos.zip"),
        &headers,
    )
    .await
}
pub async fn cleanup(app: &App) -> anyhow::Result<()> {
    let rows = db::query("SELECT * FROM exports WHERE expires_at<?")
        .bind(now())
        .fetch_all(&app.db)
        .await?;
    for row in rows {
        let path: String = row.get("path");
        let bytes = tokio::fs::metadata(&path)
            .await
            .map(|m| m.len())
            .unwrap_or(0);
        if tokio::fs::remove_file(path).await.is_ok() {
            let _ = app.cache_used.try_update(
                std::sync::atomic::Ordering::Relaxed,
                std::sync::atomic::Ordering::Relaxed,
                |n| Some(n.saturating_sub(bytes)),
            );
        }
        db::query("DELETE FROM exports WHERE id=?")
            .bind(row.get::<String, _>("id"))
            .execute(&app.db)
            .await?;
    }
    Ok(())
}
