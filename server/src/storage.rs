use crate::{App, Error, Result};
use axum::http::StatusCode;
use sha2::{Digest, Sha256};
use std::path::{Path, PathBuf};
use tokio::io::AsyncReadExt;

pub async fn sha256(path: &Path) -> anyhow::Result<String> {
    let mut file = tokio::fs::File::open(path).await?;
    let mut hasher = Sha256::new();
    let mut buffer = vec![0; 1024 * 1024];
    loop {
        let count = file.read(&mut buffer).await?;
        if count == 0 {
            break;
        }
        hasher.update(&buffer[..count]);
    }
    Ok(hex::encode(hasher.finalize()))
}
pub fn mime(path: &Path) -> &'static str {
    match path
        .extension()
        .and_then(|e| e.to_str())
        .unwrap_or("")
        .to_ascii_lowercase()
        .as_str()
    {
        "jpg" | "jpeg" => "image/jpeg",
        "png" => "image/png",
        "heic" | "heif" => "image/heic",
        "webp" => "image/webp",
        "gif" => "image/gif",
        "mp4" | "m4v" => "video/mp4",
        "mov" => "video/quicktime",
        "webm" => "video/webm",
        _ => "application/octet-stream",
    }
}
impl App {
    pub fn reserve_space(&self, path: &Path, bytes: u64) -> Result<SpaceReservation> {
        #[cfg(unix)]
        let device = {
            use std::os::unix::fs::MetadataExt;
            std::fs::metadata(path)?.dev()
        };
        #[cfg(not(unix))]
        let device = 0;
        let mut reservations = self
            .reservations
            .lock()
            .map_err(|_| Error::bad("Space accounting unavailable"))?;
        let reserved = *reservations.get(&device).unwrap_or(&0);
        let available = fs2::available_space(path)?;
        if available
            < reserved
                .saturating_add(bytes)
                .saturating_add(self.config.reserve_bytes)
        {
            return Err(Error(
                StatusCode::INSUFFICIENT_STORAGE,
                "Free-space reserve reached, including pending writes".into(),
            ));
        }
        reservations.insert(device, reserved.saturating_add(bytes));
        Ok(SpaceReservation {
            reservations: self.reservations.clone(),
            device,
            bytes,
        })
    }
    pub fn check_originals(&self) -> Result<()> {
        if !self.config.originals.is_dir()
            || (self.config.require_marker
                && !self.config.originals.join(".photos-library").is_file())
        {
            return Err(Error(
                StatusCode::SERVICE_UNAVAILABLE,
                "Original media mount is unavailable".into(),
            ));
        }
        Ok(())
    }
    pub fn capacity(&self, path: &Path, additional: u64) -> Result<u64> {
        let available = fs2::available_space(path)?;
        if available < additional.saturating_add(self.config.reserve_bytes) {
            return Err(Error(
                StatusCode::INSUFFICIENT_STORAGE,
                "Free-space reserve reached; work paused".into(),
            ));
        }
        Ok(available)
    }
    pub fn resource_path(
        &self,
        library: &str,
        asset: &str,
        version: i64,
        resource: &str,
    ) -> PathBuf {
        self.config
            .originals
            .join(library)
            .join(asset)
            .join(version.to_string())
            .join(resource)
    }
}
pub struct SpaceReservation {
    reservations: std::sync::Arc<std::sync::Mutex<std::collections::HashMap<u64, u64>>>,
    device: u64,
    bytes: u64,
}
impl Drop for SpaceReservation {
    fn drop(&mut self) {
        if let Ok(mut reservations) = self.reservations.lock() {
            if let Some(value) = reservations.get_mut(&self.device) {
                *value = value.saturating_sub(self.bytes);
            }
        }
    }
}

pub async fn durable_copy(source: &Path, destination: &Path, expected: &str) -> anyhow::Result<()> {
    if destination.exists() {
        anyhow::ensure!(
            sha256(destination).await? == expected,
            "Existing destination differs"
        );
        sync_parent(destination).await?;
        return Ok(());
    }
    tokio::fs::create_dir_all(
        destination
            .parent()
            .ok_or_else(|| anyhow::anyhow!("No parent"))?,
    )
    .await?;
    let temp = destination.with_extension("partial");
    tokio::fs::copy(source, &temp).await?;
    tokio::fs::OpenOptions::new()
        .write(true)
        .open(&temp)
        .await?
        .sync_all()
        .await?;
    anyhow::ensure!(sha256(&temp).await? == expected, "Copy verification failed");
    tokio::fs::rename(&temp, destination).await?;
    sync_parent(destination).await?;
    Ok(())
}
pub async fn sync_parent(path: &Path) -> anyhow::Result<()> {
    let parent = path
        .parent()
        .ok_or_else(|| anyhow::anyhow!("No parent"))?
        .to_path_buf();
    tokio::task::spawn_blocking(move || -> anyhow::Result<()> {
        std::fs::File::open(parent)?.sync_all()?;
        Ok(())
    })
    .await??;
    Ok(())
}
