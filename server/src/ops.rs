//! Health for private operations. Readiness reveals no inventory or paths.
use crate::{auth::Auth, db, now, App, Result};
use axum::{extract::State, http::StatusCode, Json};
use serde_json::{json, Value};
use std::time::Duration;
pub async fn ready(State(app): State<App>) -> (StatusCode, Json<Value>) {
    let db = tokio::time::timeout(
        Duration::from_secs(2),
        db::query_scalar::<i32>("SELECT 1").fetch_one(&app.db),
    )
    .await;
    let ok = matches!(db, Ok(Ok(1))) && app.check_originals().is_ok();
    (
        if ok {
            StatusCode::OK
        } else {
            StatusCode::SERVICE_UNAVAILABLE
        },
        Json(json!({"status":if ok {"ready"} else {"unavailable"}})),
    )
}
pub async fn report(app: &App) -> anyhow::Result<Value> {
    let media_failed: i64 = db::query_scalar("SELECT count(*) FROM jobs WHERE status='failed'")
        .fetch_one(&app.db)
        .await?;
    let visual_failed: i64 =
        db::query_scalar("SELECT count(*) FROM visual_jobs WHERE status='failed'")
            .fetch_one(&app.db)
            .await?;
    let ingest_failed: i64 =
        db::query_scalar("SELECT count(*) FROM library_ingests WHERE state='failed'")
            .fetch_one(&app.db)
            .await?;
    let move_failed: i64 =
        db::query_scalar("SELECT count(*) FROM source_operations WHERE state='failed'")
            .fetch_one(&app.db)
            .await?;
    let stale: i64 = db::query_scalar(
        "SELECT count(*) FROM visual_jobs WHERE status='running' AND updated_at<?",
    )
    .bind(now() - 300)
    .fetch_one(&app.db)
    .await?;
    let pending_upload_bytes:i64=db::query_scalar("SELECT COALESCE(sum(u.offset),0)::bigint FROM uploads u JOIN resources r ON r.id=u.resource_id WHERE r.status='pending'").fetch_one(&app.db).await?;
    let sources = db::query("SELECT id FROM library_sources WHERE NOT retired")
        .fetch_all(&app.db)
        .await?;
    use sqlx::Row;
    let mut missing = 0;
    for source in sources {
        if crate::sources::source_ready(app, source.get("id"))
            .await
            .is_err()
        {
            missing += 1;
        }
    }
    let last: Option<i64> =
        db::query_scalar("SELECT max(completed_at) FROM backup_runs WHERE is_full")
            .fetch_one(&app.db)
            .await?;
    let originals = app.check_originals().is_ok();
    let data_free = fs2::available_space(&app.config.data).ok();
    let originals_free = fs2::available_space(&app.config.originals).ok();
    let cache_used = app.cache_used.load(std::sync::atomic::Ordering::Relaxed);
    let low_space = data_free.is_none_or(|n| n < app.config.reserve_bytes)
        || originals_free.is_none_or(|n| n < app.config.reserve_bytes);
    let failed = media_failed + visual_failed + ingest_failed + move_failed;
    let lifecycle = db::query("SELECT checked_at,error FROM lifecycle_health WHERE id=1")
        .fetch_optional(&app.db)
        .await?;
    let lifecycle_error = lifecycle
        .as_ref()
        .and_then(|r| r.get::<Option<String>, _>("error"));
    let library_failed:i64=db::query_scalar("SELECT count(*) FROM library_operations WHERE error IS NOT NULL AND state NOT IN ('done','cancelled')").fetch_one(&app.db).await?;
    let purge_failed: i64 = db::query_scalar(
        "SELECT count(*) FROM assets WHERE purge_error IS NOT NULL AND purged_at IS NULL",
    )
    .fetch_one(&app.db)
    .await?;
    let visual_cooling_down = app.visual.cooling_down();
    Ok(
        json!({"ok":originals && !low_space && missing==0 && failed==0 && library_failed==0 && purge_failed==0 && lifecycle_error.is_none() && stale==0 && !visual_cooling_down && cache_used<app.config.cache_limit_bytes,
        "checked_at":now(),"originals_available":originals,"unavailable_sources":missing,
        "data_free_bytes":data_free,"originals_free_bytes":originals_free,"low_space":low_space,
        "cache_used_bytes":cache_used,"cache_limit_bytes":app.config.cache_limit_bytes,
        "failed_jobs":{"media":media_failed,"visual":visual_failed,"ingest":ingest_failed,"moves":move_failed},
        "stale_visual_jobs":stale,"pending_upload_bytes":pending_upload_bytes,
        "visual_worker_cooling_down":visual_cooling_down,
        "library_lifecycle":{"failed_operations":library_failed,"failed_permanent_deletions":purge_failed,"cleanup_error":lifecycle_error,
            "last_checked_at":lifecycle.and_then(|r|r.get::<Option<i64>,_>("checked_at"))},
        "last_full_snapshot_at":last,"independent_backup_verified":false,
        "database_filesystem_free_bytes":null}),
    )
}
pub async fn status(State(app): State<App>, a: Auth) -> Result<Json<Value>> {
    if !a.scopes.iter().any(|s| s == "ops") {
        a.account()?;
    }
    if a.library.is_some() || a.album.is_some() {
        return Err(crate::Error::forbidden());
    }
    if !a.admin {
        return Err(crate::Error::forbidden());
    }
    Ok(Json(report(&app).await?))
}
