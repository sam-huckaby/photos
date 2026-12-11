use photos::db as sqlx;
use photos::{importer, media, App, Config};
use sqlx::Row;

#[tokio::test]
#[ignore = "Requires the private demo-media directory and FFmpeg/ffprobe 8+"]
async fn private_demo_previews_preserve_full_heic_grid_and_originals() {
    let source = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
        .parent()
        .unwrap()
        .join("demo-media");
    assert!(source.is_dir(), "Set up private demo-media first");
    let temp = tempfile::tempdir().unwrap();
    let app = App::open(Config {
        database_url: std::env::var("PHOTOS_TEST_DATABASE_URL")
            .expect("Run python3 scripts/check.py --test media -- --ignored"),
        database_schema: format!("media_{}", photos::id().replace('-', "")),
        data: temp.path().join("state"),
        originals: temp.path().join("originals"),
        cache: temp.path().join("cache"),
        reserve_bytes: 0,
        cache_limit_bytes: 512 * 1024 * 1024,
        require_marker: false,
        bootstrap_token: None,
        ingest_roots: vec![],
        visual: None,
    })
    .await
    .unwrap();
    sqlx::query("INSERT INTO libraries(id,name) VALUES('demo','Demo')")
        .execute(&app.db)
        .await
        .unwrap();
    let inventory = importer::inspect(&app, &source).await.unwrap();
    let import = inventory["id"].as_str().unwrap();
    importer::adopt(&app, import, "demo", false).await.unwrap();
    let assets =
        sqlx::query("SELECT a.id,r.mime FROM assets a JOIN resources r ON r.asset_id=a.id")
            .fetch_all(&app.db)
            .await
            .unwrap();
    assert_eq!(assets.len(), 37);
    for asset in assets {
        let id: String = asset.get("id");
        media::process(&app, &id, 1)
            .await
            .unwrap_or_else(|e| panic!("{} preview: {e}", asset.get::<String, _>("mime")));
        let compact: String =
            sqlx::query_scalar("SELECT metadata FROM renditions WHERE asset_id=? AND version=1")
                .bind(&id)
                .fetch_one(&app.db)
                .await
                .unwrap();
        assert!(
            !compact.contains("tile_horizontal_offset"),
            "Decoder tile instructions must not bloat catalog metadata"
        );
        let previews = sqlx::query("SELECT * FROM previews WHERE asset_id=?")
            .bind(&id)
            .fetch_all(&app.db)
            .await
            .unwrap();
        assert_eq!(previews.len(), 2);
        for preview in previews {
            let metadata = media::probe(std::path::Path::new(&preview.get::<String, _>("path")))
                .await
                .unwrap();
            let width = metadata["streams"][0]["width"].as_u64().unwrap();
            let height = metadata["streams"][0]["height"].as_u64().unwrap();
            let bound = if preview.get::<String, _>("kind") == "thumbnail" {
                480
            } else {
                1600
            };
            assert!(width <= bound && height <= bound);
            // A wrongly selected HEIC tile would produce only a 512px image.
            if asset.get::<String, _>("mime") == "image/heic" && bound == 1600 {
                assert!(
                    width.max(height) >= 1000,
                    "HEIC preview appears to be only one tile"
                );
            }
        }
    }
    assert_eq!(
        importer::verify(&app, import).await.unwrap()["verified"],
        true
    );
}
