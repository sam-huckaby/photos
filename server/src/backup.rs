//! Consistent PostgreSQL backup plus streaming, schema-versioned portable restore.
use crate::{db, source_backup, storage, App};
use futures_util::TryStreamExt;
use serde_json::{json, Value};
use sqlx::Row;
use std::{
    collections::BTreeMap,
    path::{Path, PathBuf},
};
use tokio::io::{AsyncBufReadExt, AsyncWriteExt};
const TABLES: &[&str] = &[
    "users",
    "libraries",
    "library_sources",
    "memberships",
    "tokens",
    "assets",
    "renditions",
    "resources",
    "uploads",
    "albums",
    "album_assets",
    "device_items",
    "changes",
    "jobs",
    "previews",
    "imports",
    "import_files",
    "media_tickets",
    "tags",
    "asset_tags",
    "visual_settings",
    "library_ingests",
    "index_files",
    "indexed_paths",
    "source_operations",
    "source_moves",
    "library_operations",
    "library_operation_assets",
    "resource_purges",
    "indexed_purge_requests",
    "lifecycle_health",
];
pub async fn create(
    app: &App,
    destination: &Path,
    include_originals: bool,
) -> anyhow::Result<Value> {
    let purging: i64 = db::query_scalar("SELECT count(*) FROM assets WHERE file_state='purging'")
        .fetch_one(&app.db)
        .await?;
    let intents: i64 = db::query_scalar("SELECT count(*) FROM resource_purges")
        .fetch_one(&app.db)
        .await?;
    anyhow::ensure!(
        purging == 0 && intents == 0,
        "Finish interrupted permanent deletion before taking a snapshot"
    );
    let external: i64 = db::query_scalar("SELECT count(*) FROM library_sources WHERE NOT retired")
        .fetch_one(&app.db)
        .await?;
    anyhow::ensure!(
        external == 0 || include_originals,
        "Indexed libraries require --include-originals for a complete source/tree/Trash snapshot"
    );
    anyhow::ensure!(!destination.exists(), "Backup destination must not exist");
    let parent = destination
        .parent()
        .filter(|p| !p.as_os_str().is_empty())
        .unwrap_or_else(|| Path::new("."));
    let destination = parent.canonicalize()?.join(
        destination
            .file_name()
            .ok_or_else(|| anyhow::anyhow!("Invalid backup destination"))?,
    );
    for protected in [&app.config.originals, &app.config.data, &app.config.cache] {
        source_backup::separate(&destination, &protected.canonicalize()?)?;
    }
    let sources = source_backup::collect(app, &destination).await?;
    let source_bytes = sources
        .iter()
        .flat_map(|tree| &tree.files)
        .fold(0_u64, |total, file| total.saturating_add(file.size));
    let managed_bytes: i64 = db::query_scalar(
        "SELECT COALESCE(sum(size),0)::bigint FROM
        (SELECT DISTINCT r.path,r.size FROM resources r JOIN assets a ON a.id=r.asset_id
         WHERE r.status='verified' AND a.source_id IS NULL) files",
    )
    .fetch_one(&app.db)
    .await?;
    let database_bytes: i64 = db::query_scalar(
        "SELECT COALESCE(sum(pg_total_relation_size(c.oid)),0)::bigint
        FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname=? AND c.relkind IN ('r','p','m')",
    )
    .bind(&app.config.database_schema)
    .fetch_one(&app.db)
    .await?;
    let estimate = source_bytes
        .saturating_add(if include_originals {
            managed_bytes.max(0) as u64
        } else {
            0
        })
        .saturating_add((database_bytes.max(0) as u64).saturating_mul(8))
        .saturating_add(64 * 1024 * 1024);
    app.capacity(destination.parent().unwrap(), estimate)
        .map_err(|e| anyhow::anyhow!(e.1))?;
    tokio::fs::create_dir(&destination).await?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        tokio::fs::set_permissions(&destination, std::fs::Permissions::from_mode(0o700)).await?;
    }
    app.capacity(&destination, 1024 * 1024)
        .map_err(|e| anyhow::anyhow!(e.1))?;
    let mut tx = app.db.begin().await?;
    db::query("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        .execute(&mut *tx)
        .await?;
    let version: i64 = db::query_scalar("SELECT max(version) FROM _sqlx_migrations")
        .fetch_one(&mut *tx)
        .await?;
    let snapshot: String = db::query_scalar("SELECT pg_export_snapshot()")
        .fetch_one(&mut *tx)
        .await?;
    let dump = std::env::var("PHOTOS_PG_BIN")
        .map(|s| PathBuf::from(s).join("pg_dump"))
        .unwrap_or_else(|_| PathBuf::from("pg_dump"));
    let url = url::Url::parse(&app.config.database_url)?;
    let mut command = tokio::process::Command::new(dump);
    command
        .kill_on_drop(true)
        .env("PGCONNECT_TIMEOUT", "10")
        .env("PGDATABASE", url.path().trim_start_matches('/'))
        .env("PGHOST", url.host_str().unwrap_or("127.0.0.1"))
        .env("PGPORT", url.port().unwrap_or(5432).to_string())
        .env(
            "PGUSER",
            percent_encoding::percent_decode_str(url.username())
                .decode_utf8()?
                .as_ref(),
        )
        .env(
            "PGPASSWORD",
            percent_encoding::percent_decode_str(url.password().unwrap_or(""))
                .decode_utf8()?
                .as_ref(),
        );
    for (key, value) in url.query_pairs() {
        if let Some(environment) = match key.as_ref() {
            "sslmode" => Some("PGSSLMODE"),
            "sslrootcert" => Some("PGSSLROOTCERT"),
            _ => None,
        } {
            command.env(environment, value.as_ref());
        }
    }
    let output = tokio::time::timeout(
        std::time::Duration::from_secs(900),
        command
            .args([
                "--no-password",
                "--lock-wait-timeout=10s",
                "--format=custom",
                "--no-owner",
                "--no-acl",
                "--snapshot",
                &snapshot,
                "--schema",
                &app.config.database_schema,
                "--file",
            ])
            .arg(destination.join("photos.dump"))
            .output(),
    )
    .await??;
    anyhow::ensure!(
        output.status.success(),
        "pg_dump failed; no complete backup was created"
    );
    let mut file = tokio::io::BufWriter::new(
        tokio::fs::File::create(destination.join("catalog.jsonl")).await?,
    );
    for table in TABLES {
        let statement = format!("SELECT row_to_json(t)::text AS row FROM \"{table}\" t");
        let mut rows = sqlx::query(&statement).fetch(&mut *tx);
        while let Some(row) = rows.try_next().await? {
            let row: Value = serde_json::from_str(row.get("row"))?;
            file.write_all(format!("{}\n", json!({"table":table,"row":row})).as_bytes())
                .await?;
        }
    }
    file.flush().await?;
    file.get_ref().sync_all().await?;
    source_backup::copy(app, &destination, &sources).await?;
    let indexed_files: BTreeMap<(&str, &Path), (&str, u64)> = sources
        .iter()
        .flat_map(|tree| {
            tree.files.iter().map(move |file| {
                (
                    (tree.id.as_str(), file.relative_path.as_path()),
                    (file.sha256.as_str(), file.size),
                )
            })
        })
        .collect();
    let rows = db::query("SELECT r.*,a.source_id FROM resources r JOIN assets a ON a.id=r.asset_id WHERE r.status='verified'")
        .fetch_all(&mut *tx)
        .await?;
    let mut manifest = vec![];
    for row in rows {
        let path = PathBuf::from(row.get::<String, _>("path"));
        let sid: Option<String> = row.get("source_id");
        let relative = if let Some(sid) = &sid {
            let tree = sources
                .iter()
                .find(|s| &s.id == sid)
                .ok_or_else(|| anyhow::anyhow!("Missing source snapshot"))?;
            let relative = path.strip_prefix(&tree.path)?;
            anyhow::ensure!(
                indexed_files
                    .get(&(sid.as_str(), relative))
                    .is_some_and(|(hash, size)| *hash == row.get::<String, _>("sha256")
                        && *size == row.get::<i64, _>("size") as u64),
                "Catalog/source bytes differ; do not claim a complete backup"
            );
            relative
        } else {
            path.strip_prefix(&app.config.originals)?
        };
        source_backup::relative(relative)?;
        if include_originals && sid.is_none() {
            app.check_originals().map_err(|e| anyhow::anyhow!(e.1))?;
            let target = destination.join("originals").join(relative);
            app.capacity(
                &destination,
                if target.exists() {
                    0
                } else {
                    row.get::<i64, _>("size") as u64
                },
            )
            .map_err(|e| anyhow::anyhow!(e.1))?;
            storage::durable_copy(&path, &target, row.get("sha256")).await?;
        }
        manifest.push(json!({"resource_id":row.get::<String,_>("id"),"relative_path":relative,"source_id":sid,"size":row.get::<i64,_>("size"),"sha256":row.get::<String,_>("sha256")}));
    }
    tx.commit().await?;
    for tree in &sources {
        source_backup::verify_unchanged(app, tree).await?;
    }
    source_backup::verify_files(&destination, &sources).await?;
    let catalog_hash = storage::sha256(&destination.join("catalog.jsonl")).await?;
    let dump_hash = storage::sha256(&destination.join("photos.dump")).await?;
    tokio::fs::File::open(destination.join("photos.dump"))
        .await?
        .sync_all()
        .await?;
    write_synced(&destination.join("manifest.json"), &serde_json::to_vec_pretty(&json!({
        "format":if external>0 {"photos-postgres-v2"}else{"photos-postgres-v1"},
        "migration_version":version,"database_schema":app.config.database_schema,"created_at":crate::now(),"resources":manifest,"sources":sources,
        "catalog_sha256":catalog_hash,"dump_sha256":dump_hash
    }))?).await?;
    write_synced(
        &destination.join("COMPLETE"),
        if include_originals {
            b"full"
        } else {
            b"metadata-only"
        },
    )
    .await?;
    db::query("INSERT INTO backup_runs(id,completed_at,is_full,resources,indexed_sources) VALUES(?,?,?,?,?)")
        .bind(crate::id()).bind(crate::now()).bind(include_originals).bind(manifest.len() as i64)
        .bind(sources.len() as i64).execute(&app.db).await?;
    Ok(
        json!({"resources":manifest.len(),"originals_copied":include_originals,"native_dump":destination.join("photos.dump")}),
    )
}
pub async fn restore(app: &App, source: &Path) -> anyhow::Result<Value> {
    restore_with_sources(app, source, &BTreeMap::new()).await
}
pub async fn restore_with_sources(
    app: &App,
    source: &Path,
    mappings: &BTreeMap<String, PathBuf>,
) -> anyhow::Result<Value> {
    let source = &source.canonicalize()?;
    anyhow::ensure!(
        tokio::fs::read_to_string(source.join("COMPLETE")).await? == "full",
        "Restore requires a complete full backup"
    );
    let manifest: Value =
        serde_json::from_slice(&tokio::fs::read(source.join("manifest.json")).await?)?;
    anyhow::ensure!(
        manifest["format"] == "photos-postgres-v1" || manifest["format"] == "photos-postgres-v2",
        "Unsupported backup format; legacy SQLite backups require the legacy restore tool"
    );
    for (file, field) in [
        ("catalog.jsonl", "catalog_sha256"),
        ("photos.dump", "dump_sha256"),
    ] {
        if let Some(expected) = manifest[field].as_str() {
            anyhow::ensure!(
                storage::sha256(&source.join(file)).await? == expected,
                "Backup catalog/dump checksum differs"
            );
        }
    }
    let trees: Vec<source_backup::Tree> =
        serde_json::from_value(manifest.get("sources").cloned().unwrap_or(json!([])))?;
    let roots = source_backup::mappings(app, source, &trees, mappings)?;
    source_backup::verify_files(source, &trees).await?;
    let version: i64 = db::query_scalar("SELECT max(version) FROM _sqlx_migrations")
        .fetch_one(&app.db)
        .await?;
    anyhow::ensure!(
        manifest["migration_version"].as_i64() == Some(version),
        "Restore schema version differs; retain the native dump for version-specific recovery"
    );
    for table in TABLES {
        let count: i64 = db::query_scalar(&format!("SELECT count(*) FROM \"{table}\""))
            .fetch_one(&app.db)
            .await?;
        anyhow::ensure!(count == 0, "Restore requires an empty application schema");
    }
    app.check_originals().map_err(|e| anyhow::anyhow!(e.1))?;
    let resources = manifest["resources"]
        .as_array()
        .ok_or_else(|| anyhow::anyhow!("Missing resources"))?;
    for row in resources {
        let relative = Path::new(
            row["relative_path"]
                .as_str()
                .ok_or_else(|| anyhow::anyhow!("Invalid path"))?,
        );
        source_backup::relative(relative)?;
        anyhow::ensure!(
            !relative.is_absolute()
                && relative
                    .components()
                    .all(|c| matches!(c, std::path::Component::Normal(_))),
            "Unsafe manifest path"
        );
        let sid = row["source_id"].as_str();
        let backup_root = if let Some(sid) = sid {
            anyhow::ensure!(roots.contains_key(sid), "Unknown resource source");
            source.join("sources").join(sid)
        } else {
            source.join("originals")
        };
        let original = backup_root.join(relative);
        anyhow::ensure!(
            original
                .canonicalize()?
                .starts_with(backup_root.canonicalize()?),
            "Backup contains an external symlink"
        );
        anyhow::ensure!(
            storage::sha256(&original).await? == row["sha256"].as_str().unwrap_or(""),
            "Backup checksum differs"
        );
        if sid.is_some() {
            continue;
        }
        let target = app.config.originals.join(relative);
        app.capacity(
            &app.config.originals,
            if target.exists() {
                0
            } else {
                row["size"].as_u64().unwrap_or(u64::MAX)
            },
        )
        .map_err(|e| anyhow::anyhow!(e.1))?;
        storage::durable_copy(&original, &target, row["sha256"].as_str().unwrap()).await?;
    }
    source_backup::restore_files(app, source, &trees, &roots).await?;
    let mut tx = app.db.begin().await?;
    db::query("SET CONSTRAINTS ALL DEFERRED")
        .execute(&mut *tx)
        .await?;
    let mut lines =
        tokio::io::BufReader::new(tokio::fs::File::open(source.join("catalog.jsonl")).await?)
            .lines();
    while let Some(line) = lines.next_line().await? {
        let entry: Value = serde_json::from_str(&line)?;
        let table = entry["table"]
            .as_str()
            .ok_or_else(|| anyhow::anyhow!("Missing table"))?;
        anyhow::ensure!(TABLES.contains(&table), "Unknown backup table");
        db::query(&format!(
            "INSERT INTO \"{table}\" SELECT * FROM json_populate_record(NULL::\"{table}\",?::json)"
        ))
        .bind(entry["row"].to_string())
        .execute(&mut *tx)
        .await?;
    }
    for row in resources {
        if row["source_id"].is_string() {
            continue;
        }
        db::query("UPDATE resources SET path=? WHERE id=?")
            .bind(
                app.config
                    .originals
                    .join(row["relative_path"].as_str().unwrap())
                    .to_string_lossy()
                    .as_ref(),
            )
            .bind(row["resource_id"].as_str().unwrap())
            .execute(&mut *tx)
            .await?;
    }
    source_backup::rebind(&mut tx, &trees, &roots).await?;
    db::query("UPDATE uploads SET \"offset\"=0 WHERE resource_id IN (SELECT id FROM resources WHERE status='pending')")
        .execute(&mut *tx).await?;
    db::query("DELETE FROM media_tickets")
        .execute(&mut *tx)
        .await?;
    db::query("DELETE FROM previews").execute(&mut *tx).await?;
    // Embeddings/jobs are derived cache, not portable originals. Require an
    // explicit re-enable before rebuilding on a restored installation.
    db::query("UPDATE visual_settings SET enabled=false,paused=true")
        .execute(&mut *tx)
        .await?;
    db::query("UPDATE jobs SET status='pending',error=NULL")
        .execute(&mut *tx)
        .await?;
    db::query("SELECT setval(pg_get_serial_sequence('changes','sequence'),GREATEST(COALESCE(max(sequence),1),1),max(sequence) IS NOT NULL) FROM changes").execute(&mut *tx).await?;
    tx.commit().await?;
    Ok(json!({"verified_resources":resources.len(),"restored":true}))
}
async fn write_synced(path: &Path, bytes: &[u8]) -> anyhow::Result<()> {
    let mut file = tokio::fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(path)
        .await?;
    file.write_all(bytes).await?;
    file.sync_all().await?;
    storage::sync_parent(path).await?;
    Ok(())
}
