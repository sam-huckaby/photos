use crate::db as sqlx;
use crate::{api::finalize_asset, id, storage, App};
use serde_json::{json, Value};
use sqlx::Row;
use std::path::Path;

pub async fn inspect(app: &App, source: &Path) -> anyhow::Result<Value> {
    let source = source.canonicalize()?;
    anyhow::ensure!(source.is_dir(), "Source must be a directory");
    let originals = app.config.originals.canonicalize()?;
    anyhow::ensure!(
        !originals.starts_with(&source) && !source.starts_with(&originals),
        "Source and managed storage must be separate trees"
    );
    let import = id();
    sqlx::query("INSERT INTO imports(id,source) VALUES(?,?)")
        .bind(&import)
        .bind(source.to_string_lossy().as_ref())
        .execute(&app.db)
        .await?;
    let source_clone = source.clone();
    let files = tokio::task::spawn_blocking(move || -> anyhow::Result<Vec<std::path::PathBuf>> {
        let mut files = vec![];
        for entry in walkdir::WalkDir::new(source_clone).follow_links(false) {
            let entry = entry?;
            if entry.file_type().is_file() {
                files.push(entry.path().to_owned());
            }
        }
        files.sort();
        Ok(files)
    })
    .await??;
    for path in files {
        let result = async {
            let size = tokio::fs::metadata(&path).await?.len();
            let hash = storage::sha256(&path).await?;
            Ok::<_, anyhow::Error>((size, hash))
        }
        .await;
        let (size, hash, error) = match result {
            Ok((s, h)) => (s as i64, h, None),
            Err(e) => (0, String::new(), Some(e.to_string())),
        };
        sqlx::query("INSERT INTO import_files(id,import_id,source,relative_path,size,sha256,mime,error) VALUES(?,?,?,?,?,?,?,?)")
            .bind(id()).bind(&import).bind(path.to_string_lossy().as_ref()).bind(path.strip_prefix(&source)?.to_string_lossy().as_ref())
            .bind(size).bind(hash).bind(storage::mime(&path)).bind(error).execute(&app.db).await?;
    }
    report(app, &import).await
}
pub async fn report(app: &App, import: &str) -> anyhow::Result<Value> {
    let r = sqlx::query("SELECT * FROM imports WHERE id=?")
        .bind(import)
        .fetch_one(&app.db)
        .await?;
    let rows = sqlx::query("SELECT * FROM import_files WHERE import_id=? ORDER BY relative_path")
        .bind(import)
        .fetch_all(&app.db)
        .await?;
    let bytes: i64 = rows.iter().map(|r| r.get::<i64, _>("size")).sum();
    let mut formats = std::collections::BTreeMap::<String, usize>::new();
    for r in &rows {
        *formats.entry(r.get("mime")).or_default() += 1;
    }
    Ok(
        json!({"id":import,"source":r.get::<String,_>("source"),"state":r.get::<String,_>("state"),"files":rows.len(),"bytes":bytes,"formats":formats,
        "adopted":rows.iter().filter(|r|r.get::<String,_>("state")=="adopted").count(),
        "errors":rows.iter().filter_map(|r|r.get::<Option<String>,_>("error").map(|e|json!({"path":r.get::<String,_>("relative_path"),"error":e}))).collect::<Vec<_>>(),
        "unknown_files":rows.iter().filter(|r|r.get::<String,_>("mime")=="application/octet-stream").map(|r|r.get::<String,_>("relative_path")).collect::<Vec<_>>(),
        "duplicate_byte_groups":sqlx::query_scalar::<i64>("SELECT COUNT(*) FROM (SELECT sha256 FROM import_files WHERE import_id=? AND sha256<>'' GROUP BY sha256 HAVING COUNT(*)>1) duplicates").bind(import).fetch_one(&app.db).await?,
        "largest_file_bytes":rows.iter().map(|r|r.get::<i64,_>("size")).max().unwrap_or(0),
        "items":rows.iter().map(|r|json!({"id":r.get::<String,_>("id"),"path":r.get::<String,_>("relative_path"),"state":r.get::<String,_>("state"),"pair_key":r.get::<Option<String>,_>("pair_key")})).collect::<Vec<_>>(),
        "pairing_note":"No filename-based automatic pairing. Use import pair for reviewed genuine Live Photo pairs."}),
    )
}
pub async fn pair(app: &App, import: &str, still: &str, motion: &str) -> anyhow::Result<Value> {
    let mut tx = app.db.begin().await?;
    let rows =
        sqlx::query("SELECT * FROM import_files WHERE import_id=? AND relative_path IN (?,?)")
            .bind(import)
            .bind(still)
            .bind(motion)
            .fetch_all(&mut *tx)
            .await?;
    anyhow::ensure!(
        rows.len() == 2,
        "Both distinct paths must exist in this inventory"
    );
    for r in &rows {
        anyhow::ensure!(
            ["inventoried", "staged"].contains(&r.get::<String, _>("state").as_str()),
            "Pair only before adoption"
        );
        anyhow::ensure!(
            r.get::<Option<String>, _>("pair_key").is_none(),
            "File already paired"
        );
        let mime: String = r.get("mime");
        if r.get::<String, _>("relative_path") == still {
            anyhow::ensure!(mime.starts_with("image/"), "Still must be an image");
        } else {
            anyhow::ensure!(mime.starts_with("video/"), "Motion must be a video");
        }
    }
    let asset = id();
    sqlx::query("UPDATE import_files SET pair_key=?,asset_id=? WHERE import_id=? AND relative_path IN (?,?)")
        .bind(&asset).bind(&asset).bind(import).bind(still).bind(motion).execute(&mut *tx).await?;
    tx.commit().await?;
    Ok(json!({"asset_id":asset,"still":still,"motion":motion,"reviewed_pair":true}))
}
pub async fn stage(app: &App, import: &str, destination: &Path) -> anyhow::Result<Value> {
    tokio::fs::create_dir_all(destination).await?;
    let destination = destination.canonicalize()?;
    let source: String = sqlx::query_scalar("SELECT source FROM imports WHERE id=?")
        .bind(import)
        .fetch_one(&app.db)
        .await?;
    anyhow::ensure!(
        !destination.starts_with(&source),
        "Safety copy cannot live inside the source"
    );
    let rows = sqlx::query("SELECT * FROM import_files WHERE import_id=? AND state<>'adopted'")
        .bind(import)
        .fetch_all(&app.db)
        .await?;
    anyhow::ensure!(
        rows.iter()
            .all(|r| r.get::<Option<String>, _>("error").is_none()),
        "Resolve inventory errors first"
    );
    let remaining: u64 = rows
        .iter()
        .filter(|r| r.get::<Option<String>, _>("safety_path").is_none())
        .map(|r| r.get::<i64, _>("size") as u64)
        .sum();
    app.capacity(&destination, remaining)
        .map_err(|e| anyhow::anyhow!(e.1))?;
    for r in rows {
        let target = destination
            .join(import)
            .join(r.get::<String, _>("relative_path"));
        app.capacity(
            &destination,
            if target.exists() {
                0
            } else {
                r.get::<i64, _>("size") as u64
            },
        )
        .map_err(|e| anyhow::anyhow!(e.1))?;
        storage::durable_copy(
            Path::new(&r.get::<String, _>("source")),
            &target,
            r.get("sha256"),
        )
        .await?;
        sqlx::query("UPDATE import_files SET safety_path=?,state='staged',error=NULL WHERE id=?")
            .bind(target.to_string_lossy().as_ref())
            .bind(r.get::<String, _>("id"))
            .execute(&app.db)
            .await?;
    }
    sqlx::query("UPDATE imports SET state='staged' WHERE id=?")
        .bind(import)
        .execute(&app.db)
        .await?;
    report(app, import).await
}
pub async fn adopt(
    app: &App,
    import: &str,
    library: &str,
    move_files: bool,
) -> anyhow::Result<Value> {
    app.check_originals().map_err(|e| anyhow::anyhow!(e.1))?;
    let exists: i64 = sqlx::query_scalar("SELECT COUNT(*) FROM libraries WHERE id=? AND state='active' AND NOT EXISTS(SELECT 1 FROM library_operations o WHERE o.destination_id=libraries.id AND o.state='transferring')")
        .bind(library)
        .fetch_one(&app.db)
        .await?;
    anyhow::ensure!(exists == 1, "Library is unavailable or not active");
    let rows = sqlx::query("SELECT * FROM import_files WHERE import_id=? ORDER BY relative_path")
        .bind(import)
        .fetch_all(&app.db)
        .await?;
    if !move_files {
        let remaining: u64 = rows
            .iter()
            .filter(|r| {
                r.get::<String, _>("state") != "adopted"
                    && r.get::<Option<String>, _>("destination").is_none()
            })
            .map(|r| r.get::<i64, _>("size") as u64)
            .sum();
        app.capacity(&app.config.originals, remaining)
            .map_err(|e| anyhow::anyhow!(e.1))?;
    }
    for r in rows {
        if r.get::<String, _>("state") == "adopted" {
            continue;
        }
        let result=async {
            anyhow::ensure!(r.get::<Option<String>,_>("error").is_none(),"File has inventory error");
            let source_string:String=r.get("source");let source=Path::new(&source_string);
            let expected:String=r.get("sha256");let rid:String=r.get("id");
            let asset=r.get::<Option<String>,_>("asset_id").unwrap_or_else(id);
            let destination=r.get::<Option<String>,_>("destination").map(std::path::PathBuf::from)
                .unwrap_or_else(||app.resource_path(library,&asset,1,&rid));
            if move_files {
                let safety=r.get::<Option<String>,_>("safety_path").ok_or_else(||anyhow::anyhow!("Verified safety copy required for moves"))?;
                anyhow::ensure!(storage::sha256(Path::new(&safety)).await?==expected,"Safety copy verification failed");
                #[cfg(unix)] {
                    use std::os::unix::fs::MetadataExt;
                    if source.exists() {
                        anyhow::ensure!(std::fs::metadata(source)?.dev()==std::fs::metadata(&app.config.originals)?.dev(),"Move adoption requires the same filesystem");
                    }
                }
            }
            // Persist intended destination before any rename, so a crash is reconcilable.
            sqlx::query("UPDATE import_files SET destination=?,asset_id=?,state='adopting' WHERE id=?")
                .bind(destination.to_string_lossy().as_ref()).bind(&asset).bind(&rid).execute(&app.db).await?;
            if destination.exists() {
                anyhow::ensure!(storage::sha256(&destination).await?==expected,"Managed destination differs");
            }else{
                anyhow::ensure!(storage::sha256(source).await?==expected,"Source changed since inventory");
                tokio::fs::create_dir_all(destination.parent().unwrap()).await?;
                if move_files {
                    tokio::fs::rename(source,&destination).await?;
                    storage::sync_parent(&destination).await?;storage::sync_parent(source).await?;
                }else{
                    app.capacity(&app.config.originals,r.get::<i64,_>("size") as u64).map_err(|e|anyhow::anyhow!(e.1))?;
                    storage::durable_copy(source,&destination,&expected).await?;
                }
            }
            let mime:String=r.get("mime");
            let paired=r.get::<Option<String>,_>("pair_key").is_some();
            let name=Path::new(&r.get::<String,_>("relative_path")).file_name().unwrap_or_default().to_string_lossy().into_owned();
            let mut tx=app.db.begin().await?;
            sqlx::query("INSERT INTO assets(id,library_id,name,media_type) VALUES(?,?,?,?) ON CONFLICT DO NOTHING")
                .bind(&asset).bind(library).bind(&name).bind(if paired {"live"}else if mime.starts_with("video/"){"video"}else{"photo"}).execute(&mut *tx).await?;
            sqlx::query("INSERT INTO renditions(asset_id,version,expected_resources) VALUES(?,1,?) ON CONFLICT DO NOTHING").bind(&asset).bind(if paired {2i64}else{1}).execute(&mut *tx).await?;
            sqlx::query("INSERT INTO resources(id,asset_id,version,role,name,mime,size,sha256,path,status,source_path) VALUES(?,?,1,?,?,?,?,?,?,'verified',?) ON CONFLICT DO NOTHING")
                .bind(&rid).bind(&asset).bind(if paired && mime.starts_with("video/"){"motion"}else if mime.starts_with("video/"){"video"}else if mime.starts_with("image/"){"still"}else{"sidecar"})
                .bind(name).bind(mime).bind(r.get::<i64,_>("size")).bind(expected).bind(destination.to_string_lossy().as_ref()).bind(source_string).execute(&mut *tx).await?;
            tx.commit().await?;
            let verified:i64=sqlx::query_scalar("SELECT COUNT(*) FROM resources WHERE asset_id=? AND version=1 AND status='verified'").bind(&asset).fetch_one(&app.db).await?;
            if verified==if paired {2}else{1} {finalize_asset(app,&asset,1).await.map_err(|e|anyhow::anyhow!(e.1))?;}
            sqlx::query("UPDATE import_files SET state='adopted',error=NULL WHERE id=?").bind(&rid).execute(&app.db).await?;
            Ok::<_,anyhow::Error>(())
        }.await;
        if let Err(error) = result {
            sqlx::query("UPDATE import_files SET error=? WHERE id=?")
                .bind(error.to_string())
                .bind(r.get::<String, _>("id"))
                .execute(&app.db)
                .await?;
            // Stop on first error, preserving a clear retry point and all other files.
            return Err(error);
        }
    }
    sqlx::query("UPDATE imports SET state='adopted' WHERE id=?")
        .bind(import)
        .execute(&app.db)
        .await?;
    report(app, import).await
}
pub async fn verify(app: &App, import: &str) -> anyhow::Result<Value> {
    let rows = sqlx::query("SELECT * FROM import_files WHERE import_id=?")
        .bind(import)
        .fetch_all(&app.db)
        .await?;
    let mut failures = vec![];
    for r in &rows {
        let result = async {
            let destination = r
                .get::<Option<String>, _>("destination")
                .ok_or_else(|| anyhow::anyhow!("Not adopted"))?;
            anyhow::ensure!(
                storage::sha256(Path::new(&destination)).await? == r.get::<String, _>("sha256"),
                "Hash mismatch"
            );
            anyhow::ensure!(
                tokio::fs::metadata(destination).await?.len() == r.get::<i64, _>("size") as u64,
                "Size mismatch"
            );
            Ok::<_, anyhow::Error>(())
        }
        .await;
        if let Err(e) = result {
            failures.push(json!({"path":r.get::<String,_>("relative_path"),"error":e.to_string()}));
        }
    }
    if failures.is_empty() {
        sqlx::query("UPDATE imports SET state='verified' WHERE id=?")
            .bind(import)
            .execute(&app.db)
            .await?;
    }
    Ok(json!({"id":import,"verified":failures.is_empty(),"files":rows.len(),"failures":failures}))
}
pub async fn retry_errors(app: &App, import: &str) -> anyhow::Result<()> {
    // Only clear transient adoption errors, not unreadable inventory entries without hashes.
    sqlx::query("UPDATE import_files SET error=NULL WHERE import_id=? AND sha256<>''")
        .bind(import)
        .execute(&app.db)
        .await?;
    Ok(())
}
