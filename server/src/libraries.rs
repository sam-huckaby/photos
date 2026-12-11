//! Owner-driven catalog transfer, durable library deletion, and bounded retention.
//! Filesystem changes always use the existing source journal or an unlink intent.
use crate::{auth::Auth, db, id, now, App, Error, Result};
use axum::{
    extract::{Path, State},
    Json,
};
use serde::Deserialize;
use serde_json::{json, Value};
use sqlx::Row;

pub async fn active(app: &App, library: &str) -> Result<()> {
    let state: Option<String> = db::query_scalar("SELECT state FROM libraries WHERE id=?")
        .bind(library)
        .fetch_optional(&app.db)
        .await?;
    if state.as_deref() != Some("active") {
        return Err(Error::conflict("Library is not active"));
    }
    Ok(())
}

async fn owner(app: &App, a: &Auth, library: &str) -> Result<()> {
    a.account()?;
    a.library(app, library, "read").await?;
    let owner: Option<String> = db::query_scalar("SELECT owner_id FROM libraries WHERE id=?")
        .bind(library)
        .fetch_one(&app.db)
        .await?;
    if owner.as_deref() != Some(&a.user) {
        return Err(Error::forbidden());
    }
    Ok(())
}

pub async fn detail(app: &App, library: &str) -> Result<Value> {
    let operation = db::query("SELECT * FROM library_operations WHERE library_id=? ORDER BY (state NOT IN ('done','cancelled')) DESC,created_at DESC,id DESC LIMIT 1")
        .bind(library).fetch_optional(&app.db).await?;
    let counts = db::query(
        "SELECT count(*) FILTER(WHERE source_id IS NULL) AS managed,
        count(*) FILTER(WHERE source_id IS NOT NULL) AS indexed
        FROM assets WHERE library_id=? AND deleted_at IS NOT NULL AND purged_at IS NULL",
    )
    .bind(library)
    .fetch_one(&app.db)
    .await?;
    let pending: i64 = db::query_scalar("SELECT count(*) FROM library_operation_assets i JOIN library_operations o ON o.id=i.operation_id WHERE o.library_id=? AND o.state NOT IN ('done','cancelled') AND i.state='pending'")
        .bind(library).fetch_one(&app.db).await?;
    let errors=db::query("SELECT id,name,purge_error FROM assets WHERE library_id=? AND purge_error IS NOT NULL ORDER BY id LIMIT 20").bind(library).fetch_all(&app.db).await?;
    Ok(
        json!({"managed_trash":counts.get::<i64,_>("managed"),"indexed_trash":counts.get::<i64,_>("indexed"),
        "cleanup_errors":errors.iter().map(|r|json!({"id":r.get::<String,_>("id"),"name":r.get::<String,_>("name"),"error":r.get::<String,_>("purge_error")})).collect::<Vec<_>>(),
        "pending":pending,"operation":operation.map(|o|json!({"id":o.get::<String,_>("id"),"mode":o.get::<String,_>("mode"),
        "state":o.get::<String,_>("state"),"error":o.get::<Option<String>,_>("error"),"destination_id":o.get::<Option<String>,_>("destination_id")}))}),
    )
}

#[derive(Deserialize)]
pub struct DeleteInput {
    mode: String,
    destination_id: Option<String>,
    new_library_name: Option<String>,
}

