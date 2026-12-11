//! Full indexed-source snapshots. Originals, sidecars, empty directories and Trash
//! are copied together. No filesystem mutation of a source is ever performed.
use crate::{db, sources, storage, App};
use serde::{Deserialize, Serialize};
use sqlx::Row;
use std::{
    collections::BTreeMap,
    path::{Component, Path, PathBuf},
};

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct File {
    pub relative_path: PathBuf,
    pub size: u64,
    pub sha256: String,
}
#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct Tree {
    pub id: String,
    pub path: PathBuf,
    pub files: Vec<File>,
    pub directories: Vec<PathBuf>,
}
pub fn relative(path: &Path) -> anyhow::Result<()> {
    anyhow::ensure!(
        !path.as_os_str().is_empty()
            && path.components().all(|c| matches!(c, Component::Normal(_))),
        "Unsafe snapshot relative path"
    );
    Ok(())
}
pub fn separate(a: &Path, b: &Path) -> anyhow::Result<()> {
    anyhow::ensure!(
        !a.starts_with(b) && !b.starts_with(a),
        "Backup/restore storage paths must not overlap"
    );
    // canonicalize does not resolve Linux bind-mount aliases (or all
    // case-insensitive aliases). Compare existing root/ancestor identities too.
    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        for (root, other) in [(a, b), (b, a)] {
            if let Ok(identity) = std::fs::metadata(root) {
                for ancestor in other.ancestors() {
                    if let Ok(candidate) = std::fs::metadata(ancestor) {
                        anyhow::ensure!(
                            identity.dev() != candidate.dev() || identity.ino() != candidate.ino(),
                            "Backup/restore paths alias the same storage subtree"
                        );
                    }
                }
            }
        }
    }
    Ok(())
}
pub fn empty(root: &Path, marker: bool) -> anyhow::Result<()> {
    anyhow::ensure!(
        root.is_dir() && root.canonicalize()? == root,
        "Restore roots must be existing canonical directories"
    );
    for entry in std::fs::read_dir(root)? {
        let entry = entry?;
        anyhow::ensure!(
            marker && entry.file_name() == ".photos-library" && entry.file_type()?.is_file(),
            "Restore requires empty destination directories"
        );
    }
    Ok(())
}
async fn inventory(root: &Path) -> anyhow::Result<(Vec<File>, Vec<PathBuf>)> {
    let root = root.to_path_buf();
    let scan = root.clone();
    let entries = tokio::task::spawn_blocking(move || -> anyhow::Result<Vec<(PathBuf, bool)>> {
        let mut entries = vec![];
        for item in walkdir::WalkDir::new(&scan)
            .follow_links(false)
            .min_depth(1)
        {
            let item = item?;
            anyhow::ensure!(
                item.file_type().is_file() || item.file_type().is_dir(),
                "Snapshot refuses symlinks and special files; nothing was removed"
            );
            let path = item.path().strip_prefix(&scan)?.to_path_buf();
            relative(&path)?;
            entries.push((path, item.file_type().is_dir()));
        }
        entries.sort();
        Ok(entries)
    })
    .await??;
    let mut files = vec![];
    let mut directories = vec![];
    for (relative, is_dir) in entries {
        if is_dir {
            directories.push(relative);
            continue;
        }
        let path = root_join_checked(root.as_path(), &relative)?;
        let before = tokio::fs::metadata(&path).await?;
        let hash = storage::sha256(&path).await?;
        let after = tokio::fs::metadata(&path).await?;
        anyhow::ensure!(
            before.len() == after.len() && before.modified()? == after.modified()?,
            "Source changed during snapshot"
        );
        files.push(File {
            relative_path: relative,
            size: after.len(),
            sha256: hash,
        });
    }
    Ok((files, directories))
}
fn root_join_checked(root: &Path, path: &Path) -> anyhow::Result<PathBuf> {
    relative(path)?;
    let joined = root.join(path);
    anyhow::ensure!(
        joined.canonicalize()? == joined,
        "Snapshot refuses symlinked paths"
    );
    Ok(joined)
}
pub async fn collect(app: &App, destination: &Path) -> anyhow::Result<Vec<Tree>> {
    let unfinished: i64 =
        db::query_scalar("SELECT count(*) FROM source_operations WHERE state<>'done'")
            .fetch_one(&app.db)
            .await?;
    anyhow::ensure!(
        unfinished == 0,
        "Recover unfinished indexed Trash/Restore operations before taking a backup"
    );
    let rows = db::query("SELECT id FROM library_sources WHERE NOT retired ORDER BY id")
        .fetch_all(&app.db)
        .await?;
    let mut trees = vec![];
    for row in rows {
        let id: String = row.get("id");
        relative(Path::new(&id))?;
        anyhow::ensure!(
            Path::new(&id).components().count() == 1,
            "Invalid source identifier"
        );
        let path = sources::source_ready(app, &id).await?;
        separate(&path, destination)?;
        let (files, directories) = inventory(&path).await?;
        trees.push(Tree {
            id,
            path,
            files,
            directories,
        });
    }
    Ok(trees)
}
pub async fn copy(app: &App, destination: &Path, trees: &[Tree]) -> anyhow::Result<()> {
    for tree in trees {
        anyhow::ensure!(
            sources::source_ready(app, &tree.id).await? == tree.path,
            "Source identity changed"
        );
        let target = destination.join("sources").join(&tree.id);
        tokio::fs::create_dir_all(&target).await?;
        for dir in &tree.directories {
            relative(dir)?;
            tokio::fs::create_dir_all(target.join(dir)).await?;
        }
        for file in &tree.files {
            app.capacity(&target, file.size)
                .map_err(|e| anyhow::anyhow!(e.1))?;
            let path = root_join_checked(&tree.path, &file.relative_path)?;
            storage::durable_copy(&path, &target.join(&file.relative_path), &file.sha256).await?;
        }
        sync_directories(&target, &tree.directories).await?;
        verify_unchanged(app, tree).await?;
    }
    Ok(())
}
pub async fn verify_unchanged(app: &App, tree: &Tree) -> anyhow::Result<()> {
    anyhow::ensure!(
        sources::source_ready(app, &tree.id).await? == tree.path,
        "Source identity changed"
    );
    let (files, dirs) = inventory(&tree.path).await?;
    anyhow::ensure!(
        files == tree.files && dirs == tree.directories,
        "Source tree changed during backup; stop all external writers and retry"
    );
    Ok(())
}
pub fn mappings(
    app: &App,
    backup: &Path,
    trees: &[Tree],
    supplied: &BTreeMap<String, PathBuf>,
) -> anyhow::Result<BTreeMap<String, PathBuf>> {
    anyhow::ensure!(
        trees.len() == supplied.len(),
        "Supply exactly one --source-root SOURCE_ID=/new/empty/root for every indexed source"
    );
    let mut roots: BTreeMap<String, PathBuf> = BTreeMap::new();
    let originals = app.config.originals.canonicalize()?;
    empty(&originals, true)?;
    for tree in trees {
        let target = supplied
            .get(&tree.id)
            .ok_or_else(|| anyhow::anyhow!("Missing explicit source restore mapping"))?;
        empty(target, false)?;
        anyhow::ensure!(
            app.config
                .ingest_roots
                .iter()
                .filter_map(|p| p.canonicalize().ok())
                .any(|p| target.starts_with(p)),
            "Restore source must be under PHOTOS_INGEST_ROOTS"
        );
        for protected in [
            backup.to_path_buf(),
            originals.clone(),
            app.config.data.canonicalize()?,
            app.config.cache.canonicalize()?,
        ] {
            separate(target, &protected)?;
        }
        for original in trees {
            separate(target, &original.path)?;
        }
        for existing in roots.values() {
            separate(target, existing)?;
        }
        roots.insert(tree.id.clone(), target.clone());
    }
    Ok(roots)
}
pub async fn verify_files(backup: &Path, trees: &[Tree]) -> anyhow::Result<()> {
    let mut ids = std::collections::HashSet::new();
    for tree in trees {
        relative(Path::new(&tree.id))?;
        anyhow::ensure!(
            Path::new(&tree.id).components().count() == 1 && ids.insert(&tree.id),
            "Duplicate/invalid source identifier"
        );
        let root = backup.join("sources").join(&tree.id);
        anyhow::ensure!(root.canonicalize()? == root, "Unsafe backup source root");
        let (files, dirs) = inventory(&root).await?;
        anyhow::ensure!(
            files == tree.files && dirs == tree.directories,
            "Incomplete or changed indexed-source snapshot"
        );
    }
    Ok(())
}
pub async fn restore_files(
    app: &App,
    backup: &Path,
    trees: &[Tree],
    roots: &BTreeMap<String, PathBuf>,
) -> anyhow::Result<()> {
    for tree in trees {
        let root = &roots[&tree.id];
        for dir in &tree.directories {
            relative(dir)?;
            tokio::fs::create_dir_all(root.join(dir)).await?;
        }
        for file in &tree.files {
            app.capacity(root, file.size)
                .map_err(|e| anyhow::anyhow!(e.1))?;
            storage::durable_copy(
                &backup
                    .join("sources")
                    .join(&tree.id)
                    .join(&file.relative_path),
                &root.join(&file.relative_path),
                &file.sha256,
            )
            .await?;
        }
        sync_directories(root, &tree.directories).await?;
    }
    Ok(())
}
async fn sync_directories(root: &Path, dirs: &[PathBuf]) -> anyhow::Result<()> {
    for dir in dirs.iter().rev() {
        let path = root.join(dir);
        tokio::fs::File::open(&path).await?.sync_all().await?;
        storage::sync_parent(&path).await?;
    }
    tokio::fs::File::open(root).await?.sync_all().await?;
    storage::sync_parent(root).await?;
    Ok(())
}
fn rebase(path: &str, old: &Path, new: &Path) -> anyhow::Result<String> {
    let relative_path = Path::new(path).strip_prefix(old)?;
    relative(relative_path)?;
    Ok(new.join(relative_path).to_string_lossy().into_owned())
}
pub async fn rebind(
    tx: &mut sqlx::PgConnection,
    trees: &[Tree],
    roots: &BTreeMap<String, PathBuf>,
) -> anyhow::Result<()> {
    for tree in trees {
        let new = &roots[&tree.id];
        let actual: String = db::query_scalar("SELECT path FROM library_sources WHERE id=?")
            .bind(&tree.id)
            .fetch_one(&mut *tx)
            .await?;
        anyhow::ensure!(
            Path::new(&actual) == tree.path,
            "Source manifest/catalog mismatch"
        );
        #[cfg(unix)]
        {
            use std::os::unix::fs::MetadataExt;
            let meta = std::fs::metadata(new)?;
            db::query("UPDATE library_sources SET path=?,device=?,inode=? WHERE id=?")
                .bind(new.to_string_lossy().as_ref())
                .bind(meta.dev() as i64)
                .bind(meta.ino() as i64)
                .bind(&tree.id)
                .execute(&mut *tx)
                .await?;
        }
        for r in db::query("SELECT r.id,r.path,r.source_path FROM resources r JOIN assets a ON a.id=r.asset_id WHERE a.source_id=?")
            .bind(&tree.id).fetch_all(&mut *tx).await? {
            let path:Option<String>=r.get("path");
            let original:Option<String>=r.get("source_path");
            db::query("UPDATE resources SET path=?,source_path=? WHERE id=?")
                .bind(path.map(|p|rebase(&p,&tree.path,new)).transpose()?)
                .bind(original.map(|p|rebase(&p,&tree.path,new)).transpose()?)
                .bind(r.get::<String,_>("id")).execute(&mut *tx).await?;
        }
        for r in db::query("SELECT f.id,f.path FROM index_files f JOIN library_ingests i ON i.id=f.run_id WHERE i.source_id=?")
            .bind(&tree.id).fetch_all(&mut *tx).await? {
            db::query("UPDATE index_files SET path=? WHERE id=?").bind(rebase(r.get("path"),&tree.path,new)?)
                .bind(r.get::<String,_>("id")).execute(&mut *tx).await?;
        }
        for r in db::query("SELECT m.id,m.from_path,m.to_path FROM source_moves m JOIN source_operations o ON o.id=m.operation_id JOIN assets a ON a.id=o.asset_id WHERE a.source_id=?")
            .bind(&tree.id).fetch_all(&mut *tx).await? {
            db::query("UPDATE source_moves SET from_path=?,to_path=? WHERE id=?")
                .bind(rebase(r.get("from_path"),&tree.path,new)?).bind(rebase(r.get("to_path"),&tree.path,new)?)
                .bind(r.get::<String,_>("id")).execute(&mut *tx).await?;
        }
    }
    db::query("UPDATE library_ingests SET state='paused',error='Paused after restore; review sources before resuming' WHERE state NOT IN ('done','cancelled')")
        .execute(&mut *tx).await?;
    db::query("SELECT setval(pg_get_serial_sequence('library_ingests','sequence'),GREATEST(COALESCE(max(sequence),1),1),max(sequence) IS NOT NULL) FROM library_ingests").execute(&mut *tx).await?;
    Ok(())
}
