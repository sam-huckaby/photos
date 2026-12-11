use crate::db as sqlx;
use crate::{id, now, App};
use serde_json::{json, Value};
use sqlx::Row;
use std::{
    path::{Path, PathBuf},
    process::Stdio,
    time::Duration,
};
use tokio::{io::AsyncReadExt, process::Command};

async fn command_output(mut command: Command, seconds: u64) -> anyhow::Result<Vec<u8>> {
    command
        .kill_on_drop(true)
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::null());
    let mut child = command.spawn()?;
    let stdout = child
        .stdout
        .take()
        .ok_or_else(|| anyhow::anyhow!("Missing output"))?;
    let operation = async {
        let mut bytes = vec![];
        stdout
            .take(2 * 1024 * 1024 + 1)
            .read_to_end(&mut bytes)
            .await?;
        anyhow::ensure!(
            bytes.len() <= 2 * 1024 * 1024,
            "Media metadata exceeds limit"
        );
        anyhow::ensure!(child.wait().await?.success(), "Media tool failed");
        Ok(bytes)
    };
    tokio::time::timeout(Duration::from_secs(seconds), operation).await?
}
pub async fn probe(path: &Path) -> anyhow::Result<Value> {
    let mut command = Command::new("ffprobe");
    command.args(["-v","error","-show_stream_groups","-show_entries","format=duration:format_tags=creation_time,com.apple.quicktime.content.identifier:stream=index,width,height,codec_name,codec_type:stream_tags=creation_time,com.apple.quicktime.content.identifier:stream_side_data=rotation:stream_group","-of","json"]).arg(path);
    let mut value: Value = serde_json::from_slice(&command_output(command, 30).await?)?;
    for stream in value["streams"].as_array().into_iter().flatten() {
        let pixels = stream["width"]
            .as_u64()
            .unwrap_or(0)
            .saturating_mul(stream["height"].as_u64().unwrap_or(0));
        anyhow::ensure!(
            pixels <= 100_000_000,
            "Image dimensions exceed 100 megapixel decode limit"
        );
    }
    for group in value["stream_groups"].as_array().into_iter().flatten() {
        for component in group["components"].as_array().into_iter().flatten() {
            let pixels = component["coded_width"]
                .as_u64()
                .unwrap_or(0)
                .saturating_mul(component["coded_height"].as_u64().unwrap_or(0));
            anyhow::ensure!(
                pixels <= 100_000_000,
                "HEIF grid exceeds 100 megapixel decode limit"
            );
        }
    }
    let path = path.to_owned();
    if let Ok(Ok(fields)) = tokio::task::spawn_blocking(move || -> anyhow::Result<Value> {
        let file = std::fs::File::open(path)?;
        // TIFF/HEIF metadata parsers may read the container into memory. Never
        // hand them an unbounded multi-gigabyte file.
        use std::io::Read;
        let mut bytes = vec![];
        file.take(16 * 1024 * 1024).read_to_end(&mut bytes)?;
        let exif = exif::Reader::new().read_from_container(&mut std::io::Cursor::new(bytes))?;
        let mut fields = serde_json::Map::new();
        let degrees = |tag: exif::Tag, reference: exif::Tag| -> Option<f64> {
            let field = exif.get_field(tag, exif::In::PRIMARY)?;
            let exif::Value::Rational(values) = &field.value else {
                return None;
            };
            if values.len() != 3 || values.iter().any(|v| v.denom == 0) {
                return None;
            }
            let n = |index: usize| values[index].num as f64 / values[index].denom as f64;
            let exif::Value::Ascii(references) =
                &exif.get_field(reference, exif::In::PRIMARY)?.value
            else {
                return None;
            };
            let sign = references.first()?.first().copied()?;
            Some(
                (n(0) + n(1) / 60.0 + n(2) / 3600.0)
                    * if sign == b'S' || sign == b'W' {
                        -1.0
                    } else {
                        1.0
                    },
            )
        };
        if let (Some(latitude), Some(longitude)) = (
            degrees(exif::Tag::GPSLatitude, exif::Tag::GPSLatitudeRef),
            degrees(exif::Tag::GPSLongitude, exif::Tag::GPSLongitudeRef),
        ) {
            if let Ok(point) = crate::geo::Coordinate::new(latitude, longitude) {
                fields.insert("coordinates".into(), json!(point));
            }
        }
        if let Some(orientation) = exif
            .get_field(exif::Tag::Orientation, exif::In::PRIMARY)
            .and_then(|f| f.value.get_uint(0))
        {
            fields.insert("orientation_value".into(), json!(orientation));
        }
        for field in exif.fields().take(128) {
            fields.insert(
                field.tag.to_string(),
                json!(field
                    .display_value()
                    .with_unit(&exif)
                    .to_string()
                    .chars()
                    .take(2048)
                    .collect::<String>()),
            );
        }
        Ok(Value::Object(fields))
    })
    .await
    {
        value["exif"] = fields;
    }
    Ok(value)
}
pub fn capture_date(meta: &Value) -> Option<String> {
    meta["exif"]["DateTimeOriginal"]
        .as_str()
        .filter(|v| v.is_ascii() && v.len() >= 19)
        .map(|v| {
            let first = &v[..19];
            format!("{}T{}", first[..10].replace(':', "-"), &first[11..])
        })
        .or_else(|| {
            meta["format"]["tags"]["creation_time"]
                .as_str()
                .map(str::to_owned)
        })
        .or_else(|| {
            meta["streams"]
                .as_array()?
                .iter()
                .find_map(|s| s["tags"]["creation_time"].as_str().map(str::to_owned))
        })
}
pub fn content_identifier(meta: &Value) -> Option<String> {
    meta["format"]["tags"]["com.apple.quicktime.content.identifier"]
        .as_str()
        .map(str::to_owned)
        .or_else(|| {
            meta["streams"].as_array()?.iter().find_map(|s| {
                s["tags"]["com.apple.quicktime.content.identifier"]
                    .as_str()
                    .map(str::to_owned)
            })
        })
}
pub fn dimensions(metadata: &Value) -> Option<(u64, u64)> {
    let group = metadata["stream_groups"].as_array().and_then(|groups| {
        groups
            .iter()
            .find(|g| g["type"] == "Tile Grid" && g["disposition"]["default"] == 1)
            .or_else(|| groups.iter().find(|g| g["type"] == "Tile Grid"))
    });
    let item = group.and_then(|g| g["components"].get(0)).or_else(|| {
        metadata["streams"].as_array()?.iter().find(|s| {
            s["width"].as_u64().is_some_and(|w| w > 0)
                && s["height"].as_u64().is_some_and(|h| h > 0)
        })
    })?;
    let (width, height) = (item["width"].as_u64()?, item["height"].as_u64()?);
    if [5, 6, 7, 8].contains(&metadata["exif"]["orientation_value"].as_u64().unwrap_or(1)) {
        Some((height, width))
    } else {
        Some((width, height))
    }
}
fn cache_size(app: &App) -> u64 {
    app.cache_used.load(std::sync::atomic::Ordering::Relaxed)
}
fn adjust_cache(app: &App, old: u64, new: u64) {
    let _ = app.cache_used.try_update(
        std::sync::atomic::Ordering::Relaxed,
        std::sync::atomic::Ordering::Relaxed,
        |value| Some(value.saturating_sub(old).saturating_add(new)),
    );
}
async fn generate(
    app: &App,
    asset: &str,
    version: i64,
    kind: &str,
    source: &Path,
    width: u32,
    metadata: &Value,
) -> anyhow::Result<()> {
    let _cache_guard = app.cache_writes.lock().await;
    let _space = app
        .reserve_space(&app.config.cache, 32 * 1024 * 1024)
        .map_err(|e| anyhow::anyhow!(e.1))?;
    anyhow::ensure!(
        cache_size(app).saturating_add(32 * 1024 * 1024) <= app.config.cache_limit_bytes,
        "Preview cache limit reached"
    );
    let directory = app.config.cache.join(asset).join(version.to_string());
    tokio::fs::create_dir_all(&directory).await?;
    let partial = directory.join(format!("{kind}.partial.jpg"));
    let final_path = directory.join(format!("{kind}.jpg"));
    let old_partial = tokio::fs::metadata(&partial)
        .await
        .map(|m| m.len())
        .unwrap_or(0);
    let old_final = tokio::fs::metadata(&final_path)
        .await
        .map(|m| m.len())
        .unwrap_or(0);
    let scale =
        format!("scale='min({width},iw)':'min({width},ih)':force_original_aspect_ratio=decrease");
    let grid = tile_grid_filter(metadata, &scale)?;
    let mut command = Command::new("ffmpeg");
    command
        .args([
            "-v",
            "error",
            "-nostdin",
            "-y",
            "-threads",
            "1",
            "-filter_threads",
            "1",
        ])
        .args(["-filter_complex_threads", "1"]);
    if grid.is_some() {
        command.arg("-noautorotate");
    }
    command.arg("-i").arg(source);
    if let Some(filter) = grid {
        command.args(["-filter_complex", &filter, "-map", "[out]"]);
    } else {
        command.args(["-vf", &scale]);
    }
    command
        .args(["-frames:v", "1", "-q:v", "3", "-threads", "1"])
        .args(["-f", "image2pipe", "-c:v", "mjpeg", "pipe:1"])
        .kill_on_drop(true)
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::null());
    let operation = async {
        let mut child = command.spawn()?;
        let mut output = child
            .stdout
            .take()
            .ok_or_else(|| anyhow::anyhow!("No preview output"))?
            .take(16 * 1024 * 1024 + 1);
        let mut file = tokio::fs::File::create(&partial).await?;
        let bytes = tokio::io::copy(&mut output, &mut file).await?;
        anyhow::ensure!(
            bytes > 0 && bytes <= 16 * 1024 * 1024,
            "Preview output exceeds limit"
        );
        anyhow::ensure!(
            child.wait().await?.success(),
            "Preview decoder failed; original is preserved"
        );
        file.sync_all().await?;
        Ok::<_, anyhow::Error>(())
    };
    let result = tokio::time::timeout(Duration::from_secs(120), operation).await;
    let size = tokio::fs::metadata(&partial)
        .await
        .map(|m| m.len())
        .unwrap_or(0);
    adjust_cache(app, old_partial, size);
    result??;
    anyhow::ensure!(
        size > 0 && size <= 16 * 1024 * 1024,
        "Invalid preview output"
    );
    tokio::fs::rename(&partial, &final_path).await?;
    adjust_cache(app, old_final, 0);
    sqlx::query(
        "INSERT INTO previews(asset_id,version,kind,path,mime,size) VALUES(?,?,?,?,?,?) ON CONFLICT(asset_id,version,kind) DO UPDATE SET path=excluded.path,mime=excluded.mime,size=excluded.size",
    )
    .bind(asset)
    .bind(version)
    .bind(kind)
    .bind(final_path.to_string_lossy().as_ref())
    .bind("image/jpeg")
    .bind(size as i64)
    .execute(&app.db)
    .await?;
    Ok(())
}
// HEIC commonly contains a grid of small HEVC tiles. Selecting stream zero alone
// silently produces a cropped tile, not the photo. Reconstruct only a validated
// primary grid, then apply orientation once to the assembled image.
fn tile_grid_filter(metadata: &Value, scale: &str) -> anyhow::Result<Option<String>> {
    let Some(groups) = metadata["stream_groups"].as_array() else {
        return Ok(None);
    };
    let Some(group) = groups
        .iter()
        .find(|g| g["type"] == "Tile Grid" && g["disposition"]["default"] == 1)
        .or_else(|| groups.iter().find(|g| g["type"] == "Tile Grid"))
    else {
        return Ok(None);
    };
    let component = group["components"]
        .get(0)
        .ok_or_else(|| anyhow::anyhow!("HEIF grid has no component"))?;
    let tiles = component["subcomponents"]
        .as_array()
        .ok_or_else(|| anyhow::anyhow!("HEIF grid has no tiles"))?;
    anyhow::ensure!(
        !tiles.is_empty() && tiles.len() <= 256,
        "HEIF tile count exceeds decode limit"
    );
    let streams = group["streams"]
        .as_array()
        .ok_or_else(|| anyhow::anyhow!("HEIF grid has no streams"))?;
    let number = |v: &Value| {
        v.as_u64()
            .ok_or_else(|| anyhow::anyhow!("Invalid HEIF grid coordinate"))
    };
    let width = number(&component["width"])?;
    let height = number(&component["height"])?;
    let coded_width = number(&component["coded_width"])?;
    let coded_height = number(&component["coded_height"])?;
    anyhow::ensure!(
        coded_width.saturating_mul(coded_height) <= 100_000_000,
        "HEIF grid exceeds pixel limit"
    );
    let x = number(&component["horizontal_offset"])?;
    let y = number(&component["vertical_offset"])?;
    anyhow::ensure!(
        width > 0
            && height > 0
            && x.saturating_add(width) <= coded_width
            && y.saturating_add(height) <= coded_height,
        "Invalid HEIF crop"
    );
    let mut labels = String::new();
    let mut layout = vec![];
    for tile in tiles {
        let relative = number(&tile["stream_index"])? as usize;
        let stream = streams
            .get(relative)
            .ok_or_else(|| anyhow::anyhow!("Invalid HEIF tile stream"))?;
        let index = number(&stream["index"])?;
        labels.push_str(&format!("[0:{index}]"));
        let tx = number(&tile["tile_horizontal_offset"])?;
        let ty = number(&tile["tile_vertical_offset"])?;
        anyhow::ensure!(
            tx < coded_width && ty < coded_height,
            "HEIF tile outside grid"
        );
        anyhow::ensure!(
            tx.saturating_add(number(&stream["width"])?) <= coded_width
                && ty.saturating_add(number(&stream["height"])?) <= coded_height,
            "HEIF tile exceeds grid"
        );
        layout.push(format!("{tx}_{ty}"));
    }
    let orientation = match metadata["exif"]["orientation_value"].as_u64().unwrap_or(1) {
        2 => ",hflip",
        3 => ",hflip,vflip",
        4 => ",vflip",
        5 => ",transpose=clock,hflip",
        6 => ",transpose=clock",
        7 => ",transpose=clock,vflip",
        8 => ",transpose=cclock",
        _ => "",
    };
    Ok(Some(format!("{labels}xstack=inputs={}:layout={},crop={width}:{height}:{x}:{y}{orientation},{scale}[out]",tiles.len(),layout.join("|"))))
}
pub async fn process(app: &App, asset: &str, version: i64) -> anyhow::Result<()> {
    crate::sources::guard_asset(app, asset).await?;
    app.check_originals().map_err(|e| anyhow::anyhow!(e.1))?;
    let rows=sqlx::query("SELECT * FROM resources WHERE asset_id=? AND version=? AND status='verified' ORDER BY CASE role WHEN 'still' THEN 0 WHEN 'video' THEN 1 ELSE 2 END")
        .bind(asset).bind(version).fetch_all(&app.db).await?;
    let row = rows.first().ok_or_else(|| anyhow::anyhow!("No resource"))?;
    let source = PathBuf::from(row.get::<String, _>("path"));
    let metadata = probe(&source).await?;
    let dimensions = dimensions(&metadata);
    if let Ok(point) =
        serde_json::from_value::<crate::geo::Coordinate>(metadata["exif"]["coordinates"].clone())
    {
        sqlx::query("UPDATE assets SET latitude=?,longitude=? WHERE id=? AND current_version=? AND location_override=0")
            .bind(point.latitude).bind(point.longitude).bind(asset).bind(version).execute(&app.db).await?;
    }
    let duration = metadata["format"]["duration"]
        .as_str()
        .and_then(|v| v.parse::<f64>().ok())
        .filter(|v| v.is_finite());
    // Tile layouts are decoder instructions, not useful catalog metadata. Keep
    // them only for this processing job rather than duplicating dozens of streams
    // in SQLite and reparsing them for each gallery page.
    let streams = if metadata["stream_groups"]
        .as_array()
        .is_some_and(|groups| groups.iter().any(|g| g["type"] == "Tile Grid"))
    {
        json!([{"codec_name":metadata["streams"][0]["codec_name"],"codec_type":"image","width":dimensions.map(|d|d.0),"height":dimensions.map(|d|d.1)}])
    } else {
        json!(metadata["streams"]
            .as_array()
            .map(|streams| streams.iter().take(8).cloned().collect::<Vec<_>>())
            .unwrap_or_default())
    };
    let compact = json!({"format":metadata["format"],"exif":metadata["exif"],"streams":streams,
        "width":dimensions.map(|d|d.0),"height":dimensions.map(|d|d.1),"duration_seconds":duration,"content_identifier":content_identifier(&metadata)});
    sqlx::query("UPDATE renditions SET metadata=? WHERE asset_id=? AND version=?")
        .bind(compact.to_string())
        .bind(asset)
        .bind(version)
        .execute(&app.db)
        .await?;
    sqlx::query(
        "UPDATE assets SET width=?,height=?,duration_seconds=? WHERE id=? AND current_version=?",
    )
    .bind(dimensions.map(|d| d.0 as i64))
    .bind(dimensions.map(|d| d.1 as i64))
    .bind(duration)
    .bind(asset)
    .bind(version)
    .execute(&app.db)
    .await?;
    if let Some(date) = capture_date(&metadata) {
        sqlx::query("UPDATE assets SET captured_at=COALESCE(captured_at,?) WHERE id=?")
            .bind(date)
            .bind(asset)
            .execute(&app.db)
            .await?;
    }
    generate(app, asset, version, "thumbnail", &source, 480, &metadata).await?;
    generate(app, asset, version, "preview", &source, 1600, &metadata).await?;
    sqlx::query("UPDATE assets SET updated_at=? WHERE id=?")
        .bind(now())
        .bind(asset)
        .execute(&app.db)
        .await?;
    let library: String = sqlx::query_scalar("SELECT library_id FROM assets WHERE id=?")
        .bind(asset)
        .fetch_one(&app.db)
        .await?;
    app.change(&library, asset, "processed")
        .await
        .map_err(|e| anyhow::anyhow!(e.1))?;
    Ok(())
}
pub async fn worker(app: App) {
    // Exactly one worker per server. A process-level file lock prevents multiple servers.
    let _ = sqlx::query("UPDATE jobs SET status='pending' WHERE status='running'")
        .execute(&app.db)
        .await;
    loop {
        let result = async {
            crate::exports::cleanup(&app).await?;
            let row = sqlx::query(
                "SELECT * FROM jobs WHERE status='pending' ORDER BY updated_at LIMIT 1",
            )
            .fetch_optional(&app.db)
            .await?;
            if let Some(row) = row {
                let job: String = row.get("id");
                let asset: String = row.get("asset_id");
                let version: i64 = row.get("version");
                sqlx::query(
                    "UPDATE jobs SET status='running',attempts=attempts+1,updated_at=? WHERE id=?",
                )
                .bind(now())
                .bind(&job)
                .execute(&app.db)
                .await?;
                let result = process(&app, &asset, version).await;
                let error = result.as_ref().err().map(|e| e.to_string());
                sqlx::query("UPDATE jobs SET status=?,error=?,updated_at=? WHERE id=?")
                    .bind(if result.is_ok() { "done" } else { "failed" })
                    .bind(error)
                    .bind(now())
                    .bind(job)
                    .execute(&app.db)
                    .await?;
            } else {
                tokio::time::sleep(Duration::from_secs(2)).await;
            }
            Ok::<_, anyhow::Error>(())
        }
        .await;
        if let Err(error) = result {
            tracing::error!(%error,"worker iteration");
            tokio::time::sleep(Duration::from_secs(5)).await;
        }
    }
}
pub async fn transcode(app: &App, asset: &str) -> anyhow::Result<()> {
    app.check_originals().map_err(|e| anyhow::anyhow!(e.1))?;
    let row=sqlx::query("SELECT r.* FROM resources r JOIN assets a ON a.id=r.asset_id AND a.current_version=r.version WHERE a.id=? AND r.role IN ('motion','video') AND r.status='verified' LIMIT 1").bind(asset).fetch_one(&app.db).await?;
    let size: i64 = row.get("size");
    let _space = app
        .reserve_space(&app.config.cache, size as u64)
        .map_err(|e| anyhow::anyhow!(e.1))?;
    anyhow::ensure!(
        cache_size(app).saturating_add(size as u64) <= app.config.cache_limit_bytes,
        "Cache capacity insufficient"
    );
    let version: i64 = row.get("version");
    let path = app.config.cache.join(asset).join(version.to_string());
    tokio::fs::create_dir_all(&path).await?;
    let temp = path.join("playback.partial.mp4");
    let dest = path.join("playback.mp4");
    let old_partial = tokio::fs::metadata(&temp)
        .await
        .map(|m| m.len())
        .unwrap_or(0);
    let old_final = tokio::fs::metadata(&dest)
        .await
        .map(|m| m.len())
        .unwrap_or(0);
    let mut command = Command::new("ffmpeg");
    command
        .args([
            "-v",
            "error",
            "-nostdin",
            "-y",
            "-threads",
            "1",
            "-filter_threads",
            "1",
            "-i",
        ])
        .arg(row.get::<String, _>("path"))
        .args([
            "-vf",
            "scale='min(1920,iw)':-2",
            "-c:v",
            "libx264",
            "-preset",
            "fast",
            "-crf",
            "24",
            "-threads",
            "1",
            "-c:a",
            "aac",
            "-movflags",
            "+faststart",
            "-fs",
            &size.to_string(),
        ])
        .arg(&temp)
        .kill_on_drop(true)
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null());
    let result = tokio::time::timeout(Duration::from_secs(3600), command.status()).await;
    let output_size = tokio::fs::metadata(&temp)
        .await
        .map(|m| m.len())
        .unwrap_or(0);
    adjust_cache(app, old_partial, output_size);
    anyhow::ensure!(result??.success(), "Transcode failed");
    anyhow::ensure!(
        output_size <= size as u64,
        "Transcode exceeded output budget"
    );
    // Size-capped ffmpeg output can be truncated; reject unless duration matches the input.
    let input = probe(&PathBuf::from(row.get::<String, _>("path"))).await?;
    let output = probe(&temp).await?;
    let duration = |v: &Value| {
        v["format"]["duration"]
            .as_str()
            .and_then(|s| s.parse::<f64>().ok())
            .unwrap_or(0.)
    };
    anyhow::ensure!(
        (duration(&input) - duration(&output)).abs() < 1.,
        "Transcode hit size cap or duration differs"
    );
    tokio::fs::rename(temp, &dest).await?;
    adjust_cache(app, old_final, 0);
    sqlx::query("INSERT INTO previews VALUES(?,?,?,?,?,?) ON CONFLICT(asset_id,version,kind) DO UPDATE SET path=excluded.path,mime=excluded.mime,size=excluded.size")
        .bind(asset)
        .bind(version)
        .bind("playback")
        .bind(dest.to_string_lossy().as_ref())
        .bind("video/mp4")
        .bind(tokio::fs::metadata(&dest).await?.len() as i64)
        .execute(&app.db)
        .await?;
    Ok(())
}
pub async fn retention(app: &App) -> anyhow::Result<Value> {
    app.check_originals().map_err(|e| anyhow::anyhow!(e.1))?;
    let _guard = app.writes.lock().await;
    let cutoff = now() - 30 * 86400;
    let rows=sqlx::query("SELECT r.* FROM resources r JOIN assets a ON a.id=r.asset_id JOIN renditions v ON v.asset_id=r.asset_id AND v.version=r.version WHERE a.source_id IS NULL AND r.status='verified' AND (a.deleted_at<? OR v.superseded_at<?)")
        .bind(cutoff).bind(cutoff).fetch_all(&app.db).await?;
    let mut count = 0;
    for r in rows {
        if let Some(path) = r.get::<Option<String>, _>("path") {
            let others: i64 = sqlx::query_scalar(
                "SELECT COUNT(*) FROM resources WHERE path=? AND status='verified' AND id<>?",
            )
            .bind(&path)
            .bind(r.get::<String, _>("id"))
            .fetch_one(&app.db)
            .await?;
            if others == 0 {
                match tokio::fs::remove_file(&path).await {
                    Ok(()) => (),
                    Err(e) if e.kind() == std::io::ErrorKind::NotFound => (),
                    Err(e) => return Err(e.into()),
                }
            }
        }
        sqlx::query("UPDATE resources SET status='expired',path=NULL WHERE id=?")
            .bind(r.get::<String, _>("id"))
            .execute(&app.db)
            .await?;
        count += 1;
    }
    let previews=sqlx::query("SELECT p.* FROM previews p JOIN assets a ON a.id=p.asset_id JOIN renditions v ON v.asset_id=p.asset_id AND v.version=p.version WHERE a.source_id IS NULL AND (a.deleted_at<? OR v.superseded_at<?)").bind(cutoff).bind(cutoff).fetch_all(&app.db).await?;
    for p in previews {
        let path = p.get::<String, _>("path");
        let size = tokio::fs::metadata(&path)
            .await
            .map(|m| m.len())
            .unwrap_or(0);
        if tokio::fs::remove_file(&path).await.is_ok() {
            adjust_cache(app, size, 0);
        }
        sqlx::query("DELETE FROM previews WHERE asset_id=? AND version=? AND kind=?")
            .bind(p.get::<String, _>("asset_id"))
            .bind(p.get::<i64, _>("version"))
            .bind(p.get::<String, _>("kind"))
            .execute(&app.db)
            .await?;
    }
    sqlx::query("UPDATE renditions SET state='expired' WHERE state='ready' AND NOT EXISTS(SELECT 1 FROM resources r WHERE r.asset_id=renditions.asset_id AND r.version=renditions.version AND r.status='verified')")
        .execute(&app.db).await?;
    Ok(json!({"expired_resources":count,"run_id":id()}))
}