pub async fn start(
    State(app): State<App>,
    a: Auth,
    Path(library): Path<String>,
    Json(v): Json<DeleteInput>,
) -> Result<Json<Value>> {
    let _gate = app.lifecycle.write().await;
    owner(&app, &a, &library).await?;
    active(&app, &library).await?;
    let incoming: i64 = db::query_scalar(
        "SELECT count(*) FROM library_operations WHERE destination_id=? AND state='transferring'",
    )
    .bind(&library)
    .fetch_one(&app.db)
    .await?;
    if incoming > 0 {
        return Err(Error::conflict(
            "Wait for the incoming library transfer to finish",
        ));
    }
    if !["transfer", "delete"].contains(&v.mode.as_str()) {
        return Err(Error::bad("Choose transfer or delete"));
    }
    let unfinished: i64 = db::query_scalar("SELECT count(*) FROM assets a WHERE library_id=? AND
        (file_state<>'ready' OR EXISTS(SELECT 1 FROM renditions r WHERE r.asset_id=a.id AND r.state='pending')
         OR EXISTS(SELECT 1 FROM source_operations o WHERE o.asset_id=a.id AND o.state<>'done')
         OR EXISTS(SELECT 1 FROM indexed_purge_requests p WHERE p.asset_id=a.id))")
        .bind(&library).fetch_one(&app.db).await?;
    if unfinished != 0 {
        return Err(Error::conflict("Complete unfinished uploads and retry unfinished file operations before deleting this library"));
    }
    let mut tx = app.db.begin().await?;
    let destination = if v.mode == "transfer" {
        match (&v.destination_id, &v.new_library_name) {
            (Some(destination), None) if destination != &library => {
                let valid: i64 = db::query_scalar(
                    "SELECT count(*) FROM libraries WHERE id=? AND owner_id=? AND state='active'",
                )
                .bind(destination)
                .bind(&a.user)
                .fetch_one(&mut *tx)
                .await?;
                if valid != 1 {
                    return Err(Error::bad("Choose an active destination library you own"));
                }
                Some(destination.clone())
            }
            (None, Some(name)) if !name.trim().is_empty() && name.len() <= 200 => {
                let destination = id();
                db::query("INSERT INTO libraries(id,name,owner_id) VALUES(?,?,?)")
                    .bind(&destination)
                    .bind(name.trim())
                    .bind(&a.user)
                    .execute(&mut *tx)
                    .await?;
                db::query("INSERT INTO memberships VALUES(?,?)")
                    .bind(&a.user)
                    .bind(&destination)
                    .execute(&mut *tx)
                    .await?;
                Some(destination)
            }
            _ => {
                return Err(Error::bad(
                    "Choose exactly one existing or new destination library",
                ))
            }
        }
    } else {
        if v.destination_id.is_some() || v.new_library_name.is_some() {
            return Err(Error::bad("Deletion cannot have a destination"));
        }
        None
    };
    if let Some(destination) = &destination {
        let collisions: i64 = db::query_scalar("SELECT count(*) FROM device_items s JOIN device_items d ON d.device_id=s.device_id AND d.local_id=s.local_id WHERE s.library_id=? AND d.library_id=?")
            .bind(&library).bind(destination).fetch_one(&mut *tx).await?;
        if collisions > 0 {
            return Err(Error::conflict("Destination has overlapping device records; choose a new library to preserve provenance"));
        }
    }
    let operation = id();
    db::query("INSERT INTO library_operations(id,library_id,mode,destination_id,state,created_at,updated_at) VALUES(?,?,?,?,?,?,?)")
        .bind(&operation).bind(&library).bind(&v.mode).bind(&destination)
        .bind(if v.mode=="transfer" {"transferring"}else{"trashing"}).bind(now()).bind(now()).execute(&mut *tx).await?;
    // Only these assets are eligible for cancellation's restore. Intent commits before any file moves.
    if v.mode == "delete" {
        db::query("INSERT INTO library_operation_assets(operation_id,asset_id) SELECT ?,id FROM assets WHERE library_id=? AND deleted_at IS NULL AND purged_at IS NULL")
            .bind(&operation).bind(&library).execute(&mut *tx).await?;
    }
    db::query("UPDATE libraries SET state=? WHERE id=?")
        .bind(if v.mode == "transfer" {
            "transferring"
        } else {
            "deleting"
        })
        .bind(&library)
        .execute(&mut *tx)
        .await?;
    db::query("UPDATE tokens SET revoked=1 WHERE library_id=? OR album_id IN (SELECT id FROM albums WHERE library_id=?)").bind(&library).bind(&library).execute(&mut *tx).await?;
    db::query("UPDATE library_ingests SET state='paused' WHERE source_id IN (SELECT id FROM library_sources WHERE library_id=?) AND state IN ('queued','running')")
        .bind(&library).execute(&mut *tx).await?;
    db::query("UPDATE visual_settings SET paused=true WHERE library_id=?")
        .bind(&library)
        .execute(&mut *tx)
        .await?;
    tx.commit().await?;
    Ok(Json(
        json!({"id":operation,"state":if v.mode=="transfer" {"transferring"}else{"deleting"},"destination_id":destination}),
    ))
}

pub async fn cancel(
    State(app): State<App>,
    a: Auth,
    Path(library): Path<String>,
) -> Result<Json<Value>> {
    let _gate = app.lifecycle.write().await;
    owner(&app, &a, &library).await?;
    let mut tx = app.db.begin().await?;
    let changed = db::query("UPDATE library_operations SET state='restoring',error=NULL,updated_at=? WHERE library_id=? AND mode='delete' AND state IN ('trashing','waiting')")
        .bind(now()).bind(&library).execute(&mut *tx).await?;
    if changed.rows_affected() == 0 {
        return Err(Error::conflict("No cancellable library deletion"));
    }
    db::query("UPDATE library_operation_assets SET state='pending' WHERE operation_id IN (SELECT id FROM library_operations WHERE library_id=? AND state='restoring')")
        .bind(&library).execute(&mut *tx).await?;
    db::query("UPDATE libraries SET empty_indexed=false WHERE id=?")
        .bind(&library)
        .execute(&mut *tx)
        .await?;
    db::query("DELETE FROM indexed_purge_requests WHERE asset_id IN (SELECT id FROM assets WHERE library_id=? AND file_state<>'purging')").bind(&library).execute(&mut *tx).await?;
    tx.commit().await?;
    Ok(Json(json!({"state":"restoring"})))
}

pub async fn empty_indexed(
    State(app): State<App>,
    a: Auth,
    Path(library): Path<String>,
) -> Result<Json<Value>> {
    let _gate = app.lifecycle.write().await;
    owner(&app, &a, &library).await?;
    let restoring: i64 = db::query_scalar("SELECT count(*) FROM library_operations WHERE library_id=? AND state IN ('trashing','restoring','transferring')")
        .bind(&library).fetch_one(&app.db).await?;
    if restoring > 0 {
        return Err(Error::conflict(
            "Wait for the current library operation to finish",
        ));
    }
    let mut tx = app.db.begin().await?;
    db::query("INSERT INTO indexed_purge_requests(asset_id,created_at) SELECT id,? FROM assets WHERE library_id=? AND source_id IS NOT NULL AND deleted_at IS NOT NULL AND purged_at IS NULL AND file_state='ready' ON CONFLICT DO NOTHING")
        .bind(now()).bind(&library).execute(&mut *tx).await?;
    db::query("UPDATE libraries SET empty_indexed=true WHERE id=?")
        .bind(library)
        .execute(&mut *tx)
        .await?;
    tx.commit().await?;
    Ok(Json(json!({"queued":true})))
}

async fn transfer(app: &App, operation: &str, library: &str, destination: &str) -> Result<()> {
    active(app, destination).await?;
    let mut tx = app.db.begin().await?;
    db::query("INSERT INTO changes(library_id,asset_id,kind) SELECT ?,id,'transferred' FROM assets WHERE library_id=?").bind(destination).bind(library).execute(&mut *tx).await?;
    // Whole source registrations move together; their absolute paths and move journals stay intact.
    for table in ["assets", "albums", "library_sources", "device_items"] {
        db::query(&format!(
            "UPDATE {table} SET library_id=? WHERE library_id=?"
        ))
        .bind(destination)
        .bind(library)
        .execute(&mut *tx)
        .await?;
    }
    let tags = db::query("SELECT id,name FROM tags WHERE library_id=?")
        .bind(library)
        .fetch_all(&mut *tx)
        .await?;
    for tag in tags {
        let old: String = tag.get("id");
        let name: String = tag.get("name");
        let existing: Option<String> =
            db::query_scalar("SELECT id FROM tags WHERE library_id=? AND name=?")
                .bind(destination)
                .bind(&name)
                .fetch_optional(&mut *tx)
                .await?;
        if let Some(existing) = existing {
            db::query("INSERT INTO asset_tags(asset_id,tag_id) SELECT asset_id,? FROM asset_tags WHERE tag_id=? ON CONFLICT DO NOTHING").bind(existing).bind(&old).execute(&mut *tx).await?;
            db::query("DELETE FROM asset_tags WHERE tag_id=?")
                .bind(&old)
                .execute(&mut *tx)
                .await?;
            db::query("DELETE FROM tags WHERE id=?")
                .bind(old)
                .execute(&mut *tx)
                .await?;
        } else {
            db::query("UPDATE tags SET library_id=? WHERE id=?")
                .bind(destination)
                .bind(old)
                .execute(&mut *tx)
                .await?;
        }
    }
    db::query("UPDATE library_operations SET state='done',error=NULL,updated_at=? WHERE id=?")
        .bind(now())
        .bind(operation)
        .execute(&mut *tx)
        .await?;
    db::query("UPDATE libraries SET state='removed' WHERE id=?")
        .bind(library)
        .execute(&mut *tx)
        .await?;
    db::query("DELETE FROM memberships WHERE library_id=?")
        .bind(library)
        .execute(&mut *tx)
        .await?;
    tx.commit().await?;
    Ok(())
}

async fn advance(app: &App, o: &sqlx::postgres::PgRow) -> Result<()> {
    let operation: String = o.get("id");
    let library: String = o.get("library_id");
    let state: String = o.get("state");
    if state == "transferring" {
        return transfer(
            app,
            &operation,
            &library,
            &o.get::<String, _>("destination_id"),
        )
        .await;
    }
    if state == "waiting" {
        return Ok(());
    }
    let item=db::query("SELECT a.* FROM library_operation_assets i JOIN assets a ON a.id=i.asset_id WHERE i.operation_id=? AND i.state='pending' ORDER BY a.id LIMIT 1")
        .bind(&operation).fetch_optional(&app.db).await?;
    if let Some(item) = item {
        let asset: String = item.get("id");
        if item.get::<Option<i64>, _>("purged_at").is_none()
            && item.get::<String, _>("file_state") != "purging"
        {
            if state == "restoring" {
                // Finish a crash-interrupted trash move before reversing it.
                let pending_trash: i64=db::query_scalar("SELECT count(*) FROM source_operations WHERE asset_id=? AND operation='trash' AND state<>'done'").bind(&asset).fetch_one(&app.db).await?;
                if pending_trash > 0 {
                    crate::sources::set_trash(app, &asset, true).await?;
                }
                if item.get::<Option<i64>, _>("deleted_at").is_some() || pending_trash > 0 {
                    crate::sources::set_trash(app, &asset, false).await?;
                }
            } else {
                crate::sources::set_trash(app, &asset, true).await?;
            }
        }
        db::query(
            "UPDATE library_operation_assets SET state='done' WHERE operation_id=? AND asset_id=?",
        )
        .bind(&operation)
        .bind(asset)
        .execute(&app.db)
        .await?;
    } else {
        let mut tx = app.db.begin().await?;
        db::query("UPDATE library_operations SET state=?,error=NULL,updated_at=? WHERE id=?")
            .bind(if state == "restoring" {
                "cancelled"
            } else {
                "waiting"
            })
            .bind(now())
            .bind(&operation)
            .execute(&mut *tx)
            .await?;
        if state == "restoring" {
            db::query("UPDATE libraries SET state='active' WHERE id=?")
                .bind(&library)
                .execute(&mut *tx)
                .await?;
        }
        tx.commit().await?;
    }
    Ok(())
}

/// One asset per operation per tick; no unbounded filesystem sweep.
pub async fn tick(app: &App) -> Result<()> {
    let _gate = app.lifecycle.write().await;
    let operations=db::query("SELECT * FROM library_operations WHERE state NOT IN ('done','cancelled') ORDER BY updated_at LIMIT 8").fetch_all(&app.db).await?;
    for o in operations {
        let result = advance(app, &o).await;
        let error = result.err().map(|e| e.1);
        db::query("UPDATE library_operations SET error=?,updated_at=? WHERE id=?")
            .bind(error)
            .bind(now())
            .bind(o.get::<String, _>("id"))
            .execute(&app.db)
            .await?;
    }
    let mut failure = crate::media::retention_batch_locked(app, 2, false)
        .await
        .err();
    let indexed=db::query("SELECT a.id FROM assets a JOIN indexed_purge_requests p ON p.asset_id=a.id
        WHERE a.source_id IS NOT NULL AND a.deleted_at IS NOT NULL AND a.purged_at IS NULL AND a.purge_retry_at<=? ORDER BY p.created_at,a.id LIMIT 2")
        .bind(now()).fetch_all(&app.db).await?;
    for asset in indexed {
        match crate::media::purge_asset_locked(app, asset.get("id"), true).await {
            Ok(()) => {
                db::query("DELETE FROM indexed_purge_requests WHERE asset_id=?")
                    .bind(asset.get::<String, _>("id"))
                    .execute(&app.db)
                    .await?;
            }
            Err(error) => {
                db::query("UPDATE assets SET purge_error='Indexed deletion paused; check source identity, checksums and server logs',purge_retry_at=? WHERE id=?").bind(now()+300).bind(asset.get::<String,_>("id")).execute(&app.db).await?;
                failure = Some(error);
            }
        }
    }
    db::query("UPDATE libraries SET empty_indexed=false WHERE empty_indexed AND NOT EXISTS(SELECT 1 FROM indexed_purge_requests p JOIN assets a ON a.id=p.asset_id WHERE a.library_id=libraries.id)")
        .execute(&app.db).await?;
    let mut tx = app.db.begin().await?;
    db::query("UPDATE libraries SET state='removed' WHERE state='deleting'
        AND EXISTS(SELECT 1 FROM library_operations o WHERE o.library_id=libraries.id AND o.state='waiting')
        AND NOT EXISTS(SELECT 1 FROM assets a WHERE a.library_id=libraries.id AND a.purged_at IS NULL)")
        .execute(&mut *tx).await?;
    db::query("UPDATE library_operations SET state='done',error=NULL WHERE state='waiting' AND library_id IN (SELECT id FROM libraries WHERE state='removed')").execute(&mut *tx).await?;
    db::query("UPDATE library_sources SET retired=true WHERE NOT retired AND library_id IN (SELECT id FROM libraries WHERE state='removed')
        AND NOT EXISTS(SELECT 1 FROM assets a WHERE a.source_id=library_sources.id AND a.purged_at IS NULL)").execute(&mut *tx).await?;
    db::query("UPDATE library_ingests SET state='cancelled',updated_at=? WHERE state NOT IN ('done','cancelled') AND source_id IN (SELECT id FROM library_sources WHERE retired)")
        .bind(now()).execute(&mut *tx).await?;
    db::query("DELETE FROM memberships WHERE library_id IN (SELECT id FROM libraries WHERE state='removed')").execute(&mut *tx).await?;
    tx.commit().await?;
    failure.map_or(Ok(()), Err)
}

pub async fn worker(app: App) {
    loop {
        let result = tick(&app).await;
        let error = result.err().map(|e| e.1);
        if let Some(error) = &error {
            tracing::error!(%error,"library lifecycle/retention paused safely");
        }
        let _=db::query("INSERT INTO lifecycle_health(id,checked_at,error) VALUES(1,?,?) ON CONFLICT(id) DO UPDATE SET checked_at=excluded.checked_at,error=excluded.error").bind(now()).bind(error).execute(&app.db).await;
        tokio::time::sleep(std::time::Duration::from_secs(5)).await;
    }
}
