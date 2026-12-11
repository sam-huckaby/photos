use axum::{
    body::Body,
    http::{Request, StatusCode},
};
use http_body_util::BodyExt;
use photos::db as sqlx;
use photos::{api, auth, importer, storage, App, Config};
use serde_json::{json, Value};
use sqlx::Row;
use tempfile::TempDir;
use tower::ServiceExt;

struct Test {
    _temp: TempDir,
    app: App,
    token: String,
    library: String,
}

async fn lifecycle_ticks(t: &Test, count: usize) {
    for _ in 0..count {
        photos::libraries::tick(&t.app).await.unwrap();
    }
}

#[tokio::test]
async fn library_deletion_cancellation_restores_only_its_own_trash_and_blocks_writes() {
    let t = Test::new().await;
    let old = t.store(b"previous-trash").await;
    let fresh = t.store(b"fresh-library-photo").await;
    t.req("DELETE", &format!("/assets/{old}"), None).await;
    let timestamp = t.req("GET", &format!("/assets/{old}"), None).await.1["deleted_at"].clone();
    let start = t
        .req(
            "POST",
            &format!("/libraries/{}/deletion", t.library),
            Some(json!({"mode":"delete"})),
        )
        .await;
    assert_eq!(start.0, StatusCode::OK, "{}", start.1);
    assert_eq!(t.req("POST","/assets",Some(json!({"library_id":t.library,"name":"blocked","media_type":"photo","resources":[{"name":"x","role":"still","mime":"image/jpeg","size":1,"sha256":auth::hash("x")}]}))).await.0,StatusCode::CONFLICT);
    assert_eq!(
        t.req(
            "PATCH",
            &format!("/libraries/{}", t.library),
            Some(json!({"name":"blocked"}))
        )
        .await
        .0,
        StatusCode::CONFLICT
    );
    assert_eq!(
        t.req(
            "POST",
            &format!("/libraries/{}/deletion", t.library),
            Some(json!({"mode":"delete"}))
        )
        .await
        .0,
        StatusCode::CONFLICT
    );
    lifecycle_ticks(&t, 4).await;
    assert_eq!(
        t.req("GET", "/libraries", None).await.1[0]["state"],
        "deleting"
    );
    assert!(t.req("GET", &format!("/assets/{fresh}"), None).await.1["deleted_at"].is_number());
    assert_eq!(
        t.req("POST", &format!("/assets/{fresh}/restore"), None)
            .await
            .0,
        StatusCode::CONFLICT
    );
    assert_eq!(
        t.req(
            "POST",
            &format!("/libraries/{}/deletion/cancel", t.library),
            None
        )
        .await
        .0,
        StatusCode::OK
    );
    lifecycle_ticks(&t, 4).await;
    assert!(t.req("GET", &format!("/assets/{fresh}"), None).await.1["deleted_at"].is_null());
    assert_eq!(
        t.req("GET", &format!("/assets/{old}"), None).await.1["deleted_at"],
        timestamp
    );
    assert_eq!(
        t.req("GET", "/libraries", None).await.1[0]["state"],
        "active"
    );
    let paths = sqlx::query("SELECT path,sha256 FROM resources WHERE asset_id=ANY(?)")
        .bind(vec![old, fresh])
        .fetch_all(&t.app.db)
        .await
        .unwrap();
    for path in paths {
        assert_eq!(
            storage::sha256(std::path::Path::new(path.get::<&str, _>("path")))
                .await
                .unwrap(),
            path.get::<String, _>("sha256")
        );
    }
}

#[tokio::test]
async fn automatic_library_retention_obeys_boundary_and_finishes_last_library() {
    let t = Test::new().await;
    let asset = t.store(b"automatic-expiry").await;
    let path: String = sqlx::query_scalar("SELECT path FROM resources WHERE asset_id=?")
        .bind(&asset)
        .fetch_one(&t.app.db)
        .await
        .unwrap();
    assert_eq!(
        t.req(
            "POST",
            &format!("/libraries/{}/deletion", t.library),
            Some(json!({"mode":"delete"}))
        )
        .await
        .0,
        StatusCode::OK
    );
    lifecycle_ticks(&t, 3).await;
    assert!(std::path::Path::new(&path).exists());
    sqlx::query("UPDATE assets SET deleted_at=? WHERE id=?")
        .bind(photos::now() - 30 * 86400 + 60)
        .bind(&asset)
        .execute(&t.app.db)
        .await
        .unwrap();
    lifecycle_ticks(&t, 1).await;
    assert!(std::path::Path::new(&path).exists());
    sqlx::query("UPDATE assets SET deleted_at=? WHERE id=?")
        .bind(photos::now() - 30 * 86400)
        .bind(&asset)
        .execute(&t.app.db)
        .await
        .unwrap();
    lifecycle_ticks(&t, 1).await;
    assert!(!std::path::Path::new(&path).exists());
    assert_eq!(t.req("GET", "/libraries", None).await.1, json!([]));
    assert_eq!(
        t.req("GET", &format!("/libraries/{}", t.library), None)
            .await
            .0,
        StatusCode::NOT_FOUND
    );
    assert_eq!(
        t.req("POST", "/libraries", Some(json!({"name":"Start again"})))
            .await
            .0,
        StatusCode::OK
    );
}

#[tokio::test]
async fn library_transfer_preserves_paths_metadata_albums_tags_sources_and_existing_trash() {
    let t = Test::new().await;
    let managed = t.store(b"managed-transfer").await;
    let (root, source) = external_source(&t).await;
    let run = source_run(&t, &source).await;
    t.req("POST", &format!("/ingests/{run}/start"), None).await;
    drain_sources(&t).await;
    let asset = t.req("GET", "/assets", None).await.1["items"]
        .as_array()
        .unwrap()
        .iter()
        .find(|a| a["storage_type"] == "indexed")
        .unwrap()["id"]
        .as_str()
        .unwrap()
        .to_owned();
    t.req("DELETE", &format!("/assets/{asset}"), None).await;
    let album = t
        .req(
            "POST",
            "/albums",
            Some(json!({"library_id":t.library,"name":"Preserved album"})),
        )
        .await
        .1["id"]
        .as_str()
        .unwrap()
        .to_owned();
    t.req("POST", &format!("/albums/{album}/assets/{managed}"), None)
        .await;
    let tag = t
        .req(
            "POST",
            "/tags",
            Some(json!({"library_id":t.library,"name":"Shared tag name"})),
        )
        .await
        .1["id"]
        .as_str()
        .unwrap()
        .to_owned();
    t.req(
        "POST",
        "/assets/bulk",
        Some(json!({"action":"tag","selection":{"ids":[managed]},"tag_id":tag})),
    )
    .await;
    let destination = t
        .req("POST", "/libraries", Some(json!({"name":"Destination"})))
        .await
        .1["id"]
        .as_str()
        .unwrap()
        .to_owned();
    let destination_tag = t
        .req(
            "POST",
            "/tags",
            Some(json!({"library_id":destination,"name":"Shared tag name"})),
        )
        .await
        .1["id"]
        .as_str()
        .unwrap()
        .to_owned();
    let before = sqlx::query("SELECT id,path,sha256 FROM resources ORDER BY id")
        .fetch_all(&t.app.db)
        .await
        .unwrap();
    let start = t
        .req(
            "POST",
            &format!("/libraries/{}/deletion", t.library),
            Some(json!({"mode":"transfer","destination_id":destination})),
        )
        .await;
    assert_eq!(start.0, StatusCode::OK, "{}", start.1);
    assert_eq!(
        t.req(
            "POST",
            &format!("/libraries/{destination}/deletion"),
            Some(json!({"mode":"delete"}))
        )
        .await
        .0,
        StatusCode::CONFLICT
    );
    lifecycle_ticks(&t, 2).await;
    assert_eq!(
        t.req("GET", "/libraries", None)
            .await
            .1
            .as_array()
            .unwrap()
            .len(),
        1
    );
    assert_eq!(
        t.req("GET", &format!("/assets/{managed}"), None).await.1["library_id"],
        destination
    );
    assert!(t.req("GET", &format!("/assets/{asset}"), None).await.1["deleted_at"].is_number());
    assert_eq!(
        sqlx::query_scalar::<String>("SELECT tag_id FROM asset_tags WHERE asset_id=?")
            .bind(&managed)
            .fetch_one(&t.app.db)
            .await
            .unwrap(),
        destination_tag
    );
    assert_eq!(
        sqlx::query_scalar::<String>("SELECT library_id FROM albums WHERE id=?")
            .bind(album)
            .fetch_one(&t.app.db)
            .await
            .unwrap(),
        destination
    );
    assert_eq!(
        sqlx::query_scalar::<String>("SELECT library_id FROM library_sources WHERE id=?")
            .bind(source)
            .fetch_one(&t.app.db)
            .await
            .unwrap(),
        destination
    );
    for r in before {
        let path: String = sqlx::query_scalar("SELECT path FROM resources WHERE id=?")
            .bind(r.get::<String, _>("id"))
            .fetch_one(&t.app.db)
            .await
            .unwrap();
        assert_eq!(path, r.get::<String, _>("path"));
        assert_eq!(
            storage::sha256(std::path::Path::new(&path)).await.unwrap(),
            r.get::<String, _>("sha256")
        );
    }
    assert_eq!(
        tokio::fs::read(root.join("notes.txt")).await.unwrap(),
        b"leave-sidecars-alone"
    );
}

#[tokio::test]
async fn indexed_library_waits_forever_without_explicit_empty_and_keeps_sidecars() {
    let t = Test::new().await;
    let (root, source) = external_source(&t).await;
    let run = source_run(&t, &source).await;
    t.req("POST", &format!("/ingests/{run}/start"), None).await;
    drain_sources(&t).await;
    assert_eq!(
        t.req(
            "POST",
            &format!("/libraries/{}/deletion", t.library),
            Some(json!({"mode":"delete"}))
        )
        .await
        .0,
        StatusCode::OK
    );
    lifecycle_ticks(&t, 5).await;
    let paths = sqlx::query("SELECT path FROM resources")
        .fetch_all(&t.app.db)
        .await
        .unwrap();
    sqlx::query("UPDATE assets SET deleted_at=?")
        .bind(photos::now() - 365 * 86400)
        .execute(&t.app.db)
        .await
        .unwrap();
    lifecycle_ticks(&t, 2).await;
    for p in &paths {
        assert!(std::path::Path::new(p.get::<&str, _>("path")).exists());
    }
    assert_eq!(
        t.req("GET", "/libraries", None).await.1[0]["state"],
        "deleting"
    );
    assert_eq!(
        t.req(
            "POST",
            &format!("/libraries/{}/trash/empty-indexed", t.library),
            None
        )
        .await
        .0,
        StatusCode::OK
    );
    lifecycle_ticks(&t, 2).await;
    for p in paths {
        assert!(!std::path::Path::new(p.get::<&str, _>("path")).exists());
    }
    assert_eq!(
        tokio::fs::read(root.join("notes.txt")).await.unwrap(),
        b"leave-sidecars-alone"
    );
    assert_eq!(t.req("GET", "/libraries", None).await.1, json!([]));
    assert!(
        sqlx::query_scalar::<bool>("SELECT retired FROM library_sources WHERE id=?")
            .bind(&source)
            .fetch_one(&t.app.db)
            .await
            .unwrap()
    );
    assert!(photos::sources::source_ready(&t.app, &source)
        .await
        .is_err());
    // Removal frees the registration, without deleting the source folder/sidecar.
    let replacement = t
        .req("POST", "/libraries", Some(json!({"name":"Replacement"})))
        .await
        .1["id"]
        .as_str()
        .unwrap()
        .to_owned();
    assert_eq!(
        t.req(
            "POST",
            &format!("/libraries/{replacement}/sources"),
            Some(json!({"path":root}))
        )
        .await
        .0,
        StatusCode::OK
    );
}

#[tokio::test]
async fn indexed_empty_request_does_not_include_photos_trashed_later() {
    let t = Test::new().await;
    let (_root, source) = external_source(&t).await;
    let run = source_run(&t, &source).await;
    t.req("POST", &format!("/ingests/{run}/start"), None).await;
    drain_sources(&t).await;
    let rows = t.req("GET", "/assets", None).await.1["items"]
        .as_array()
        .unwrap()
        .clone();
    let first = rows[0]["id"].as_str().unwrap();
    let second = rows[1]["id"].as_str().unwrap();
    t.req("DELETE", &format!("/assets/{first}"), None).await;
    t.req(
        "POST",
        &format!("/libraries/{}/trash/empty-indexed", t.library),
        None,
    )
    .await;
    t.req("DELETE", &format!("/assets/{second}"), None).await;
    lifecycle_ticks(&t, 2).await;
    assert!(
        sqlx::query_scalar::<Option<i64>>("SELECT purged_at FROM assets WHERE id=?")
            .bind(first)
            .fetch_one(&t.app.db)
            .await
            .unwrap()
            .is_some()
    );
    assert!(
        sqlx::query_scalar::<Option<i64>>("SELECT purged_at FROM assets WHERE id=?")
            .bind(second)
            .fetch_one(&t.app.db)
            .await
            .unwrap()
            .is_none()
    );
    assert_eq!(
        t.req("POST", &format!("/assets/{second}/restore"), None)
            .await
            .0,
        StatusCode::NO_CONTENT
    );
}

#[tokio::test]
async fn deleting_an_unindexed_library_cancels_scan_but_preserves_every_source_file() {
    let t = Test::new().await;
    let (root, source) = external_source(&t).await;
    let run = source_run(&t, &source).await; // Review only: no file has been indexed/adopted.
    assert_eq!(
        t.req(
            "POST",
            &format!("/libraries/{}/deletion", t.library),
            Some(json!({"mode":"delete"}))
        )
        .await
        .0,
        StatusCode::OK
    );
    lifecycle_ticks(&t, 2).await;
    assert_eq!(t.req("GET", "/libraries", None).await.1, json!([]));
    assert_eq!(
        sqlx::query_scalar::<String>("SELECT state FROM library_ingests WHERE id=?")
            .bind(run)
            .fetch_one(&t.app.db)
            .await
            .unwrap(),
        "cancelled"
    );
    assert_eq!(
        tokio::fs::read(root.join("one.jpg")).await.unwrap(),
        b"external-one"
    );
    assert_eq!(
        tokio::fs::read(root.join("nested/deeper/two.mp4"))
            .await
            .unwrap(),
        b"external-two"
    );
    assert_eq!(
        tokio::fs::read(root.join("notes.txt")).await.unwrap(),
        b"leave-sidecars-alone"
    );
}

#[tokio::test]
async fn library_delete_is_owner_only_revokes_integrations_and_refuses_unfinished_uploads() {
    let t = Test::new().await;
    let token = t
        .req(
            "POST",
            "/tokens",
            Some(json!({"name":"integration","library_id":t.library})),
        )
        .await
        .1["token"]
        .as_str()
        .unwrap()
        .to_owned();
    assert_eq!(
        request(
            &t.app,
            "POST",
            &format!("/libraries/{}/deletion", t.library),
            Some(&token),
            Some(json!({"mode":"delete"}))
        )
        .await
        .0,
        StatusCode::FORBIDDEN
    );
    t.req(
        "POST",
        "/users",
        Some(
            json!({"name":"Member","email":"member@example.test","password":"different-password"}),
        ),
    )
    .await;
    t.req(
        "POST",
        &format!("/libraries/{}/members", t.library),
        Some(json!({"email":"member@example.test"})),
    )
    .await;
    let member = request(
        &t.app,
        "POST",
        "/auth/login",
        None,
        Some(json!({"email":"member@example.test","password":"different-password"})),
    )
    .await
    .1["token"]
        .as_str()
        .unwrap()
        .to_owned();
    for action in ["deletion", "deletion/cancel", "trash/empty-indexed"] {
        assert_eq!(
            request(
                &t.app,
                "POST",
                &format!("/libraries/{}/{action}", t.library),
                Some(&member),
                if action == "deletion" {
                    Some(json!({"mode":"delete"}))
                } else {
                    None
                }
            )
            .await
            .0,
            StatusCode::FORBIDDEN
        );
    }
    let draft = t.draft(b"unfinished").await;
    assert_eq!(
        t.req(
            "POST",
            &format!("/libraries/{}/deletion", t.library),
            Some(json!({"mode":"delete"}))
        )
        .await
        .0,
        StatusCode::CONFLICT
    );
    let upload = draft["uploads"][0]["id"].as_str().unwrap();
    chunk(&t.app, &t.token, upload, 0, b"unfinished").await;
    t.req("POST", &format!("/uploads/{upload}/complete"), None)
        .await;
    t.req(
        "POST",
        &format!("/assets/{}/finalize", draft["id"].as_str().unwrap()),
        Some(json!({"version":1})),
    )
    .await;
    assert_eq!(
        t.req(
            "POST",
            &format!("/libraries/{}/deletion", t.library),
            Some(json!({"mode":"delete"}))
        )
        .await
        .0,
        StatusCode::OK
    );
    assert_eq!(
        request(&t.app, "GET", "/assets", Some(&token), None)
            .await
            .0,
        StatusCode::UNAUTHORIZED
    );
}

#[tokio::test]
async fn permanent_deletion_replays_unlink_intent_after_restart() {
    let t = Test::new().await;
    let asset = t.store(b"restart-purge").await;
    t.req("DELETE", &format!("/assets/{asset}"), None).await;
    sqlx::query("UPDATE assets SET deleted_at=?,file_state='purging' WHERE id=?")
        .bind(photos::now() - 31 * 86400)
        .bind(&asset)
        .execute(&t.app.db)
        .await
        .unwrap();
    let r = sqlx::query("SELECT * FROM resources WHERE asset_id=?")
        .bind(&asset)
        .fetch_one(&t.app.db)
        .await
        .unwrap();
    sqlx::query("INSERT INTO resource_purges VALUES(?,?,?,?)")
        .bind(r.get::<String, _>("id"))
        .bind(r.get::<String, _>("path"))
        .bind(r.get::<String, _>("sha256"))
        .bind(photos::now())
        .execute(&t.app.db)
        .await
        .unwrap();
    tokio::fs::remove_file(r.get::<&str, _>("path"))
        .await
        .unwrap(); // Crash window: unlink committed, catalog not yet expired.
    assert!(
        photos::backup::create(&t.app, &t._temp.path().join("unsafe-purge-snapshot"), true)
            .await
            .is_err()
    );
    let reopened = App::open((*t.app.config).clone()).await.unwrap();
    photos::libraries::tick(&reopened).await.unwrap();
    assert_eq!(
        sqlx::query_scalar::<String>("SELECT status FROM resources WHERE asset_id=?")
            .bind(&asset)
            .fetch_one(&t.app.db)
            .await
            .unwrap(),
        "expired"
    );
    assert_eq!(
        sqlx::query_scalar::<i64>("SELECT count(*) FROM resource_purges")
            .fetch_one(&t.app.db)
            .await
            .unwrap(),
        0
    );
}

#[tokio::test]
async fn cancellation_of_indexed_library_deletion_preserves_restore_collision_and_recovers() {
    let t = Test::new().await;
    let (root, source) = external_source(&t).await;
    let run = source_run(&t, &source).await;
    t.req("POST", &format!("/ingests/{run}/start"), None).await;
    drain_sources(&t).await;
    t.req(
        "POST",
        &format!("/libraries/{}/deletion", t.library),
        Some(json!({"mode":"delete"})),
    )
    .await;
    lifecycle_ticks(&t, 4).await;
    tokio::fs::write(root.join("one.jpg"), b"outside-collision")
        .await
        .unwrap();
    t.req(
        "POST",
        &format!("/libraries/{}/deletion/cancel", t.library),
        None,
    )
    .await;
    lifecycle_ticks(&t, 5).await; // Conflict is reported on the operation, never overwrites.
    assert_eq!(
        tokio::fs::read(root.join("one.jpg")).await.unwrap(),
        b"outside-collision"
    );
    let detail = t
        .req("GET", &format!("/libraries/{}", t.library), None)
        .await
        .1;
    assert_eq!(detail["state"], "deleting");
    assert!(detail["lifecycle"]["operation"]["error"].is_string());
    tokio::fs::remove_file(root.join("one.jpg")).await.unwrap(); // Only our disposable collision sentinel.
    lifecycle_ticks(&t, 5).await;
    assert_eq!(
        tokio::fs::read(root.join("one.jpg")).await.unwrap(),
        b"external-one"
    );
    assert_eq!(
        t.req("GET", "/libraries", None).await.1[0]["state"],
        "active"
    );
}

#[tokio::test]
async fn transfer_can_create_a_private_destination_and_is_restartable() {
    let t = Test::new().await;
    let asset = t.store(b"new-destination").await;
    let source_path: String = sqlx::query_scalar("SELECT path FROM resources WHERE asset_id=?")
        .bind(&asset)
        .fetch_one(&t.app.db)
        .await
        .unwrap();
    assert_eq!(
        t.req(
            "POST",
            &format!("/libraries/{}/deletion", t.library),
            Some(json!({"mode":"transfer"}))
        )
        .await
        .0,
        StatusCode::BAD_REQUEST
    );
    let start = t
        .req(
            "POST",
            &format!("/libraries/{}/deletion", t.library),
            Some(json!({"mode":"transfer","new_library_name":"New private destination"})),
        )
        .await;
    assert_eq!(start.0, StatusCode::OK, "{}", start.1);
    let destination = start.1["destination_id"].as_str().unwrap();
    let reopened = App::open((*t.app.config).clone()).await.unwrap();
    photos::libraries::tick(&reopened).await.unwrap();
    photos::libraries::tick(&reopened).await.unwrap();
    assert_eq!(
        t.req("GET", "/libraries", None).await.1[0]["id"],
        destination
    );
    assert_eq!(
        sqlx::query_scalar::<i64>("SELECT count(*) FROM memberships WHERE library_id=?")
            .bind(destination)
            .fetch_one(&t.app.db)
            .await
            .unwrap(),
        1
    );
    assert_eq!(
        sqlx::query_scalar::<String>("SELECT path FROM resources WHERE asset_id=?")
            .bind(&asset)
            .fetch_one(&t.app.db)
            .await
            .unwrap(),
        source_path
    );
    assert_eq!(
        tokio::fs::read(source_path).await.unwrap(),
        b"new-destination"
    );
}

#[tokio::test]
async fn automatic_cleanup_does_not_unlink_resources_referenced_by_another_library() {
    let t = Test::new().await;
    let expired = t.store(b"shared-across-libraries").await;
    let kept = t.store(b"shared-across-libraries").await;
    let destination = t
        .req(
            "POST",
            "/libraries",
            Some(json!({"name":"Unrelated retained library"})),
        )
        .await
        .1["id"]
        .as_str()
        .unwrap()
        .to_owned();
    // Model a retained cross-library reference after catalog transfer. Never duplicate/remove the bytes.
    sqlx::query("UPDATE assets SET library_id=? WHERE id=?")
        .bind(&destination)
        .bind(&kept)
        .execute(&t.app.db)
        .await
        .unwrap();
    let path: String = sqlx::query_scalar("SELECT path FROM resources WHERE asset_id=?")
        .bind(&kept)
        .fetch_one(&t.app.db)
        .await
        .unwrap();
    t.req(
        "POST",
        &format!("/libraries/{}/deletion", t.library),
        Some(json!({"mode":"delete"})),
    )
    .await;
    lifecycle_ticks(&t, 3).await;
    sqlx::query("UPDATE assets SET deleted_at=? WHERE id=?")
        .bind(photos::now() - 31 * 86400)
        .bind(&expired)
        .execute(&t.app.db)
        .await
        .unwrap();
    lifecycle_ticks(&t, 1).await;
    assert_eq!(
        tokio::fs::read(path).await.unwrap(),
        b"shared-across-libraries"
    );
    assert_eq!(
        t.req("GET", &format!("/assets/{kept}"), None).await.1["library_id"],
        destination
    );
    assert_eq!(
        t.req("GET", "/libraries", None)
            .await
            .1
            .as_array()
            .unwrap()
            .len(),
        1
    );
}

#[tokio::test]
async fn retention_verifies_the_complete_multipart_set_before_unlink_and_retries_safely() {
    let t = Test::new().await;
    let asset = t.store(b"multipart-still").await;
    let path = t.app.config.originals.join("motion-fixture");
    tokio::fs::write(&path, b"motion-original").await.unwrap();
    let rid = photos::id();
    sqlx::query("INSERT INTO resources(id,asset_id,version,role,name,mime,size,sha256,path,status) VALUES(?,?,1,'motion','motion.mov','video/quicktime',15,?,?,'verified')")
        .bind(&rid).bind(&asset).bind(auth::hash("motion-original")).bind(path.to_str().unwrap()).execute(&t.app.db).await.unwrap();
    sqlx::query("UPDATE renditions SET expected_resources=2 WHERE asset_id=?")
        .bind(&asset)
        .execute(&t.app.db)
        .await
        .unwrap();
    sqlx::query("UPDATE assets SET media_type='live',deleted_at=? WHERE id=?")
        .bind(photos::now() - 31 * 86400)
        .bind(&asset)
        .execute(&t.app.db)
        .await
        .unwrap();
    tokio::fs::write(&path, b"external-change").await.unwrap();
    assert!(photos::libraries::tick(&t.app).await.is_err());
    let paths = sqlx::query("SELECT path FROM resources WHERE asset_id=?")
        .bind(&asset)
        .fetch_all(&t.app.db)
        .await
        .unwrap();
    assert_eq!(paths.len(), 2);
    for r in paths {
        assert!(std::path::Path::new(r.get::<&str, _>("path")).exists());
    }
    assert!(!t
        .req("GET", &format!("/libraries/{}", t.library), None)
        .await
        .1["lifecycle"]["cleanup_errors"]
        .as_array()
        .unwrap()
        .is_empty());
    // Explicit test repair, then advance only this fixture's retry deadline.
    tokio::fs::write(&path, b"motion-original").await.unwrap();
    sqlx::query("UPDATE assets SET purge_retry_at=0 WHERE id=?")
        .bind(&asset)
        .execute(&t.app.db)
        .await
        .unwrap();
    lifecycle_ticks(&t, 1).await;
    assert_eq!(
        sqlx::query_scalar::<i64>(
            "SELECT count(*) FROM resources WHERE asset_id=? AND status='expired'"
        )
        .bind(&asset)
        .fetch_one(&t.app.db)
        .await
        .unwrap(),
        2
    );
}

#[tokio::test]
async fn automatic_retention_catches_up_on_worker_start_without_library_deletion() {
    let t = Test::new().await;
    let asset = t.store(b"ordinary-trash-expiry").await;
    t.req("DELETE", &format!("/assets/{asset}"), None).await;
    sqlx::query("UPDATE assets SET deleted_at=? WHERE id=?")
        .bind(photos::now() - 31 * 86400)
        .bind(&asset)
        .execute(&t.app.db)
        .await
        .unwrap();
    let worker = tokio::spawn(photos::libraries::worker(t.app.clone()));
    let result = tokio::time::timeout(std::time::Duration::from_secs(10), async {
        loop {
            if sqlx::query_scalar::<Option<i64>>("SELECT purged_at FROM assets WHERE id=?")
                .bind(&asset)
                .fetch_one(&t.app.db)
                .await
                .unwrap()
                .is_some()
            {
                break;
            }
            tokio::time::sleep(std::time::Duration::from_millis(20)).await;
        }
    })
    .await;
    worker.abort();
    let _ = worker.await;
    result.unwrap();
    assert_eq!(
        t.req("GET", "/libraries", None).await.1[0]["state"],
        "active"
    );
}

#[tokio::test]
async fn lifecycle_does_not_block_readiness_or_browsing_behind_its_write_gate() {
    let t = Test::new().await;
    let _gate = t.app.lifecycle.write().await;
    let response = tokio::time::timeout(
        std::time::Duration::from_secs(2),
        t.req("GET", "/ready", None),
    )
    .await
    .unwrap();
    assert_eq!(response.0, StatusCode::OK);
    assert_eq!(t.req("GET", "/libraries", None).await.0, StatusCode::OK);
}

#[cfg(unix)]
#[tokio::test]
async fn automatic_retention_preserves_symlink_targets_and_reports_the_conflict() {
    let t = Test::new().await;
    let asset = t.store(b"symlink-preservation").await;
    let path: String = sqlx::query_scalar("SELECT path FROM resources WHERE asset_id=?")
        .bind(&asset)
        .fetch_one(&t.app.db)
        .await
        .unwrap();
    let outside = t._temp.path().join("unrelated-file");
    tokio::fs::write(&outside, b"symlink-preservation")
        .await
        .unwrap();
    tokio::fs::remove_file(&path).await.unwrap();
    std::os::unix::fs::symlink(&outside, &path).unwrap();
    t.req("DELETE", &format!("/assets/{asset}"), None).await;
    sqlx::query("UPDATE assets SET deleted_at=? WHERE id=?")
        .bind(photos::now() - 31 * 86400)
        .bind(&asset)
        .execute(&t.app.db)
        .await
        .unwrap();
    assert!(photos::libraries::tick(&t.app).await.is_err());
    assert_eq!(
        tokio::fs::read(outside).await.unwrap(),
        b"symlink-preservation"
    );
    assert!(std::path::Path::new(&path).is_symlink());
    assert!(
        sqlx::query_scalar::<Option<String>>("SELECT purge_error FROM assets WHERE id=?")
            .bind(&asset)
            .fetch_one(&t.app.db)
            .await
            .unwrap()
            .is_some()
    );
}
async fn external_source(t: &Test) -> (std::path::PathBuf, String) {
    let root = t._temp.path().join("external");
    tokio::fs::create_dir_all(root.join("nested/deeper"))
        .await
        .unwrap();
    let root = root.canonicalize().unwrap();
    tokio::fs::write(root.join("one.jpg"), b"external-one")
        .await
        .unwrap();
    tokio::fs::write(root.join("nested/deeper/two.mp4"), b"external-two")
        .await
        .unwrap();
    tokio::fs::write(root.join("notes.txt"), b"leave-sidecars-alone")
        .await
        .unwrap();
    let result = t
        .req(
            "POST",
            &format!("/libraries/{}/sources", t.library),
            Some(json!({"path":root})),
        )
        .await;
    assert_eq!(result.0, StatusCode::OK, "{}", result.1);
    (root, result.1["id"].as_str().unwrap().to_owned())
}
async fn source_run(t: &Test, source: &str) -> String {
    let result = t
        .req("POST", &format!("/sources/{source}/scan"), None)
        .await;
    assert_eq!(result.0, StatusCode::OK, "{}", result.1);
    let run = result.1["id"].as_str().unwrap().to_owned();
    assert!(photos::sources::tick(&t.app).await.unwrap());
    assert_eq!(t.req("GET", "/ingests", None).await.1[0]["state"], "review");
    run
}
async fn drain_sources(t: &Test) {
    for _ in 0..30 {
        if !photos::sources::tick(&t.app).await.unwrap() {
            return;
        }
    }
    panic!("source worker did not become idle");
}
#[tokio::test]
async fn indexed_sources_are_read_only_recursive_reviewed_and_restartable() {
    let t = Test::new().await;
    let (root, source) = external_source(&t).await;
    let before = storage::sha256(&root.join("one.jpg")).await.unwrap();
    let run = source_run(&t, &source).await;
    let status = t.req("GET", "/ingests", None).await.1;
    assert_eq!(status[0]["files"], 3);
    assert_eq!(status[0]["skipped"], 1);
    assert_eq!(t.req("GET", "/assets", None).await.1["items"], json!([]));
    assert_eq!(
        t.req("POST", &format!("/ingests/{run}/start"), None)
            .await
            .0,
        StatusCode::OK
    );
    photos::sources::tick(&t.app).await.unwrap(); // One file indexed.
    t.req("POST", &format!("/ingests/{run}/pause"), None).await;
    assert!(!photos::sources::tick(&t.app).await.unwrap());
    t.req("POST", &format!("/ingests/{run}/resume"), None).await;
    sqlx::query("UPDATE library_ingests SET state='running' WHERE id=?")
        .bind(&run)
        .execute(&t.app.db)
        .await
        .unwrap();
    photos::sources::recover(&t.app).await.unwrap(); // Simulated server restart.
    drain_sources(&t).await;
    let status = t.req("GET", "/ingests", None).await.1;
    assert_eq!(status[0]["state"], "done");
    assert_eq!(status[0]["indexed"], 2);
    let assets = t.req("GET", "/assets", None).await.1;
    assert_eq!(assets["items"].as_array().unwrap().len(), 2);
    assert!(assets["items"]
        .as_array()
        .unwrap()
        .iter()
        .all(|a| a["storage_type"] == "indexed"));
    assert_eq!(
        storage::sha256(&root.join("one.jpg")).await.unwrap(),
        before
    );
    assert_eq!(
        tokio::fs::read(root.join("notes.txt")).await.unwrap(),
        b"leave-sidecars-alone"
    );
    assert!(root.join("nested/deeper/two.mp4").exists());
    assert_eq!(
        walkdir::WalkDir::new(&t.app.config.originals)
            .into_iter()
            .filter_map(|r| r.ok())
            .filter(|e| e.file_type().is_file())
            .count(),
        0
    );
    let run = source_run(&t, &source).await;
    t.req("POST", &format!("/ingests/{run}/start"), None).await;
    drain_sources(&t).await;
    assert_eq!(
        t.req("GET", "/assets", None).await.1["items"]
            .as_array()
            .unwrap()
            .len(),
        2
    );
    assert!(
        photos::backup::create(&t.app, &t._temp.path().join("external-backup"), true)
            .await
            .is_ok()
    );
}
#[tokio::test]
async fn indexed_trash_rename_restore_collision_and_manual_retention() {
    let t = Test::new().await;
    let (root, source) = external_source(&t).await;
    let run = source_run(&t, &source).await;
    t.req("POST", &format!("/ingests/{run}/start"), None).await;
    drain_sources(&t).await;
    let assets = t.req("GET", "/assets", None).await.1;
    let asset = assets["items"]
        .as_array()
        .unwrap()
        .iter()
        .find(|a| a["name"] == "one.jpg")
        .unwrap()["id"]
        .as_str()
        .unwrap()
        .to_owned();
    assert_eq!(
        t.req("DELETE", &format!("/assets/{asset}"), None).await.0,
        StatusCode::NO_CONTENT
    );
    assert!(!root.join("one.jpg").exists());
    let moved: String = sqlx::query_scalar("SELECT path FROM resources WHERE asset_id=?")
        .bind(&asset)
        .fetch_one(&t.app.db)
        .await
        .unwrap();
    assert!(std::path::Path::new(&moved).starts_with(root.join(".photos-trash")));
    assert_eq!(tokio::fs::read(&moved).await.unwrap(), b"external-one");
    sqlx::query("UPDATE assets SET deleted_at=? WHERE id=?")
        .bind(photos::now() - 60 * 86400)
        .bind(&asset)
        .execute(&t.app.db)
        .await
        .unwrap();
    photos::media::retention(&t.app).await.unwrap();
    assert!(std::path::Path::new(&moved).exists());
    // A rescan never reindexes the trash directory.
    let run = source_run(&t, &source).await;
    t.req("POST", &format!("/ingests/{run}/start"), None).await;
    drain_sources(&t).await;
    assert_eq!(
        t.req("GET", "/assets?trash=true", None).await.1["items"]
            .as_array()
            .unwrap()
            .len(),
        1
    );
    tokio::fs::write(root.join("one.jpg"), b"do-not-overwrite")
        .await
        .unwrap();
    assert_eq!(
        t.req("POST", &format!("/assets/{asset}/restore"), None)
            .await
            .0,
        StatusCode::CONFLICT
    );
    assert_eq!(
        tokio::fs::read(root.join("one.jpg")).await.unwrap(),
        b"do-not-overwrite"
    );
    tokio::fs::remove_file(root.join("one.jpg")).await.unwrap(); // Only our test-created collision.
    assert_eq!(
        t.req("POST", &format!("/assets/{asset}/restore"), None)
            .await
            .0,
        StatusCode::NO_CONTENT
    );
    assert_eq!(
        tokio::fs::read(root.join("one.jpg")).await.unwrap(),
        b"external-one"
    );
    assert_eq!(
        t.req("GET", &format!("/assets/{asset}/original"), None)
            .await
            .0,
        StatusCode::OK
    );
    t.req("DELETE", &format!("/assets/{asset}"), None).await;
    tokio::fs::remove_file(&moved).await.unwrap(); // Simulate manually emptying our disposable trash.
    assert_eq!(
        t.req("POST", &format!("/assets/{asset}/restore"), None)
            .await
            .0,
        StatusCode::CONFLICT
    );
}
#[tokio::test]
async fn indexed_trash_recovers_after_rename_before_catalog_commit() {
    let t = Test::new().await;
    let (root, source) = external_source(&t).await;
    let run = source_run(&t, &source).await;
    t.req("POST", &format!("/ingests/{run}/start"), None).await;
    drain_sources(&t).await;
    let asset: String = sqlx::query_scalar("SELECT id FROM assets WHERE name='one.jpg'")
        .fetch_one(&t.app.db)
        .await
        .unwrap();
    // A symlinked trash directory forces a safely journaled failure.
    let other = t._temp.path().join("not-trash");
    tokio::fs::create_dir(&other).await.unwrap();
    std::os::unix::fs::symlink(&other, root.join(".photos-trash")).unwrap();
    assert_eq!(
        t.req("DELETE", &format!("/assets/{asset}"), None).await.0,
        StatusCode::CONFLICT
    );
    assert!(root.join("one.jpg").exists());
    tokio::fs::remove_file(root.join(".photos-trash"))
        .await
        .unwrap();
    let movement=sqlx::query("SELECT * FROM source_moves WHERE resource_id IN (SELECT id FROM resources WHERE asset_id=?)").bind(&asset).fetch_one(&t.app.db).await.unwrap();
    let target = std::path::PathBuf::from(movement.get::<String, _>("to_path"));
    tokio::fs::create_dir_all(target.parent().unwrap())
        .await
        .unwrap();
    tokio::fs::rename(root.join("one.jpg"), &target)
        .await
        .unwrap(); // Crash happened after physical rename.
    let op: String = movement.get("operation_id");
    assert_eq!(
        t.req("POST", &format!("/source-operations/{op}/retry"), None)
            .await
            .0,
        StatusCode::OK
    );
    drain_sources(&t).await;
    assert_eq!(
        t.req("GET", &format!("/assets/{asset}"), None).await.1["file_state"],
        "ready"
    );
    assert!(t.req("GET", &format!("/assets/{asset}"), None).await.1["deleted_at"].is_number());
    assert_eq!(tokio::fs::read(&target).await.unwrap(), b"external-one");
    assert_eq!(
        t.req("POST", &format!("/assets/{asset}/restore"), None)
            .await
            .0,
        StatusCode::NO_CONTENT
    );
}
#[tokio::test]
async fn missing_source_mount_and_external_changes_preserve_the_catalog() {
    let t = Test::new().await;
    let (root, source) = external_source(&t).await;
    let run = source_run(&t, &source).await;
    t.req("POST", &format!("/ingests/{run}/start"), None).await;
    drain_sources(&t).await;
    let old = root.with_extension("disconnected");
    tokio::fs::rename(&root, &old).await.unwrap();
    tokio::fs::create_dir(&root).await.unwrap(); // A different directory at the same path is not the mount.
    let detail = t
        .req("GET", &format!("/libraries/{}", t.library), None)
        .await
        .1;
    assert_eq!(detail["sources"][0]["available"], false);
    assert_eq!(
        t.req("POST", &format!("/sources/{source}/scan"), None)
            .await
            .0,
        StatusCode::BAD_REQUEST
    );
    assert_eq!(
        t.req("GET", "/assets", None).await.1["items"]
            .as_array()
            .unwrap()
            .len(),
        2
    );
    tokio::fs::remove_dir(&root).await.unwrap();
    tokio::fs::rename(&old, &root).await.unwrap();
    tokio::fs::write(root.join("one.jpg"), b"external-NEW")
        .await
        .unwrap();
    let run = source_run(&t, &source).await;
    t.req("POST", &format!("/ingests/{run}/start"), None).await;
    drain_sources(&t).await;
    assert_eq!(t.req("GET", "/ingests", None).await.1[0]["state"], "failed");
    let asset: String = sqlx::query_scalar("SELECT id FROM assets WHERE name='one.jpg'")
        .fetch_one(&t.app.db)
        .await
        .unwrap();
    assert_eq!(
        t.req("GET", &format!("/assets/{asset}/original"), None)
            .await
            .0,
        StatusCode::CONFLICT
    );
    assert_eq!(
        t.req("DELETE", &format!("/assets/{asset}"), None).await.0,
        StatusCode::CONFLICT
    );
    assert!(root.join("one.jpg").exists());
}
#[tokio::test]
async fn indexed_resource_sets_move_together_and_never_share_upload_storage() {
    let t = Test::new().await;
    let (root, source) = external_source(&t).await;
    let run = source_run(&t, &source).await;
    // Construct an explicitly reviewed synthetic still/motion resource set.
    sqlx::query("UPDATE index_files SET state='skipped' WHERE run_id=? AND mime LIKE 'video/%'")
        .bind(&run)
        .execute(&t.app.db)
        .await
        .unwrap();
    t.req("POST", &format!("/ingests/{run}/start"), None).await;
    drain_sources(&t).await;
    let asset: String = sqlx::query_scalar("SELECT id FROM assets WHERE name='one.jpg'")
        .fetch_one(&t.app.db)
        .await
        .unwrap();
    let motion = root.join("nested/deeper/two.mp4");
    let hash = storage::sha256(&motion).await.unwrap();
    sqlx::query("INSERT INTO resources(id,asset_id,version,role,name,mime,size,sha256,path,status,source_path) VALUES(?,?,1,'motion','two.mp4','video/mp4',12,?,?,'verified',?)")
        .bind(photos::id()).bind(&asset).bind(hash).bind(motion.to_string_lossy().as_ref()).bind(motion.to_string_lossy().as_ref()).execute(&t.app.db).await.unwrap();
    sqlx::query("UPDATE renditions SET expected_resources=2 WHERE asset_id=?")
        .bind(&asset)
        .execute(&t.app.db)
        .await
        .unwrap();
    sqlx::query("UPDATE assets SET media_type='live' WHERE id=?")
        .bind(&asset)
        .execute(&t.app.db)
        .await
        .unwrap();
    let uploaded = t.store(b"external-one").await;
    let upload_path: String = sqlx::query_scalar("SELECT path FROM resources WHERE asset_id=?")
        .bind(&uploaded)
        .fetch_one(&t.app.db)
        .await
        .unwrap();
    assert!(std::path::Path::new(&upload_path).starts_with(&t.app.config.originals));
    t.req("DELETE", &format!("/assets/{asset}"), None).await;
    assert!(!root.join("one.jpg").exists() && !motion.exists());
    let paths: Vec<String> = sqlx::query_scalar("SELECT path FROM resources WHERE asset_id=?")
        .bind(&asset)
        .fetch_all(&t.app.db)
        .await
        .unwrap();
    assert_eq!(paths.len(), 2);
    assert!(paths.iter().all(|p| std::path::Path::new(p).exists()));
    assert_eq!(
        t.req("GET", &format!("/assets/{uploaded}/original"), None)
            .await
            .0,
        StatusCode::OK
    );
    tokio::fs::write(&motion, b"collision").await.unwrap();
    assert_eq!(
        t.req("POST", &format!("/assets/{asset}/restore"), None)
            .await
            .0,
        StatusCode::CONFLICT
    );
    assert!(!root.join("one.jpg").exists()); // No partial restore on preflight collision.
    tokio::fs::remove_file(&motion).await.unwrap();
    assert_eq!(
        t.req("POST", &format!("/assets/{asset}/restore"), None)
            .await
            .0,
        StatusCode::NO_CONTENT
    );
    assert_eq!(tokio::fs::read(&motion).await.unwrap(), b"external-two");
    assert_eq!(
        tokio::fs::read(root.join("one.jpg")).await.unwrap(),
        b"external-one"
    );
}
#[tokio::test]
async fn source_scan_skips_symlinks_and_low_space_pauses_without_modifying_files() {
    let mut t = Test::new().await;
    let (root, source) = external_source(&t).await;
    let outside = t._temp.path().join("outside.jpg");
    tokio::fs::write(&outside, b"outside-original")
        .await
        .unwrap();
    std::os::unix::fs::symlink(&outside, root.join("link.jpg")).unwrap();
    let run = source_run(&t, &source).await;
    assert_eq!(t.req("GET", "/ingests", None).await.1[0]["files"], 3);
    t.req("POST", &format!("/ingests/{run}/start"), None).await;
    let mut config = (*t.app.config).clone();
    config.reserve_bytes = u64::MAX;
    t.app.config = std::sync::Arc::new(config);
    drain_sources(&t).await;
    assert_eq!(t.req("GET", "/ingests", None).await.1[0]["state"], "failed");
    assert_eq!(t.req("GET", "/assets", None).await.1["items"], json!([]));
    assert_eq!(
        tokio::fs::read(root.join("one.jpg")).await.unwrap(),
        b"external-one"
    );
    assert_eq!(
        tokio::fs::read(&outside).await.unwrap(),
        b"outside-original"
    );
    let mut config = (*t.app.config).clone();
    config.reserve_bytes = 0;
    t.app.config = std::sync::Arc::new(config);
    t.req("POST", &format!("/ingests/{run}/resume"), None).await;
    drain_sources(&t).await;
    assert_eq!(
        t.req("GET", "/assets", None).await.1["items"]
            .as_array()
            .unwrap()
            .len(),
        2
    );
}

#[tokio::test]
async fn source_configuration_is_allowlisted_and_joint_membership_is_explicit() {
    let t = Test::new().await;
    let (root, _source) = external_source(&t).await;
    assert_eq!(
        t.req(
            "POST",
            &format!("/libraries/{}/sources", t.library),
            Some(json!({"path":t.app.config.data}))
        )
        .await
        .0,
        StatusCode::BAD_REQUEST
    );
    assert_eq!(
        t.req(
            "POST",
            &format!("/libraries/{}/sources", t.library),
            Some(json!({"path":root.join("nested")}))
        )
        .await
        .0,
        StatusCode::BAD_REQUEST
    );
    t.req("POST","/users",Some(json!({"name":"Family member","email":"family-member@example.test","password":"different-password"}))).await;
    let token = request(
        &t.app,
        "POST",
        "/auth/login",
        None,
        Some(json!({"email":"family-member@example.test","password":"different-password"})),
    )
    .await
    .1["token"]
        .as_str()
        .unwrap()
        .to_owned();
    assert_eq!(
        request(
            &t.app,
            "GET",
            &format!("/libraries/{}", t.library),
            Some(&token),
            None
        )
        .await
        .0,
        StatusCode::NOT_FOUND
    );
    t.req(
        "POST",
        &format!("/libraries/{}/members", t.library),
        Some(json!({"email":"family-member@example.test"})),
    )
    .await;
    assert_eq!(
        request(
            &t.app,
            "GET",
            &format!("/libraries/{}", t.library),
            Some(&token),
            None
        )
        .await
        .0,
        StatusCode::OK
    );
    assert_eq!(
        request(
            &t.app,
            "POST",
            &format!("/libraries/{}/sources", t.library),
            Some(&token),
            Some(json!({"path":root}))
        )
        .await
        .0,
        StatusCode::FORBIDDEN
    );
    assert_eq!(
        request(
            &t.app,
            "POST",
            &format!("/libraries/{}/members", t.library),
            Some(&token),
            Some(json!({"email":"family-member@example.test"}))
        )
        .await
        .0,
        StatusCode::FORBIDDEN
    );
    let member: String =
        sqlx::query_scalar("SELECT id FROM users WHERE email='family-member@example.test'")
            .fetch_one(&t.app.db)
            .await
            .unwrap();
    t.req(
        "DELETE",
        &format!("/libraries/{}/members/{member}", t.library),
        None,
    )
    .await;
    assert_eq!(
        request(
            &t.app,
            "GET",
            &format!("/libraries/{}", t.library),
            Some(&token),
            None
        )
        .await
        .0,
        StatusCode::NOT_FOUND
    );
    assert_eq!(
        t.req(
            "DELETE",
            &format!(
                "/libraries/{}/members/{}",
                t.library,
                sqlx::query_scalar::<String>("SELECT owner_id FROM libraries WHERE id=?")
                    .bind(&t.library)
                    .fetch_one(&t.app.db)
                    .await
                    .unwrap()
            ),
            None
        )
        .await
        .0,
        StatusCode::BAD_REQUEST
    );
}

#[tokio::test]
async fn source_registration_refuses_saved_device_inode_aliases_even_if_old_path_is_offline() {
    let t = Test::new().await;
    let (root, source) = external_source(&t).await;
    // Disposable catalog fixture for a case/bind alias whose old path is absent.
    // The saved physical identity still reserves the original source.
    sqlx::query("UPDATE library_sources SET path=? WHERE id=?")
        .bind(t._temp.path().join("offline-alias").to_str().unwrap())
        .bind(source)
        .execute(&t.app.db)
        .await
        .unwrap();
    let other = t
        .req("POST", "/libraries", Some(json!({"name":"Other library"})))
        .await
        .1["id"]
        .as_str()
        .unwrap()
        .to_owned();
    let result = t
        .req(
            "POST",
            &format!("/libraries/{other}/sources"),
            Some(json!({"path":root})),
        )
        .await;
    assert_eq!(result.0, StatusCode::BAD_REQUEST);
    assert_eq!(
        tokio::fs::read(root.join("one.jpg")).await.unwrap(),
        b"external-one"
    );
    assert_eq!(
        sqlx::query_scalar::<i64>("SELECT count(*) FROM library_sources WHERE library_id=?")
            .bind(other)
            .fetch_one(&t.app.db)
            .await
            .unwrap(),
        0
    );
}

impl Test {
    async fn visual_fixture(&mut self) {
        let script = self._temp.path().join("visual-fixture.py");
        tokio::fs::write(&script, r#"import sys,json,pathlib
for line in sys.stdin:
 r=json.loads(line)
 v=[0.0]*512
 first=(r.get("text")=="first") if r["kind"]=="text" else pathlib.Path(r["path"]).read_bytes()==b"first"
 v[0 if first else 1]=1.0
 print(json.dumps({"model_key":"openai-clip-b32-3d74acf9-clip224-v1","embedding":v}),flush=True)
"#).await.unwrap();
        let mut config = (*self.app.config).clone();
        config.visual = Some(photos::visual::Config {
            python: std::env::var("PHOTOS_TEST_PYTHON")
                .unwrap_or_else(|_| "python3".into())
                .into(),
            script,
            model: self._temp.path().into(),
            threads: 2,
            max_rss_mib: 2048,
        });
        // This fixture exercises the durable protocol/SQL, not CLIP relevance.
        // Production configuration validation is covered separately.
        self.app.config = std::sync::Arc::new(config);
    }
    async fn visual_preview(&self, asset: &str, bytes: &[u8]) {
        let path = self.app.config.cache.join(format!("{asset}.jpg"));
        tokio::fs::write(&path, bytes).await.unwrap();
        sqlx::query("INSERT INTO previews(asset_id,version,kind,path,mime,size) VALUES(?,1,'preview',?,'image/jpeg',?)
            ON CONFLICT(asset_id,version,kind) DO UPDATE SET path=excluded.path,size=excluded.size")
            .bind(asset).bind(path.to_str().unwrap()).bind(bytes.len() as i64).execute(&self.app.db).await.unwrap();
    }
    async fn visual_control(&self, action: &str) -> (StatusCode, Value) {
        self.req(
            "POST",
            &format!("/libraries/{}/visual", self.library),
            Some(json!({"action":action})),
        )
        .await
    }
    async fn visual_search(&self, query: &str, extra: Value) -> (StatusCode, Value) {
        let mut filter = json!({"library_id":self.library});
        filter
            .as_object_mut()
            .unwrap()
            .extend(extra.as_object().unwrap().clone());
        self.req(
            "POST",
            "/visual/search",
            Some(json!({"query":query,"filter":filter})),
        )
        .await
    }
    async fn new() -> Self {
        let _ = tracing_subscriber::fmt()
            .with_test_writer()
            .with_env_filter("photos=warn")
            .try_init();
        let temp = TempDir::new().unwrap();
        let app = App::open(Config {
            database_url: std::env::var("PHOTOS_TEST_DATABASE_URL")
                .expect("Run python3 scripts/check.py"),
            database_schema: format!("test_{}", photos::id().replace('-', "")),
            data: temp.path().join("state"),
            originals: temp.path().join("originals"),
            cache: temp.path().join("cache"),
            reserve_bytes: 0,
            cache_limit_bytes: 100 * 1024 * 1024,
            require_marker: false,
            bootstrap_token: Some("test-secret".into()),
            ingest_roots: vec![temp.path().join("external")],
            visual: None,
        })
        .await
        .unwrap();
        let result=request(&app,"POST","/auth/bootstrap",None,Some(json!({"email":"owner@example.test","password":"correct-horse-battery","bootstrap_token":"test-secret"}))).await;
        assert_eq!(result.0, StatusCode::OK, "{}", result.1);
        let token = result.1["token"].as_str().unwrap().to_owned();
        let libraries = request(&app, "GET", "/libraries", Some(&token), None)
            .await
            .1;
        let library = libraries[0]["id"].as_str().unwrap().to_owned();
        Self {
            _temp: temp,
            app,
            token,
            library,
        }
    }
    async fn req(&self, method: &str, path: &str, body: Option<Value>) -> (StatusCode, Value) {
        request(&self.app, method, path, Some(&self.token), body).await
    }
    async fn draft(&self, bytes: &[u8]) -> Value {
        let result=self.req("POST","/assets",Some(json!({"library_id":self.library,"name":"sample.jpg","media_type":"photo",
            "resources":[{"name":"sample.jpg","role":"still","mime":"image/jpeg","size":bytes.len(),"sha256":auth::hash(std::str::from_utf8(bytes).unwrap())}]}))).await;
        assert_eq!(result.0, StatusCode::OK, "{}", result.1);
        result.1
    }
    async fn store(&self, bytes: &[u8]) -> String {
        let draft = self.draft(bytes).await;
        let uid = draft["uploads"][0]["id"].as_str().unwrap();
        let result = chunk(&self.app, &self.token, uid, 0, bytes).await;
        assert_eq!(result.0, StatusCode::OK, "{}", result.1);
        assert_eq!(
            self.req("POST", &format!("/uploads/{uid}/complete"), None)
                .await
                .0,
            StatusCode::OK
        );
        let aid = draft["id"].as_str().unwrap();
        assert_eq!(
            self.req(
                "POST",
                &format!("/assets/{aid}/finalize"),
                Some(json!({"version":1}))
            )
            .await
            .0,
            StatusCode::OK
        );
        aid.to_owned()
    }
}

#[tokio::test]
async fn visual_is_disabled_by_default_and_requires_owner_opt_in() {
    let t = Test::new().await;
    let status = t
        .req("GET", &format!("/libraries/{}/visual", t.library), None)
        .await;
    assert_eq!(status.0, StatusCode::OK);
    assert_eq!(status.1["available"], false);
    assert_eq!(status.1["enabled"], false);
    assert_eq!(t.visual_control("enable").await.0, StatusCode::CONFLICT);
    assert_eq!(
        t.visual_search("horse", json!({})).await.0,
        StatusCode::CONFLICT
    );
    assert!(!photos::visual::tick(&t.app).await.unwrap());
    let count: i64 = sqlx::query_scalar("SELECT count(*) FROM visual_jobs")
        .fetch_one(&t.app.db)
        .await
        .unwrap();
    assert_eq!(count, 0);
}

#[tokio::test]
async fn visual_jobs_pause_recover_incrementally_index_and_reuse_embeddings() {
    let mut t = Test::new().await;
    t.visual_fixture().await;
    let first = t.store(b"first").await;
    let second = t.store(b"second").await;
    t.visual_preview(&first, b"first").await;
    assert_eq!(t.visual_control("enable").await.0, StatusCode::OK);
    assert_eq!(t.visual_control("pause").await.0, StatusCode::OK);
    assert!(!photos::visual::tick(&t.app).await.unwrap());
    t.visual_control("resume").await;
    sqlx::query("UPDATE visual_jobs SET status='running'")
        .execute(&t.app.db)
        .await
        .unwrap();
    photos::visual::recover(&t.app).await.unwrap();
    assert!(photos::visual::tick(&t.app).await.unwrap());
    assert!(!photos::visual::tick(&t.app).await.unwrap());
    // A new preview queues automatically, including across browser closure.
    t.visual_preview(&second, b"second").await;
    assert!(photos::visual::tick(&t.app).await.unwrap());
    sqlx::query("UPDATE visual_jobs SET status='running',updated_at=? WHERE asset_id=?")
        .bind(photos::now() - 600)
        .bind(&second)
        .execute(&t.app.db)
        .await
        .unwrap();
    assert!(
        photos::visual::tick(&t.app).await.unwrap(),
        "Stale claims recover without a server restart"
    );
    let search = t.visual_search("first", json!({})).await;
    assert_eq!(search.0, StatusCode::OK, "{}", search.1);
    assert_eq!(search.1["items"][0]["id"], first);
    assert_eq!(search.1["items"].as_array().unwrap().len(), 2);
    t.visual_control("pause").await;
    assert_eq!(t.visual_search("first", json!({})).await.0, StatusCode::OK);
    t.visual_control("disable").await;
    assert_eq!(
        t.visual_search("first", json!({})).await.0,
        StatusCode::CONFLICT
    );
    t.visual_control("enable").await;
    assert!(
        !photos::visual::tick(&t.app).await.unwrap(),
        "Re-enable must reuse current embeddings"
    );
    let status = t
        .req("GET", &format!("/libraries/{}/visual", t.library), None)
        .await
        .1;
    assert_eq!(status["indexed"], 2);
    assert_eq!(status["pending"], 0);
}

#[tokio::test]
async fn visual_search_applies_permissions_albums_archive_and_current_rendition() {
    let mut t = Test::new().await;
    t.visual_fixture().await;
    let first = t.store(b"first").await;
    let second = t.store(b"second").await;
    for (id, bytes) in [
        (&first, b"first".as_slice()),
        (&second, b"second".as_slice()),
    ] {
        t.visual_preview(id, bytes).await;
    }
    t.visual_control("enable").await;
    while photos::visual::tick(&t.app).await.unwrap() {}
    t.req(
        "PATCH",
        &format!("/assets/{first}"),
        Some(json!({"archived":true,"favorite":true})),
    )
    .await;
    assert_eq!(
        t.visual_search("first", json!({})).await.1["items"][0]["id"],
        second
    );
    assert_eq!(
        t.visual_search("first", json!({"include_archived":true}))
            .await
            .1["items"][0]["id"],
        first
    );
    assert_eq!(
        t.visual_search("first", json!({"favorite":true,"include_archived":true}))
            .await
            .1["items"]
            .as_array()
            .unwrap()
            .len(),
        1
    );
    let album = t
        .req(
            "POST",
            "/albums",
            Some(json!({"library_id":t.library,"name":"Visual token"})),
        )
        .await
        .1["id"]
        .as_str()
        .unwrap()
        .to_owned();
    t.req("POST", &format!("/albums/{album}/assets/{second}"), None)
        .await;
    let token = auth::issue(
        &t.app,
        &sqlx::query_scalar::<String>("SELECT owner_id FROM libraries WHERE id=?")
            .bind(&t.library)
            .fetch_one(&t.app.db)
            .await
            .unwrap(),
        "visual album",
        &["read".into()],
        Some(&t.library),
        Some(&album),
        3600,
    )
    .await
    .unwrap()["token"]
        .as_str()
        .unwrap()
        .to_owned();
    let response = request(
        &t.app,
        "POST",
        "/visual/search",
        Some(&token),
        Some(json!({"query":"first","filter":{"library_id":t.library,"include_archived":true}})),
    )
    .await;
    assert_eq!(response.0, StatusCode::OK, "{}", response.1);
    assert_eq!(response.1["items"].as_array().unwrap().len(), 1);
    assert_eq!(response.1["items"][0]["id"], second);
    assert_eq!(
        request(
            &t.app,
            "GET",
            &format!("/libraries/{}/visual", t.library),
            Some(&token),
            None
        )
        .await
        .0,
        StatusCode::FORBIDDEN
    );
    assert_eq!(
        request(
            &t.app,
            "POST",
            &format!("/libraries/{}/visual", t.library),
            Some(&token),
            Some(json!({"action":"disable"}))
        )
        .await
        .0,
        StatusCode::FORBIDDEN
    );
    let other=t.req("POST","/users",Some(json!({"email":"visual-private@example.test","name":"Other","password":"another-password-long"}))).await.1;
    let other_token = auth::issue(
        &t.app,
        other["id"].as_str().unwrap(),
        "other",
        &["read".into(), "account".into()],
        None,
        None,
        3600,
    )
    .await
    .unwrap()["token"]
        .as_str()
        .unwrap()
        .to_owned();
    assert_eq!(
        request(
            &t.app,
            "POST",
            "/visual/search",
            Some(&other_token),
            Some(json!({"query":"first","filter":{"library_id":t.library}}))
        )
        .await
        .0,
        StatusCode::NOT_FOUND
    );
    t.req("DELETE", &format!("/assets/{second}"), None).await;
    assert_eq!(
        t.visual_search("first", json!({})).await.1["items"],
        json!([])
    );
    assert_eq!(
        t.visual_search("first", json!({"trash":true})).await.0,
        StatusCode::BAD_REQUEST
    );
    assert_eq!(
        t.visual_search("", json!({})).await.0,
        StatusCode::BAD_REQUEST
    );
    assert_eq!(
        t.visual_search("first", json!({"q":"second"})).await.0,
        StatusCode::BAD_REQUEST
    );
    // Pending and different current renditions never reuse old image vectors.
    sqlx::query("UPDATE assets SET current_version=2 WHERE id=?")
        .bind(&first)
        .execute(&t.app.db)
        .await
        .unwrap();
    assert_eq!(
        t.visual_search("first", json!({"include_archived":true}))
            .await
            .1["items"],
        json!([])
    );
}

#[tokio::test]
async fn visual_preview_changes_invalidate_vectors_and_failed_jobs_retry() {
    let mut t = Test::new().await;
    t.visual_fixture().await;
    let asset = t.store(b"first").await;
    t.visual_preview(&asset, b"first").await;
    t.visual_control("enable").await;
    photos::visual::tick(&t.app).await.unwrap();
    t.visual_preview(&asset, b"second").await;
    assert_eq!(
        t.visual_search("first", json!({})).await.1["items"],
        json!([])
    );
    photos::visual::tick(&t.app).await.unwrap();
    let generation: i64 = sqlx::query_scalar("SELECT generation FROM visual_embeddings")
        .fetch_one(&t.app.db)
        .await
        .unwrap();
    assert_eq!(generation, 2);
    t.visual_preview(&asset, b"first").await;
    let preview = t.app.config.cache.join(format!("{asset}.jpg"));
    tokio::fs::remove_file(&preview).await.unwrap();
    photos::visual::tick(&t.app).await.unwrap();
    let status = t
        .req("GET", &format!("/libraries/{}/visual", t.library), None)
        .await
        .1;
    assert_eq!(status["failed"], 1);
    assert!(
        !photos::visual::tick(&t.app).await.unwrap(),
        "Failures must not hot-loop"
    );
    tokio::fs::write(&preview, b"first").await.unwrap();
    t.visual_control("retry").await;
    photos::visual::tick(&t.app).await.unwrap();
    assert_eq!(
        t.visual_search("first", json!({})).await.1["items"][0]["id"],
        asset
    );
    sqlx::query("DELETE FROM previews WHERE asset_id=?")
        .bind(&asset)
        .execute(&t.app.db)
        .await
        .unwrap();
    assert_eq!(
        t.visual_search("first", json!({})).await.1["items"],
        json!([])
    );
}

#[tokio::test]
async fn visual_worker_protocol_failure_and_disk_reserve_fail_safely() {
    let mut t = Test::new().await;
    t.visual_fixture().await;
    let asset = t.store(b"first").await;
    t.visual_preview(&asset, b"first").await;
    t.visual_control("enable").await;
    let mut config = (*t.app.config).clone();
    config.reserve_bytes = u64::MAX;
    t.app.config = std::sync::Arc::new(config);
    assert!(!photos::visual::tick(&t.app).await.unwrap());
    assert_eq!(
        t.req("GET", &format!("/libraries/{}/visual", t.library), None)
            .await
            .1["blocked_low_space"],
        true
    );
    let mut config = (*t.app.config).clone();
    config.reserve_bytes = 0;
    let script = config.visual.as_ref().unwrap().script.clone();
    t.app.config = std::sync::Arc::new(config);
    tokio::fs::write(script,"import sys\nfor line in sys.stdin:\n print('{\"model_key\":\"wrong\",\"embedding\":[1]}',flush=True)\n").await.unwrap();
    assert!(photos::visual::tick(&t.app).await.unwrap());
    assert!(!photos::visual::tick(&t.app).await.unwrap());
    let status = t
        .req("GET", &format!("/libraries/{}/visual", t.library), None)
        .await
        .1;
    assert_eq!(status["failed"], 1);
    assert_eq!(status["indexed"], 0);
    assert_eq!(
        t.visual_search("first", json!({})).await.0,
        StatusCode::SERVICE_UNAVAILABLE
    );
    assert_eq!(
        tokio::fs::read(t.app.config.cache.join(format!("{asset}.jpg")))
            .await
            .unwrap(),
        b"first"
    );
}

#[tokio::test]
async fn visual_opt_in_cannot_lose_a_concurrently_generated_preview() {
    let t = Test::new().await;
    let asset = t.store(b"concurrent").await;
    let mut tx = t.app.db.begin().await.unwrap();
    sqlx::query("SELECT id FROM libraries WHERE id=? FOR UPDATE")
        .bind(&t.library)
        .fetch_one(&mut *tx)
        .await
        .unwrap();
    let app = t.app.clone();
    let producer_asset = asset.clone();
    let mut producer = tokio::spawn(async move {
        sqlx::query("INSERT INTO previews VALUES(?,1,'preview','unused.jpg','image/jpeg',1)")
            .bind(producer_asset)
            .execute(&app.db)
            .await
            .unwrap();
    });
    assert!(
        tokio::time::timeout(std::time::Duration::from_millis(100), &mut producer)
            .await
            .is_err(),
        "Preview producer must wait for the enable transaction"
    );
    sqlx::query(
        "INSERT INTO visual_settings(library_id,enabled,model_key,updated_at) VALUES(?,true,?,1)",
    )
    .bind(&t.library)
    .bind(photos::visual::MODEL_KEY)
    .execute(&mut *tx)
    .await
    .unwrap();
    tx.commit().await.unwrap();
    producer.await.unwrap();
    let jobs: i64 = sqlx::query_scalar("SELECT count(*) FROM visual_jobs WHERE asset_id=?")
        .bind(asset)
        .fetch_one(&t.app.db)
        .await
        .unwrap();
    assert_eq!(
        jobs, 1,
        "Producer must see the committed opt-in even though its insert started earlier"
    );
}

#[tokio::test]
async fn visual_existing_library_backfill_is_bounded_and_durable() {
    let mut t = Test::new().await;
    t.visual_fixture().await;
    sqlx::query("INSERT INTO assets(id,library_id,name,media_type,current_version)
        SELECT 'batch-'||lpad(n::text,4,'0'),?,'fixture.jpg','photo',1 FROM generate_series(1,600) n")
        .bind(&t.library).execute(&t.app.db).await.unwrap();
    sqlx::query("INSERT INTO previews SELECT id,1,'preview','missing-preview.jpg','image/jpeg',1 FROM assets WHERE library_id=?")
        .bind(&t.library).execute(&t.app.db).await.unwrap();
    assert_eq!(t.visual_control("enable").await.0, StatusCode::OK);
    let count =
        || sqlx::query_scalar::<i64>("SELECT count(*) FROM visual_jobs").fetch_one(&t.app.db);
    assert_eq!(count().await.unwrap(), 256);
    t.visual_control("pause").await;
    assert!(!photos::visual::tick(&t.app).await.unwrap());
    assert_eq!(count().await.unwrap(), 256);
    photos::visual::recover(&t.app).await.unwrap();
    t.visual_control("resume").await;
    for _ in 0..2 {
        // Simulate completed queued work; this test measures discovery, not inference.
        sqlx::query("UPDATE visual_jobs SET status='done'")
            .execute(&t.app.db)
            .await
            .unwrap();
        photos::visual::tick(&t.app).await.unwrap();
    }
    assert_eq!(count().await.unwrap(), 600);
    let status = t
        .req("GET", &format!("/libraries/{}/visual", t.library), None)
        .await
        .1;
    assert_eq!(status["discovering"], false);
    assert_eq!(status["eligible"], 600);
}

#[tokio::test]
#[ignore = "Requires the prepared private local CLIP artifact, Python runtime and demo preview dataset"]
async fn visual_actual_offline_worker_indexes_and_searches_private_copies() {
    let mut t = Test::new().await;
    let root = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
        .parent()
        .unwrap();
    let mut config = (*t.app.config).clone();
    config.visual = Some(photos::visual::Config {
        python: root.join("data/semantic-benchmark/venv/bin/python"),
        script: root.join("scripts/visual-worker.py"),
        model: root.join("data/visual-model"),
        threads: 2,
        max_rss_mib: 2048,
    });
    t.app.config = std::sync::Arc::new(config);
    let dataset: Value = serde_json::from_slice(
        &tokio::fs::read(root.join("data/semantic-benchmark/run-2/dataset.json"))
            .await
            .unwrap(),
    )
    .unwrap();
    let mut ids = vec![];
    let started = std::time::Instant::now();
    for index in [12, 1, 17] {
        let original = root
            .join("data/semantic-benchmark/run-2")
            .join(dataset[index]["image"].as_str().unwrap());
        let before = storage::sha256(&original).await.unwrap();
        let asset = t.store(format!("fixture-{index}").as_bytes()).await;
        t.visual_preview(&asset, &tokio::fs::read(&original).await.unwrap())
            .await;
        assert_eq!(storage::sha256(&original).await.unwrap(), before);
        ids.push(asset);
    }
    assert_eq!(t.visual_control("enable").await.0, StatusCode::OK);
    for _ in 0..3 {
        assert!(photos::visual::tick(&t.app).await.unwrap());
    }
    assert!(!photos::visual::tick(&t.app).await.unwrap());
    for (query, index) in [
        ("a beach", 0),
        ("bare feet in snow", 1),
        ("a water bottle", 2),
    ] {
        let result = t.visual_search(query, json!({})).await;
        assert_eq!(result.0, StatusCode::OK, "{}", result.1);
        assert_eq!(
            result.1["items"][0]["id"], ids[index],
            "actual query {query}"
        );
    }
    t.visual_control("disable").await; // Unload; enable must reuse persistent vectors.
    t.visual_control("enable").await;
    assert!(!photos::visual::tick(&t.app).await.unwrap());
    assert_eq!(
        t.visual_search("a water bottle", json!({})).await.1["items"][0]["id"],
        ids[2]
    );
    t.visual_control("disable").await;
    // Exercise the real RSS watchdog, not just a stand-in process protocol.
    let mut config = (*t.app.config).clone();
    config.visual.as_mut().unwrap().max_rss_mib = 512;
    t.app.config = std::sync::Arc::new(config);
    t.visual_control("enable").await;
    let preview_path: String =
        sqlx::query_scalar("SELECT path FROM previews WHERE asset_id=? AND kind='preview'")
            .bind(&ids[0])
            .fetch_one(&t.app.db)
            .await
            .unwrap();
    t.visual_preview(&ids[0], &tokio::fs::read(preview_path).await.unwrap())
        .await;
    assert!(photos::visual::tick(&t.app).await.unwrap());
    // The watchdog samples RSS rather than imposing a synchronous allocation
    // limit; allow it to observe resident image weights before the next request.
    tokio::time::sleep(std::time::Duration::from_millis(300)).await;
    let failed: i64 = sqlx::query_scalar("SELECT count(*) FROM visual_jobs WHERE status='failed'")
        .fetch_one(&t.app.db)
        .await
        .unwrap();
    if failed == 0 {
        assert_eq!(
            t.visual_search("a water bottle", json!({})).await.0,
            StatusCode::SERVICE_UNAVAILABLE
        );
    } else {
        assert_eq!(
            failed, 1,
            "Resource failure belongs to the one invalidated job"
        );
        assert!(
            !photos::visual::tick(&t.app).await.unwrap(),
            "Resource failures do not hot-loop"
        );
    }
    let retained: i64 = sqlx::query_scalar("SELECT count(*) FROM visual_embeddings")
        .fetch_one(&t.app.db)
        .await
        .unwrap();
    assert_eq!(
        retained, 3,
        "Worker resource failure must not erase persistent embeddings"
    );
    println!(
        "Actual offline worker: 3 private images, 4 text requests, unload/reload; elapsed {:?}",
        started.elapsed()
    );
}
async fn request(
    app: &App,
    method: &str,
    path: &str,
    token: Option<&str>,
    body: Option<Value>,
) -> (StatusCode, Value) {
    let mut builder = Request::builder()
        .method(method)
        .uri(format!("/api/v1{path}"))
        .header("Content-Type", "application/json");
    if let Some(token) = token {
        builder = builder.header("Authorization", format!("Bearer {token}"));
    }
    let response = api::router(app.clone(), "nonexistent".into())
        .oneshot(
            builder
                .body(Body::from(body.map(|v| v.to_string()).unwrap_or_default()))
                .unwrap(),
        )
        .await
        .unwrap();
    let status = response.status();
    let body = response.into_body().collect().await.unwrap().to_bytes();
    (
        status,
        serde_json::from_slice(&body).unwrap_or(json!(String::from_utf8_lossy(&body))),
    )
}
async fn chunk(
    app: &App,
    token: &str,
    upload: &str,
    offset: u64,
    bytes: &[u8],
) -> (StatusCode, Value) {
    let response = api::router(app.clone(), "nonexistent".into())
        .oneshot(
            Request::builder()
                .method("PATCH")
                .uri(format!("/api/v1/uploads/{upload}"))
                .header("Authorization", format!("Bearer {token}"))
                .header("Upload-Offset", offset.to_string())
                .body(Body::from(bytes.to_vec()))
                .unwrap(),
        )
        .await
        .unwrap();
    let status = response.status();
    let body = response.into_body().collect().await.unwrap().to_bytes();
    (status, serde_json::from_slice(&body).unwrap())
}
#[tokio::test]
async fn bootstrap_is_once_and_auth_is_required() {
    let t = Test::new().await;
    assert_eq!(
        request(&t.app, "GET", "/libraries", None, None).await.0,
        StatusCode::UNAUTHORIZED
    );
    assert_eq!(
        t.req(
            "POST",
            "/auth/bootstrap",
            Some(
                json!({"email":"x","password":"another-password","bootstrap_token":"test-secret"})
            )
        )
        .await
        .0,
        StatusCode::CONFLICT
    );
    assert_eq!(
        t.req(
            "POST",
            "/auth/login",
            Some(json!({"email":"owner@example.test","password":"wrong"}))
        )
        .await
        .0,
        StatusCode::UNAUTHORIZED
    );
}
#[tokio::test]
async fn resumable_upload_and_complete_asset_verification() {
    let t = Test::new().await;
    let draft = t.draft(b"hello world").await;
    let uid = draft["uploads"][0]["id"].as_str().unwrap();
    let aid = draft["id"].as_str().unwrap();
    assert_eq!(
        t.req(
            "POST",
            &format!("/assets/{aid}/finalize"),
            Some(json!({"version":1}))
        )
        .await
        .0,
        StatusCode::CONFLICT
    );
    assert_eq!(
        chunk(&t.app, &t.token, uid, 0, b"hello ").await.0,
        StatusCode::OK
    );
    assert_eq!(
        chunk(&t.app, &t.token, uid, 0, b"hello ").await.0,
        StatusCode::CONFLICT
    );
    assert_eq!(
        t.req("GET", &format!("/uploads/{uid}"), None).await.1["offset"],
        6
    );
    assert_eq!(
        chunk(&t.app, &t.token, uid, 6, b"world").await.0,
        StatusCode::OK
    );
    assert_eq!(
        t.req("POST", &format!("/uploads/{uid}/complete"), None)
            .await
            .0,
        StatusCode::OK
    );
    assert_eq!(
        t.req(
            "POST",
            &format!("/assets/{aid}/finalize"),
            Some(json!({"version":1}))
        )
        .await
        .0,
        StatusCode::OK
    );
    assert_eq!(
        t.req(
            "POST",
            &format!("/assets/{aid}/finalize"),
            Some(json!({"version":1}))
        )
        .await
        .0,
        StatusCode::OK
    );
    let response = api::router(t.app.clone(), "nonexistent".into())
        .oneshot(
            Request::builder()
                .uri(format!("/api/v1/assets/{aid}/original"))
                .header("Authorization", format!("Bearer {}", t.token))
                .header("Range", "bytes=6-10")
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(response.status(), StatusCode::PARTIAL_CONTENT);
    assert_eq!(
        response.into_body().collect().await.unwrap().to_bytes(),
        &b"world"[..]
    );
}
#[tokio::test]
async fn hash_mismatch_resets_upload() {
    let t = Test::new().await;
    let draft = t.draft(b"hello").await;
    let uid = draft["uploads"][0]["id"].as_str().unwrap();
    chunk(&t.app, &t.token, uid, 0, b"wrong").await;
    assert_eq!(
        t.req("POST", &format!("/uploads/{uid}/complete"), None)
            .await
            .0,
        StatusCode::BAD_REQUEST
    );
    assert_eq!(
        t.req("GET", &format!("/uploads/{uid}"), None).await.1["offset"],
        0
    );
}
#[tokio::test]
async fn live_photo_cannot_finalize_partial_pair() {
    let t = Test::new().await;
    let draft=t.req("POST","/assets",Some(json!({"library_id":t.library,"name":"live","media_type":"live","resources":[
        {"name":"still.heic","role":"still","mime":"image/heic","size":5,"sha256":auth::hash("still")},
        {"name":"motion.mov","role":"motion","mime":"video/quicktime","size":6,"sha256":auth::hash("motion")}]}))).await.1;
    let aid = draft["id"].as_str().unwrap();
    let uid = draft["uploads"][0]["id"].as_str().unwrap();
    chunk(&t.app, &t.token, uid, 0, b"still").await;
    t.req("POST", &format!("/uploads/{uid}/complete"), None)
        .await;
    assert_eq!(
        t.req(
            "POST",
            &format!("/assets/{aid}/finalize"),
            Some(json!({"version":1}))
        )
        .await
        .0,
        StatusCode::CONFLICT
    );
}
#[tokio::test]
async fn album_tokens_cannot_escape_scope_or_escalate() {
    let t = Test::new().await;
    let allowed = t.store(b"allowed").await;
    let secret = t.store(b"secret").await;
    let album = t
        .req(
            "POST",
            "/albums",
            Some(json!({"library_id":t.library,"name":"Clock"})),
        )
        .await
        .1["id"]
        .as_str()
        .unwrap()
        .to_owned();
    t.req("POST", &format!("/albums/{album}/assets/{allowed}"), None)
        .await;
    let token = t
        .req(
            "POST",
            "/tokens",
            Some(json!({"library_id":t.library,"name":"Clock","album_id":album})),
        )
        .await
        .1["token"]
        .as_str()
        .unwrap()
        .to_owned();
    let list = request(&t.app, "GET", "/assets", Some(&token), None)
        .await
        .1;
    assert_eq!(list["items"].as_array().unwrap().len(), 1);
    assert_eq!(
        request(
            &t.app,
            "GET",
            &format!("/assets/{secret}"),
            Some(&token),
            None
        )
        .await
        .0,
        StatusCode::NOT_FOUND
    );
    assert_eq!(
        request(
            &t.app,
            "GET",
            &format!("/assets/{allowed}/original"),
            Some(&token),
            None
        )
        .await
        .0,
        StatusCode::FORBIDDEN
    );
    assert_eq!(
        request(
            &t.app,
            "POST",
            "/tokens",
            Some(&token),
            Some(json!({"library_id":t.library,"name":"escape"}))
        )
        .await
        .0,
        StatusCode::FORBIDDEN
    );
    assert_eq!(
        request(
            &t.app,
            "DELETE",
            &format!("/assets/{allowed}"),
            Some(&token),
            None
        )
        .await
        .0,
        StatusCode::FORBIDDEN
    );
}
#[tokio::test]
async fn family_libraries_are_private() {
    let t = Test::new().await;
    let asset = t.store(b"private").await;
    assert_eq!(t.req("POST","/users",Some(json!({"name":"Family","email":"family@example.test","password":"another-good-password"}))).await.0,StatusCode::OK);
    let token = request(
        &t.app,
        "POST",
        "/auth/login",
        None,
        Some(json!({"email":"family@example.test","password":"another-good-password"})),
    )
    .await
    .1["token"]
        .as_str()
        .unwrap()
        .to_owned();
    assert_eq!(
        request(
            &t.app,
            "GET",
            &format!("/assets/{asset}"),
            Some(&token),
            None
        )
        .await
        .0,
        StatusCode::NOT_FOUND
    );
    assert_eq!(
        request(&t.app, "GET", "/assets", Some(&token), None)
            .await
            .1["items"],
        json!([])
    );
    assert_eq!(
        request(&t.app, "GET", "/users", Some(&token), None).await.0,
        StatusCode::FORBIDDEN
    );
}
#[tokio::test]
async fn low_space_and_missing_mount_refuse_upload() {
    let mut t = Test::new().await;
    let draft = t.draft(b"hello").await;
    let uid = draft["uploads"][0]["id"].as_str().unwrap();
    let mut config = (*t.app.config).clone();
    config.reserve_bytes = u64::MAX;
    t.app.config = std::sync::Arc::new(config);
    assert_eq!(
        chunk(&t.app, &t.token, uid, 0, b"hello").await.0,
        StatusCode::INSUFFICIENT_STORAGE
    );
    let mut config = (*t.app.config).clone();
    config.require_marker = true;
    t.app.config = std::sync::Arc::new(config);
    assert_eq!(
        chunk(&t.app, &t.token, uid, 0, b"hello").await.0,
        StatusCode::SERVICE_UNAVAILABLE
    );
}
#[tokio::test]
async fn import_copy_is_restartable_and_verified() {
    let t = Test::new().await;
    let source = t._temp.path().join("source");
    tokio::fs::create_dir_all(source.join("nested"))
        .await
        .unwrap();
    tokio::fs::write(source.join("nested/photo.jpg"), b"demo-original")
        .await
        .unwrap();
    let inventory = importer::inspect(&t.app, &source).await.unwrap();
    let import = inventory["id"].as_str().unwrap();
    importer::adopt(&t.app, import, &t.library, false)
        .await
        .unwrap();
    importer::adopt(&t.app, import, &t.library, false)
        .await
        .unwrap();
    assert_eq!(
        importer::verify(&t.app, import).await.unwrap()["verified"],
        true
    );
    assert!(source.join("nested/photo.jpg").exists());
    assert_eq!(
        t.req("GET", "/assets", None).await.1["items"]
            .as_array()
            .unwrap()
            .len(),
        1
    );
}
#[tokio::test]
async fn move_requires_safety_and_preserves_bytes() {
    let t = Test::new().await;
    let source = t._temp.path().join("source");
    tokio::fs::create_dir_all(&source).await.unwrap();
    tokio::fs::write(source.join("photo.jpg"), b"demo-original")
        .await
        .unwrap();
    let inventory = importer::inspect(&t.app, &source).await.unwrap();
    let import = inventory["id"].as_str().unwrap();
    assert!(importer::adopt(&t.app, import, &t.library, true)
        .await
        .is_err());
    importer::retry_errors(&t.app, import).await.unwrap();
    importer::stage(&t.app, import, &t._temp.path().join("safety"))
        .await
        .unwrap();
    importer::adopt(&t.app, import, &t.library, true)
        .await
        .unwrap();
    assert!(!source.join("photo.jpg").exists());
    assert_eq!(
        importer::verify(&t.app, import).await.unwrap()["verified"],
        true
    );
    let file = sqlx::query("SELECT safety_path FROM import_files WHERE import_id=?")
        .bind(import)
        .fetch_one(&t.app.db)
        .await
        .unwrap();
    assert_eq!(
        storage::sha256(std::path::Path::new(&file.get::<String, _>("safety_path")))
            .await
            .unwrap(),
        auth::hash("demo-original")
    );
}
#[tokio::test]
async fn trash_retention_keeps_tombstone_and_expires_bytes() {
    let t = Test::new().await;
    let aid = t.store(b"photo").await;
    t.req("DELETE", &format!("/assets/{aid}"), None).await;
    assert_eq!(t.req("GET", "/assets", None).await.1["items"], json!([]));
    assert_eq!(
        t.req("GET", "/assets?trash=true", None).await.1["items"]
            .as_array()
            .unwrap()
            .len(),
        1
    );
    assert_eq!(
        t.req("POST", &format!("/assets/{aid}/restore"), None)
            .await
            .0,
        StatusCode::NO_CONTENT
    );
    assert!(t.req("GET", &format!("/assets/{aid}"), None).await.1["deleted_at"].is_null());
    assert_eq!(
        t.req("GET", "/assets", None).await.1["items"]
            .as_array()
            .unwrap()
            .len(),
        1
    );
    sqlx::query("UPDATE assets SET deleted_at=? WHERE id=?")
        .bind(photos::now() - 31 * 86400)
        .bind(&aid)
        .execute(&t.app.db)
        .await
        .unwrap();
    assert_eq!(
        photos::media::retention(&t.app).await.unwrap()["expired_resources"],
        1
    );
    assert_eq!(
        t.req("POST", &format!("/assets/{aid}/restore"), None)
            .await
            .0,
        StatusCode::CONFLICT
    );
    assert_eq!(
        t.req("GET", &format!("/assets/{aid}"), None).await.0,
        StatusCode::OK
    );
}
#[tokio::test]
async fn trash_date_basis_controls_order_buckets_paging_and_selection() {
    let t = Test::new().await;
    let a = t.store(b"trash-date-a").await;
    let b = t.store(b"trash-date-b").await;
    let c = t.store(b"trash-date-c").await;
    for (asset, capture, deleted) in [
        (&a, "2001-01-01T12:00:00Z", 1735776000i64),
        (&b, "2024-01-01T12:00:00Z", 1735689600),
        (&c, "2002-01-01T12:00:00Z", 1735776000),
    ] {
        sqlx::query("UPDATE assets SET captured_at=?,deleted_at=? WHERE id=?")
            .bind(capture)
            .bind(deleted)
            .bind(asset)
            .execute(&t.app.db)
            .await
            .unwrap();
    }
    assert_eq!(
        t.req("GET", "/assets?trash=true&date_basis=capture", None)
            .await
            .1["items"][0]["id"],
        b
    );
    let query = "/assets?trash=true&date_basis=deleted&limit=1";
    let mut page = t.req("GET", query, None).await.1;
    let mut ids = vec![page["items"][0]["id"].as_str().unwrap().to_owned()];
    while let Some(cursor) = page["next_cursor"].as_str() {
        let cursor: String = url::form_urlencoded::byte_serialize(cursor.as_bytes()).collect();
        page = t
            .req("GET", &format!("{query}&cursor={cursor}"), None)
            .await
            .1;
        ids.push(page["items"][0]["id"].as_str().unwrap().to_owned());
    }
    assert_eq!(ids.last().unwrap(), &b);
    let mut expected = vec![a.clone(), b.clone(), c.clone()];
    expected.sort();
    ids.sort();
    assert_eq!(ids, expected);
    assert_eq!(
        t.req(
            "GET",
            "/assets?trash=true&date_basis=deleted&sort=oldest",
            None
        )
        .await
        .1["items"][0]["id"],
        b
    );
    let buckets = t
        .req(
            "GET",
            "/timeline/buckets?trash=true&date_basis=deleted",
            None,
        )
        .await
        .1;
    assert_eq!(buckets["total"], 3);
    assert_eq!(
        buckets["buckets"],
        json!([{"date":"2025-01-02","count":2},{"date":"2025-01-01","count":1}])
    );
    assert_eq!(
        t.req(
            "GET",
            "/assets?trash=true&date_basis=deleted&from=2025-01-02&to=2025-01-03",
            None
        )
        .await
        .1["items"]
            .as_array()
            .unwrap()
            .len(),
        2
    );
    for query in [
        "/assets?date_basis=deleted",
        "/assets?trash=true&date_basis=invalid",
    ] {
        assert_eq!(t.req("GET", query, None).await.0, StatusCode::BAD_REQUEST);
    }
    let selected=t.req("POST","/assets/bulk",Some(json!({"selection":{"filter":{"trash":true,"date_basis":"deleted","from":"2025-01-02","to":"2025-01-03"}},"action":"restore"}))).await;
    assert_eq!(selected.1["selected"], 2);
    assert_eq!(
        t.req("GET", "/assets?trash=true", None).await.1["items"][0]["id"],
        b
    );
}

#[tokio::test]
async fn trash_previews_require_restore_permission_and_expire_with_retention() {
    let t = Test::new().await;
    let asset = t.store(b"trash-preview-original").await;
    for kind in ["thumbnail", "preview"] {
        let path = t.app.config.cache.join(format!("trash-{kind}.jpg"));
        tokio::fs::write(&path, b"preview").await.unwrap();
        sqlx::query("INSERT INTO previews VALUES(?,1,?,?,'image/jpeg',7)")
            .bind(&asset)
            .bind(kind)
            .bind(path.to_string_lossy().as_ref())
            .execute(&t.app.db)
            .await
            .unwrap();
    }
    let read_token = t
        .req(
            "POST",
            "/tokens",
            Some(json!({"name":"Read only","library_id":t.library})),
        )
        .await
        .1["token"]
        .as_str()
        .unwrap()
        .to_owned();
    let ticket = request(
        &t.app,
        "POST",
        "/media-tickets",
        Some(&read_token),
        Some(json!({"asset_id":asset,"kind":"thumbnail"})),
    )
    .await
    .1;
    let old_url = ticket["url"]
        .as_str()
        .unwrap()
        .strip_prefix("/api/v1")
        .unwrap();
    t.req("DELETE", &format!("/assets/{asset}"), None).await;
    for kind in ["thumbnail", "preview"] {
        assert_eq!(
            t.req("GET", &format!("/assets/{asset}/{kind}"), None)
                .await
                .0,
            StatusCode::OK
        );
        assert_eq!(
            request(
                &t.app,
                "GET",
                &format!("/assets/{asset}/{kind}"),
                Some(&read_token),
                None
            )
            .await
            .0,
            StatusCode::FORBIDDEN
        );
        assert_eq!(
            request(
                &t.app,
                "POST",
                "/media-tickets",
                Some(&read_token),
                Some(json!({"asset_id":asset,"kind":kind}))
            )
            .await
            .0,
            StatusCode::FORBIDDEN
        );
    }
    assert_eq!(
        request(&t.app, "GET", old_url, None, None).await.0,
        StatusCode::FORBIDDEN
    );
    let ticket = t
        .req(
            "POST",
            "/media-tickets",
            Some(json!({"asset_id":asset,"kind":"preview"})),
        )
        .await
        .1;
    let owner_url = ticket["url"]
        .as_str()
        .unwrap()
        .strip_prefix("/api/v1")
        .unwrap();
    assert_eq!(
        request(&t.app, "GET", owner_url, None, None).await.0,
        StatusCode::OK
    );
    for kind in ["original", "playback"] {
        assert_eq!(
            t.req("GET", &format!("/assets/{asset}/{kind}"), None)
                .await
                .0,
            StatusCode::NOT_FOUND
        );
        assert_eq!(
            t.req(
                "POST",
                "/media-tickets",
                Some(json!({"asset_id":asset,"kind":kind}))
            )
            .await
            .0,
            StatusCode::NOT_FOUND
        );
    }
    let resource = t
        .req("GET", &format!("/assets/{asset}/resources"), None)
        .await
        .1[0]["id"]
        .as_str()
        .unwrap()
        .to_owned();
    assert_eq!(
        t.req("GET", &format!("/resources/{resource}"), None)
            .await
            .0,
        StatusCode::NOT_FOUND
    );
    t.req("POST","/users",Some(json!({"name":"Other","email":"trash-other@example.test","password":"different-password"}))).await;
    let other = request(
        &t.app,
        "POST",
        "/auth/login",
        None,
        Some(json!({"email":"trash-other@example.test","password":"different-password"})),
    )
    .await
    .1;
    assert_eq!(
        request(
            &t.app,
            "GET",
            &format!("/assets/{asset}/thumbnail"),
            Some(other["token"].as_str().unwrap()),
            None
        )
        .await
        .0,
        StatusCode::NOT_FOUND
    );
    sqlx::query("UPDATE assets SET deleted_at=? WHERE id=?")
        .bind(photos::now() - 31 * 86400)
        .bind(&asset)
        .execute(&t.app.db)
        .await
        .unwrap();
    assert_eq!(
        t.req("GET", &format!("/assets/{asset}/thumbnail"), None)
            .await
            .0,
        StatusCode::OK
    );
    photos::media::retention(&t.app).await.unwrap();
    assert_eq!(
        request(&t.app, "GET", owner_url, None, None).await.0,
        StatusCode::NOT_FOUND
    );
    assert_eq!(
        t.req("POST", &format!("/assets/{asset}/restore"), None)
            .await
            .0,
        StatusCode::CONFLICT
    );
}

#[tokio::test]
async fn shared_bytes_survive_retention_of_one_asset() {
    let t = Test::new().await;
    let a = t.store(b"same bytes").await;
    let b = t.store(b"same bytes").await;
    let paths: Vec<String> =
        sqlx::query_scalar("SELECT path FROM resources WHERE asset_id IN (?,?)")
            .bind(&a)
            .bind(&b)
            .fetch_all(&t.app.db)
            .await
            .unwrap();
    assert_eq!(paths[0], paths[1]);
    sqlx::query("UPDATE assets SET deleted_at=? WHERE id=?")
        .bind(photos::now() - 31 * 86400)
        .bind(&a)
        .execute(&t.app.db)
        .await
        .unwrap();
    photos::media::retention(&t.app).await.unwrap();
    assert!(std::path::Path::new(&paths[0]).is_file());
    assert_eq!(
        t.req("GET", &format!("/assets/{b}/original"), None).await.0,
        StatusCode::OK
    );
}
#[tokio::test]
async fn media_tickets_honor_token_revocation() {
    let t = Test::new().await;
    let aid = t.store(b"original").await;
    let ticket = t
        .req(
            "POST",
            "/media-tickets",
            Some(json!({"asset_id":aid,"kind":"original"})),
        )
        .await;
    assert_eq!(ticket.0, StatusCode::OK);
    let url = ticket.1["url"]
        .as_str()
        .unwrap()
        .strip_prefix("/api/v1")
        .unwrap();
    assert_eq!(
        request(&t.app, "GET", url, None, None).await.0,
        StatusCode::OK
    );
    t.req("POST", "/auth/logout", None).await;
    assert_eq!(
        request(&t.app, "GET", url, None, None).await.0,
        StatusCode::NOT_FOUND
    );
}
#[tokio::test]
async fn reviewed_import_pair_becomes_one_complete_live_asset() {
    let t = Test::new().await;
    let source = t._temp.path().join("source");
    tokio::fs::create_dir_all(&source).await.unwrap();
    tokio::fs::write(source.join("still.heic"), b"still")
        .await
        .unwrap();
    tokio::fs::write(source.join("motion.mov"), b"motion")
        .await
        .unwrap();
    let inventory = importer::inspect(&t.app, &source).await.unwrap();
    let import = inventory["id"].as_str().unwrap();
    importer::pair(&t.app, import, "still.heic", "motion.mov")
        .await
        .unwrap();
    importer::adopt(&t.app, import, &t.library, false)
        .await
        .unwrap();
    let list = t.req("GET", "/assets", None).await.1;
    assert_eq!(list["items"].as_array().unwrap().len(), 1);
    assert_eq!(list["items"][0]["media_type"], "live");
    assert_eq!(list["items"][0]["version"], 1);
}
#[tokio::test]
async fn device_retry_is_idempotent_and_tombstone_suppresses_upload() {
    let t = Test::new().await;
    let payload = json!({"library_id":t.library,"name":"phone.jpg","media_type":"photo","device_id":"phone-1","local_id":"local-1","fingerprint":"edit-1",
        "resources":[{"name":"phone.jpg","role":"still","mime":"image/jpeg","size":5,"sha256":auth::hash("photo")}]});
    let first = t.req("POST", "/assets", Some(payload.clone())).await.1;
    let second = t.req("POST", "/assets", Some(payload.clone())).await.1;
    assert_eq!(first["id"], second["id"]);
    t.req(
        "DELETE",
        &format!("/assets/{}", first["id"].as_str().unwrap()),
        None,
    )
    .await;
    assert_eq!(
        t.req("POST", "/assets", Some(payload)).await.0,
        StatusCode::CONFLICT
    );
    let state=t.req("POST","/device-items/reconcile",Some(json!({"library_id":t.library,"device_id":"phone-1","items":[{"local_id":"local-1","fingerprint":"edit-2"}]}))).await.1;
    assert_eq!(state["items"][0]["state"], "deleted");
}
#[tokio::test]
async fn upload_replays_from_committed_offset_after_uncommitted_tail() {
    use tokio::io::AsyncWriteExt;
    let t = Test::new().await;
    let draft = t.draft(b"hello world").await;
    let uid = draft["uploads"][0]["id"].as_str().unwrap();
    let rid = draft["uploads"][0]["resource_id"].as_str().unwrap();
    let aid = draft["id"].as_str().unwrap();
    chunk(&t.app, &t.token, uid, 0, b"hello ").await;
    let path = t
        .app
        .resource_path(&t.library, aid, 1, rid)
        .with_extension("partial");
    let mut file = tokio::fs::OpenOptions::new()
        .append(true)
        .open(&path)
        .await
        .unwrap();
    file.write_all(b"uncommitted-crash-tail").await.unwrap();
    drop(file);
    assert_eq!(
        chunk(&t.app, &t.token, uid, 6, b"world").await.0,
        StatusCode::OK
    );
    assert_eq!(
        t.req("POST", &format!("/uploads/{uid}/complete"), None)
            .await
            .0,
        StatusCode::OK
    );
}
#[tokio::test]
async fn import_recovers_after_rename_before_catalog_commit() {
    let t = Test::new().await;
    let source = t._temp.path().join("source");
    tokio::fs::create_dir_all(&source).await.unwrap();
    tokio::fs::write(source.join("photo.jpg"), b"recover-me")
        .await
        .unwrap();
    let inventory = importer::inspect(&t.app, &source).await.unwrap();
    let import = inventory["id"].as_str().unwrap();
    importer::stage(&t.app, import, &t._temp.path().join("safety"))
        .await
        .unwrap();
    let rid: String = sqlx::query_scalar("SELECT id FROM import_files WHERE import_id=?")
        .bind(import)
        .fetch_one(&t.app.db)
        .await
        .unwrap();
    let aid = photos::id();
    let destination = t.app.resource_path(&t.library, &aid, 1, &rid);
    tokio::fs::create_dir_all(destination.parent().unwrap())
        .await
        .unwrap();
    sqlx::query("UPDATE import_files SET destination=?,asset_id=?,state='adopting' WHERE id=?")
        .bind(destination.to_string_lossy().as_ref())
        .bind(&aid)
        .bind(rid)
        .execute(&t.app.db)
        .await
        .unwrap();
    tokio::fs::rename(source.join("photo.jpg"), &destination)
        .await
        .unwrap();
    importer::adopt(&t.app, import, &t.library, true)
        .await
        .unwrap();
    assert_eq!(
        importer::verify(&t.app, import).await.unwrap()["verified"],
        true
    );
    assert_eq!(
        t.req("GET", &format!("/assets/{aid}"), None).await.1["version"],
        1
    );
}
#[tokio::test]
async fn new_rendition_does_not_replace_good_current_until_verified() {
    let t = Test::new().await;
    let aid = t.store(b"original").await;
    let result=t.req("POST",&format!("/assets/{aid}/versions"),Some(json!({"resources":[
        {"name":"edit.jpg","role":"still","mime":"image/jpeg","size":4,"sha256":auth::hash("edit")}
    ]}))).await;
    assert_eq!(result.0, StatusCode::OK);
    assert_eq!(
        t.req("GET", &format!("/assets/{aid}"), None).await.1["version"],
        1
    );
    let uid = result.1["uploads"][0]["id"].as_str().unwrap();
    chunk(&t.app, &t.token, uid, 0, b"edit").await;
    t.req("POST", &format!("/uploads/{uid}/complete"), None)
        .await;
    assert_eq!(
        t.req(
            "POST",
            &format!("/assets/{aid}/finalize"),
            Some(json!({"version":2}))
        )
        .await
        .0,
        StatusCode::OK
    );
    assert_eq!(
        t.req("GET", &format!("/assets/{aid}"), None).await.1["version"],
        2
    );
    assert_eq!(
        t.req("GET", &format!("/assets/{aid}/versions"), None)
            .await
            .1
            .as_array()
            .unwrap()
            .len(),
        2
    );
}
#[tokio::test]
async fn pending_writes_share_a_filesystem_budget() {
    let t = Test::new().await;
    let available = fs2::available_space(&t.app.config.originals).unwrap();
    let budget = available / 4 * 3;
    let reservation = t
        .app
        .reserve_space(&t.app.config.originals, budget)
        .unwrap();
    assert!(t.app.reserve_space(&t.app.config.cache, budget).is_err());
    drop(reservation);
    assert!(t.app.reserve_space(&t.app.config.cache, budget).is_ok());
}
#[tokio::test]
async fn full_cli_backup_restores_verified_originals_to_new_paths() {
    let t = Test::new().await;
    let aid = t.store(b"precious original").await;
    let backup = t._temp.path().join("backup");
    let output = std::process::Command::new(env!("CARGO_BIN_EXE_photos"))
        .env("PHOTOS_DATABASE_URL", &t.app.config.database_url)
        .env("PHOTOS_DATABASE_SCHEMA", &t.app.config.database_schema)
        .args([
            "--data",
            t.app.config.data.to_str().unwrap(),
            "--originals",
            t.app.config.originals.to_str().unwrap(),
            "--cache",
            t.app.config.cache.to_str().unwrap(),
            "--reserve-bytes",
            "0",
            "backup",
            backup.to_str().unwrap(),
            "--include-originals",
        ])
        .output()
        .unwrap();
    assert!(
        output.status.success(),
        "{}",
        String::from_utf8_lossy(&output.stderr)
    );
    assert_eq!(
        tokio::fs::read_to_string(backup.join("COMPLETE"))
            .await
            .unwrap(),
        "full"
    );
    let restored_state = t._temp.path().join("restored-state");
    let restored_originals = t._temp.path().join("restored-originals");
    let mut config = (*t.app.config).clone();
    config.data = restored_state;
    config.originals = restored_originals;
    config.cache = t._temp.path().join("restored-cache");
    config.require_marker = false;
    config.database_schema = format!("restore_{}", photos::id().replace('-', ""));
    let restored = App::open(config).await.unwrap();
    photos::backup::restore(&restored, &backup).await.unwrap();
    let path: String = sqlx::query_scalar("SELECT path FROM resources WHERE asset_id=?")
        .bind(aid)
        .fetch_one(&restored.db)
        .await
        .unwrap();
    assert_eq!(tokio::fs::read(path).await.unwrap(), b"precious original");
}

#[tokio::test]
async fn snapshot_restore_preserves_pending_library_deletion_without_touching_original_library() {
    let t = Test::new().await;
    let asset = t.store(b"library-operation-snapshot").await;
    t.req(
        "POST",
        &format!("/libraries/{}/deletion", t.library),
        Some(json!({"mode":"delete"})),
    )
    .await;
    let snapshot = t._temp.path().join("pending-library-snapshot");
    photos::backup::create(&t.app, &snapshot, true)
        .await
        .unwrap();
    let mut config = (*t.app.config).clone();
    config.database_schema = format!("restore_{}", photos::id().replace('-', ""));
    config.data = t._temp.path().join("restored-state");
    config.originals = t._temp.path().join("restored-originals");
    config.cache = t._temp.path().join("restored-cache");
    let restored = App::open(config).await.unwrap();
    photos::backup::restore(&restored, &snapshot).await.unwrap();
    for _ in 0..3 {
        photos::libraries::tick(&restored).await.unwrap();
    }
    let state: Option<i64> = sqlx::query_scalar("SELECT deleted_at FROM assets WHERE id=?")
        .bind(&asset)
        .fetch_one(&restored.db)
        .await
        .unwrap();
    assert!(state.is_some());
    let original: Option<i64> = sqlx::query_scalar("SELECT deleted_at FROM assets WHERE id=?")
        .bind(&asset)
        .fetch_one(&t.app.db)
        .await
        .unwrap();
    assert!(original.is_none());
    assert_eq!(
        request(
            &restored,
            "POST",
            &format!("/libraries/{}/deletion/cancel", t.library),
            Some(&t.token),
            None
        )
        .await
        .0,
        StatusCode::OK
    );
    for _ in 0..3 {
        photos::libraries::tick(&restored).await.unwrap();
    }
    let path: String = sqlx::query_scalar("SELECT path FROM resources WHERE asset_id=?")
        .bind(&asset)
        .fetch_one(&restored.db)
        .await
        .unwrap();
    assert!(std::path::Path::new(&path).starts_with(&restored.config.originals));
    assert_eq!(
        tokio::fs::read(path).await.unwrap(),
        b"library-operation-snapshot"
    );
}

#[tokio::test]
async fn indexed_backup_restores_complete_trees_trash_journals_and_new_root_identity() {
    let t = Test::new().await;
    let managed = t.store(b"managed safety copy").await;
    let (root, source) = external_source(&t).await;
    tokio::fs::create_dir_all(root.join("empty/kept"))
        .await
        .unwrap();
    tokio::fs::write(root.join("unindexed.xmp"), b"sidecar preservation")
        .await
        .unwrap();
    let run = source_run(&t, &source).await;
    t.req("POST", &format!("/ingests/{run}/start"), None).await;
    drain_sources(&t).await;
    let asset: String =
        sqlx::query_scalar("SELECT id FROM assets WHERE source_id=? AND name='one.jpg'")
            .bind(&source)
            .fetch_one(&t.app.db)
            .await
            .unwrap();
    assert_eq!(
        t.req("DELETE", &format!("/assets/{asset}"), None).await.0,
        StatusCode::NO_CONTENT
    );
    let old_trash: String = sqlx::query_scalar("SELECT path FROM resources WHERE asset_id=?")
        .bind(&asset)
        .fetch_one(&t.app.db)
        .await
        .unwrap();
    let snapshot = t._temp.path().join("indexed-snapshot");
    photos::backup::create(&t.app, &snapshot, true)
        .await
        .unwrap();
    let manifest: Value = serde_json::from_slice(
        &tokio::fs::read(snapshot.join("manifest.json"))
            .await
            .unwrap(),
    )
    .unwrap();
    assert_eq!(manifest["format"], "photos-postgres-v2");
    assert_eq!(manifest["sources"][0]["id"], source);
    let destination = t._temp.path().join("restored-external");
    tokio::fs::create_dir(&destination).await.unwrap();
    let destination = destination.canonicalize().unwrap();
    let mut config = (*t.app.config).clone();
    config.data = t._temp.path().join("restored-state");
    config.originals = t._temp.path().join("restored-originals");
    config.cache = t._temp.path().join("restored-cache");
    config.ingest_roots = vec![destination.clone()];
    config.database_schema = format!("restored_{}", photos::id().replace('-', ""));
    let app = App::open(config).await.unwrap();
    assert!(
        photos::backup::restore(&app, &snapshot).await.is_err(),
        "Never guess indexed destinations"
    );
    assert_eq!(std::fs::read_dir(&destination).unwrap().count(), 0);
    let mappings = std::collections::BTreeMap::from([(source.clone(), destination.clone())]);
    photos::backup::restore_with_sources(&app, &snapshot, &mappings)
        .await
        .unwrap();
    assert_eq!(
        photos::sources::source_ready(&app, &source).await.unwrap(),
        destination
    );
    assert_eq!(
        tokio::fs::read(destination.join("unindexed.xmp"))
            .await
            .unwrap(),
        b"sidecar preservation"
    );
    assert!(destination.join("empty/kept").is_dir());
    let moved: String = sqlx::query_scalar("SELECT path FROM resources WHERE asset_id=?")
        .bind(&asset)
        .fetch_one(&app.db)
        .await
        .unwrap();
    assert!(std::path::Path::new(&moved).starts_with(&destination));
    assert_eq!(tokio::fs::read(&moved).await.unwrap(), b"external-one");
    let managed_path: String = sqlx::query_scalar("SELECT path FROM resources WHERE asset_id=?")
        .bind(managed)
        .fetch_one(&app.db)
        .await
        .unwrap();
    assert_eq!(
        tokio::fs::read(managed_path).await.unwrap(),
        b"managed safety copy"
    );
    tokio::fs::write(destination.join("one.jpg"), b"collision")
        .await
        .unwrap();
    assert_eq!(
        request(
            &app,
            "POST",
            &format!("/assets/{asset}/restore"),
            Some(&t.token),
            None
        )
        .await
        .0,
        StatusCode::CONFLICT
    );
    tokio::fs::remove_file(destination.join("one.jpg"))
        .await
        .unwrap();
    assert_eq!(
        request(
            &app,
            "POST",
            &format!("/assets/{asset}/restore"),
            Some(&t.token),
            None
        )
        .await
        .0,
        StatusCode::NO_CONTENT
    );
    assert_eq!(
        tokio::fs::read(destination.join("one.jpg")).await.unwrap(),
        b"external-one"
    );
    assert_eq!(
        tokio::fs::read(old_trash).await.unwrap(),
        b"external-one",
        "Restore must never modify the original source tree"
    );
    let journals = sqlx::query("SELECT from_path,to_path FROM source_moves")
        .fetch_all(&app.db)
        .await
        .unwrap();
    for row in journals {
        for field in ["from_path", "to_path"] {
            assert!(std::path::Path::new(row.get::<&str, _>(field)).starts_with(&destination));
        }
    }
    let after = photos::ops::report(&app).await.unwrap();
    assert!(
        after["last_full_snapshot_at"].is_null(),
        "A restored snapshot is not proof of a new independent backup"
    );
}

#[tokio::test]
async fn indexed_snapshots_refuse_symlinks_pending_moves_overlap_and_corruption() {
    let t = Test::new().await;
    let (root, source) = external_source(&t).await;
    let run = source_run(&t, &source).await;
    t.req("POST", &format!("/ingests/{run}/start"), None).await;
    drain_sources(&t).await;
    assert!(
        photos::backup::create(&t.app, &root.join("unsafe-backup"), true)
            .await
            .is_err()
    );
    assert!(!root.join("unsafe-backup").exists());
    #[cfg(unix)]
    {
        std::os::unix::fs::symlink(root.join("one.jpg"), root.join("alias")).unwrap();
        assert!(
            photos::backup::create(&t.app, &t._temp.path().join("symlink-backup"), true)
                .await
                .is_err()
        );
        tokio::fs::remove_file(root.join("alias")).await.unwrap();
    }
    let asset: String = sqlx::query_scalar("SELECT id FROM assets WHERE source_id=? LIMIT 1")
        .bind(&source)
        .fetch_one(&t.app.db)
        .await
        .unwrap();
    sqlx::query("INSERT INTO source_operations(id,asset_id,operation,state,created_at) VALUES('unfinished',?,'trash','pending',0)")
        .bind(asset).execute(&t.app.db).await.unwrap();
    assert!(
        photos::backup::create(&t.app, &t._temp.path().join("pending-backup"), true)
            .await
            .is_err()
    );
    sqlx::query("DELETE FROM source_operations WHERE id='unfinished'")
        .execute(&t.app.db)
        .await
        .unwrap();
    let snapshot = t._temp.path().join("safe-snapshot");
    photos::backup::create(&t.app, &snapshot, true)
        .await
        .unwrap();
    tokio::fs::write(
        snapshot.join("sources").join(&source).join("one.jpg"),
        b"corrupt",
    )
    .await
    .unwrap();
    let new_root = t._temp.path().join("new-source");
    tokio::fs::create_dir(&new_root).await.unwrap();
    let new_root = new_root.canonicalize().unwrap();
    let mut config = (*t.app.config).clone();
    config.data = t._temp.path().join("new-state");
    config.cache = t._temp.path().join("new-cache");
    config.originals = t._temp.path().join("new-originals");
    config.ingest_roots = vec![new_root.clone()];
    config.database_schema = format!("empty_{}", photos::id().replace('-', ""));
    let app = App::open(config).await.unwrap();
    let mappings = std::collections::BTreeMap::from([(source, new_root.clone())]);
    assert!(
        photos::backup::restore_with_sources(&app, &snapshot, &mappings)
            .await
            .is_err()
    );
    assert_eq!(std::fs::read_dir(new_root).unwrap().count(), 0);
    assert_eq!(
        sqlx::query_scalar::<i64>("SELECT count(*) FROM users")
            .fetch_one(&app.db)
            .await
            .unwrap(),
        0
    );
}

#[tokio::test]
async fn offline_source_identity_recovery_requires_matching_bytes_and_explicit_execution() {
    let t = Test::new().await;
    let (root, source) = external_source(&t).await;
    let run = source_run(&t, &source).await;
    t.req("POST", &format!("/ingests/{run}/start"), None).await;
    drain_sources(&t).await;
    sqlx::query("UPDATE library_sources SET inode=-1 WHERE id=?")
        .bind(&source)
        .execute(&t.app.db)
        .await
        .unwrap();
    assert!(photos::sources::source_ready(&t.app, &source)
        .await
        .is_err());
    let preview = photos::sources::rebind_identity(&t.app, &source, false)
        .await
        .unwrap();
    assert_eq!(preview["verified_resources"], 2);
    assert!(
        photos::sources::source_ready(&t.app, &source)
            .await
            .is_err(),
        "Dry run never updates identity"
    );
    photos::sources::rebind_identity(&t.app, &source, true)
        .await
        .unwrap();
    assert_eq!(
        photos::sources::source_ready(&t.app, &source)
            .await
            .unwrap(),
        root
    );
    sqlx::query("UPDATE library_sources SET inode=-1 WHERE id=?")
        .bind(&source)
        .execute(&t.app.db)
        .await
        .unwrap();
    tokio::fs::write(root.join("one.jpg"), b"wrong source")
        .await
        .unwrap();
    assert!(photos::sources::rebind_identity(&t.app, &source, true)
        .await
        .is_err());
    assert!(photos::sources::source_ready(&t.app, &source)
        .await
        .is_err());
}

#[tokio::test]
async fn login_throttle_persists_and_operator_reset_revokes_credentials() {
    let t = Test::new().await;
    for _ in 0..8 {
        assert_eq!(
            t.req(
                "POST",
                "/auth/login",
                Some(json!({"email":" OWNER@example.test ","password":"incorrect-password"}))
            )
            .await
            .0,
            StatusCode::UNAUTHORIZED
        );
    }
    assert_eq!(
        t.req(
            "POST",
            "/auth/login",
            Some(json!({"email":"owner@example.test","password":"correct-horse-battery"}))
        )
        .await
        .0,
        StatusCode::TOO_MANY_REQUESTS
    );
    assert_eq!(
        sqlx::query_scalar::<i64>("SELECT attempts FROM auth_limits WHERE key=?")
            .bind(format!("account:{}", auth::hash("owner@example.test")))
            .fetch_one(&t.app.db)
            .await
            .unwrap(),
        8
    );
    auth::reset_password(&t.app, "owner@example.test", "new-password-for-recovery")
        .await
        .unwrap();
    assert_eq!(t.req("GET", "/me", None).await.0, StatusCode::UNAUTHORIZED);
    assert_eq!(
        t.req(
            "POST",
            "/auth/login",
            Some(json!({"email":"owner@example.test","password":"new-password-for-recovery"}))
        )
        .await
        .0,
        StatusCode::OK
    );
    // Unknown accounts receive the same bounded attempt policy.
    for _ in 0..8 {
        assert_eq!(
            t.req(
                "POST",
                "/auth/login",
                Some(json!({"email":"missing@example.test","password":"incorrect-password"}))
            )
            .await
            .0,
            StatusCode::UNAUTHORIZED
        );
    }
    assert_eq!(
        t.req(
            "POST",
            "/auth/login",
            Some(json!({"email":"missing@example.test","password":"incorrect-password"}))
        )
        .await
        .0,
        StatusCode::TOO_MANY_REQUESTS
    );
}

#[tokio::test]
async fn readiness_is_minimal_and_ops_requires_an_administrator_account() {
    let t = Test::new().await;
    let ready = request(&t.app, "GET", "/ready", None, None).await;
    assert_eq!(ready.0, StatusCode::OK);
    assert_eq!(ready.1, json!({"status":"ready"}));
    assert_eq!(
        request(&t.app, "GET", "/ops", None, None).await.0,
        StatusCode::UNAUTHORIZED
    );
    let token = t
        .req(
            "POST",
            "/tokens",
            Some(json!({"library_id":t.library,"name":"read-only"})),
        )
        .await
        .1["token"]
        .as_str()
        .unwrap()
        .to_owned();
    assert_eq!(
        request(&t.app, "GET", "/ops", Some(&token), None).await.0,
        StatusCode::FORBIDDEN
    );
    let report = t.req("GET", "/ops", None).await;
    assert_eq!(report.0, StatusCode::OK);
    assert_eq!(report.1["independent_backup_verified"], false);
    assert!(report.1["last_full_snapshot_at"].is_null());
    let user: String = sqlx::query_scalar("SELECT owner_id FROM libraries WHERE id=?")
        .bind(&t.library)
        .fetch_one(&t.app.db)
        .await
        .unwrap();
    let monitor = auth::issue(&t.app, &user, "monitor", &["ops".into()], None, None, 3600)
        .await
        .unwrap()["token"]
        .as_str()
        .unwrap()
        .to_owned();
    assert_eq!(
        request(&t.app, "GET", "/ops", Some(&monitor), None).await.0,
        StatusCode::OK
    );
    assert_eq!(
        request(&t.app, "GET", "/assets", Some(&monitor), None)
            .await
            .0,
        StatusCode::FORBIDDEN
    );
    tokio::fs::rename(
        &t.app.config.originals,
        t._temp.path().join("offline-originals"),
    )
    .await
    .unwrap();
    assert_eq!(
        request(&t.app, "GET", "/ready", None, None).await.0,
        StatusCode::SERVICE_UNAVAILABLE
    );
    assert_eq!(t.req("GET", "/ops", None).await.1["ok"], false);
}
#[tokio::test]
async fn display_only_tokens_cannot_leak_original_video_through_playback() {
    let t = Test::new().await;
    let draft=t.req("POST","/assets",Some(json!({"library_id":t.library,"name":"video.mp4","media_type":"video",
        "resources":[{"name":"video.mp4","role":"video","mime":"video/mp4","size":5,"sha256":auth::hash("video")}]}))).await.1;
    let aid = draft["id"].as_str().unwrap();
    let upload = draft["uploads"][0]["id"].as_str().unwrap();
    chunk(&t.app, &t.token, upload, 0, b"video").await;
    t.req("POST", &format!("/uploads/{upload}/complete"), None)
        .await;
    t.req(
        "POST",
        &format!("/assets/{aid}/finalize"),
        Some(json!({"version":1})),
    )
    .await;
    let token = t
        .req(
            "POST",
            "/tokens",
            Some(json!({"library_id":t.library,"name":"Display"})),
        )
        .await
        .1["token"]
        .as_str()
        .unwrap()
        .to_owned();
    assert_eq!(
        request(
            &t.app,
            "GET",
            &format!("/assets/{aid}/playback"),
            Some(&token),
            None
        )
        .await
        .0,
        StatusCode::FORBIDDEN
    );
    let derivative = t.app.config.cache.join("derivative.mp4");
    tokio::fs::write(&derivative, b"display-sized")
        .await
        .unwrap();
    sqlx::query("INSERT INTO previews VALUES(?,1,'playback',?,'video/mp4',13)")
        .bind(aid)
        .bind(derivative.to_string_lossy().as_ref())
        .execute(&t.app.db)
        .await
        .unwrap();
    assert_eq!(
        request(
            &t.app,
            "GET",
            &format!("/assets/{aid}/playback"),
            Some(&token),
            None
        )
        .await
        .0,
        StatusCode::OK
    );
}

#[tokio::test]
async fn bulk_album_lifecycle_and_archive_are_non_destructive() {
    let t = Test::new().await;
    let a = t.store(b"one").await;
    let b = t.store(b"two").await;
    let album = t
        .req(
            "POST",
            "/albums",
            Some(json!({"library_id":t.library,"name":"Trip","description":"Test collection"})),
        )
        .await
        .1["id"]
        .as_str()
        .unwrap()
        .to_owned();
    let result=t.req("POST","/assets/bulk",Some(json!({"selection":{"filter":{"library_id":t.library,"unassigned":true}},"action":"add_to_album","album_id":album}))).await;
    assert_eq!(result.0, StatusCode::OK, "{}", result.1);
    assert_eq!(result.1["selected"], 2);
    let albums = t.req("GET", "/albums", None).await.1;
    assert_eq!(albums[0]["count"], 2);
    assert!(albums[0]["cover_asset_id"].is_string());
    assert_eq!(
        t.req("GET", "/assets?unassigned=true", None).await.1["items"],
        json!([])
    );
    assert_eq!(
        t.req(
            "PATCH",
            &format!("/albums/{album}"),
            Some(json!({"name":"Renamed","cover_asset_id":a,"sort_order":"oldest"}))
        )
        .await
        .0,
        StatusCode::NO_CONTENT
    );
    assert_eq!(
        t.req(
            "POST",
            "/assets/bulk",
            Some(json!({"selection":{"ids":[a]},"action":"archive"}))
        )
        .await
        .0,
        StatusCode::OK
    );
    assert_eq!(
        t.req("GET", "/assets", None).await.1["items"]
            .as_array()
            .unwrap()
            .len(),
        1
    );
    assert_eq!(
        t.req(
            "GET",
            &format!("/assets?album_id={album}&include_archived=true"),
            None
        )
        .await
        .1["items"]
            .as_array()
            .unwrap()
            .len(),
        2
    );
    assert_eq!(
        t.req("DELETE", &format!("/albums/{album}"), None).await.0,
        StatusCode::NO_CONTENT
    );
    assert_eq!(
        t.req("GET", &format!("/assets/{b}/original"), None).await.0,
        StatusCode::OK
    );
    assert_eq!(
        t.req("GET", "/assets?archived=true&unassigned=true", None)
            .await
            .1["items"]
            .as_array()
            .unwrap()
            .len(),
        1
    );
}
#[tokio::test]
async fn album_and_slideshow_archive_filter_is_explicit_and_scoped() {
    let t = Test::new().await;
    let active = t.store(b"active-frame").await;
    let archived = t.store(b"archived-frame").await;
    let outside = t.store(b"outside-frame").await;
    let album = t
        .req(
            "POST",
            "/albums",
            Some(json!({"library_id":t.library,"name":"Clock"})),
        )
        .await
        .1["id"]
        .as_str()
        .unwrap()
        .to_owned();
    for asset in [&active, &archived] {
        t.req("POST", &format!("/albums/{album}/assets/{asset}"), None)
            .await;
    }
    t.req(
        "POST",
        "/assets/bulk",
        Some(json!({"selection":{"ids":[archived,outside]},"action":"archive"})),
    )
    .await;
    let token = t
        .req(
            "POST",
            "/tokens",
            Some(json!({"name":"Clock","library_id":t.library,"album_id":album})),
        )
        .await
        .1["token"]
        .as_str()
        .unwrap()
        .to_owned();
    for path in ["/assets", "/assets/random"] {
        // Explicit album requests and implicit album-token scope behave identically.
        for scoped in [false, true] {
            let query = if scoped {
                format!("{path}?limit=200")
            } else {
                format!("{path}?album_id={album}&limit=200")
            };
            let auth = if scoped { &token } else { &t.token };
            for flag in ["", "&include_archived=false"] {
                let result =
                    request(&t.app, "GET", &format!("{query}{flag}"), Some(auth), None).await;
                assert_eq!(result.0, StatusCode::OK, "{}", result.1);
                assert_eq!(result.1["items"].as_array().unwrap().len(), 1);
                assert_eq!(result.1["items"][0]["id"], active);
            }
            let all = request(
                &t.app,
                "GET",
                &format!("{query}&include_archived=true"),
                Some(auth),
                None,
            )
            .await
            .1;
            assert_eq!(all["items"].as_array().unwrap().len(), 2);
            assert!(!all["items"]
                .as_array()
                .unwrap()
                .iter()
                .any(|a| a["id"] == outside));
            let only = request(
                &t.app,
                "GET",
                &format!("{query}&archived=true&include_archived=true"),
                Some(auth),
                None,
            )
            .await
            .1;
            assert_eq!(only["items"].as_array().unwrap().len(), 1);
            assert_eq!(only["items"][0]["id"], archived);
        }
    }
    for (flag, count) in [
        ("", 1),
        ("&include_archived=true", 2),
        ("&archived=true", 1),
    ] {
        let result = request(
            &t.app,
            "GET",
            &format!("/timeline/buckets?album_id={album}{flag}"),
            Some(&token),
            None,
        )
        .await
        .1;
        assert_eq!(result["total"], count);
    }
    // Pagination carries the same explicit inclusion flag, without changing the album scope.
    let first = request(
        &t.app,
        "GET",
        "/assets?include_archived=true&limit=1",
        Some(&token),
        None,
    )
    .await
    .1;
    let cursor = first["next_cursor"].as_str().unwrap();
    let cursor: String = url::form_urlencoded::byte_serialize(cursor.as_bytes()).collect();
    let second = request(
        &t.app,
        "GET",
        &format!("/assets?include_archived=true&limit=1&cursor={cursor}"),
        Some(&token),
        None,
    )
    .await
    .1;
    assert_eq!(second["items"].as_array().unwrap().len(), 1);
    assert_ne!(first["items"][0]["id"], second["items"][0]["id"]);
    assert!(second["next_cursor"].is_null());
    // Full-filter actions use the same default and opt-in as listings/counts.
    let result = t
        .req(
            "POST",
            "/assets/bulk",
            Some(json!({"selection":{"filter":{"album_id":album}},"action":"favorite"})),
        )
        .await;
    assert_eq!(result.1["selected"], 1);
    assert_eq!(
        t.req("GET", &format!("/assets/{archived}"), None).await.1["favorite"],
        false
    );
    let result = t.req("POST","/assets/bulk",Some(json!({"selection":{"filter":{"album_id":album,"include_archived":true}},"action":"favorite"}))).await;
    assert_eq!(result.1["selected"], 2);
    assert_eq!(
        t.req("GET", &format!("/assets/{archived}"), None).await.1["favorite"],
        true
    );
    assert_eq!(
        t.req("GET", "/assets?favorite=true", None).await.1["items"]
            .as_array()
            .unwrap()
            .len(),
        1
    );
    // Explicit-ID lookup is unchanged; archive is an organization filter, not authorization.
    assert_eq!(
        request(
            &t.app,
            "GET",
            &format!("/assets/{archived}"),
            Some(&token),
            None
        )
        .await
        .0,
        StatusCode::OK
    );
}

#[tokio::test]
async fn geo_queries_cross_date_line_and_respect_album_scope() {
    let t = Test::new().await;
    let east = t.store(b"east").await;
    let west = t.store(b"west").await;
    let far = t.store(b"far").await;
    for (asset, lat, lon) in [(&east, 0., 179.9), (&west, 0., -179.9), (&far, 0., 0.)] {
        let result = t
            .req(
                "PATCH",
                &format!("/assets/{asset}"),
                Some(json!({"latitude":lat,"longitude":lon})),
            )
            .await;
        assert_eq!(result.0, StatusCode::NO_CONTENT, "{}", result.1);
    }
    let query = format!(
        "/geo/nearby?library_id={}&latitude=0&longitude=179.9&radius_m=30000",
        t.library
    );
    let nearby = t.req("GET", &query, None).await;
    assert_eq!(nearby.0, StatusCode::OK, "{}", nearby.1);
    assert_eq!(nearby.1["items"].as_array().unwrap().len(), 2);
    let clusters = t
        .req(
            "GET",
            &format!(
                "/geo/clusters?library_id={}&west=170&east=-170&south=-10&north=10&zoom=3",
                t.library
            ),
            None,
        )
        .await;
    assert_eq!(clusters.0, StatusCode::OK, "{}", clusters.1);
    assert_eq!(
        clusters.1["clusters"]
            .as_array()
            .unwrap()
            .iter()
            .map(|r| r["count"].as_i64().unwrap())
            .sum::<i64>(),
        2
    );
    let album = t
        .req(
            "POST",
            "/albums",
            Some(json!({"library_id":t.library,"name":"Map clock"})),
        )
        .await
        .1["id"]
        .as_str()
        .unwrap()
        .to_owned();
    t.req("POST", &format!("/albums/{album}/assets/{east}"), None)
        .await;
    let token = t
        .req(
            "POST",
            "/tokens",
            Some(json!({"name":"Map token","library_id":t.library,"album_id":album})),
        )
        .await
        .1["token"]
        .as_str()
        .unwrap()
        .to_owned();
    let scoped = request(&t.app, "GET", &query, Some(&token), None).await;
    assert_eq!(scoped.1["items"].as_array().unwrap().len(), 1);
    assert_eq!(
        t.req(
            "PATCH",
            &format!("/assets/{east}"),
            Some(json!({"latitude":91.0,"longitude":0}))
        )
        .await
        .0,
        StatusCode::BAD_REQUEST
    );
    t.req(
        "PATCH",
        &format!("/assets/{east}"),
        Some(json!({"clear_location":true})),
    )
    .await;
    assert!(t.req("GET", &format!("/assets/{east}"), None).await.1["latitude"].is_null());
}
#[tokio::test]
async fn viewport_assets_paginate_full_bounds_and_enforce_scope() {
    let t = Test::new().await;
    let east = t.store(b"viewport-east").await;
    let west = t.store(b"viewport-west").await;
    let center = t.store(b"viewport-center").await;
    let unlocated = t.store(b"viewport-unlocated").await;
    for (asset, lon) in [(&east, 179.9), (&west, -179.9), (&center, 0.0)] {
        assert_eq!(
            t.req(
                "PATCH",
                &format!("/assets/{asset}"),
                Some(json!({"latitude":0.0,"longitude":lon}))
            )
            .await
            .0,
            StatusCode::NO_CONTENT
        );
    }
    let query = format!(
        "/geo/assets?library_id={}&west=170&east=-170&south=-10&north=10&limit=1",
        t.library
    );
    let page = t.req("GET", &query, None).await;
    assert_eq!(page.0, StatusCode::OK, "{}", page.1);
    assert_eq!(page.1["total"], 2);
    assert_eq!(page.1["items"].as_array().unwrap().len(), 1);
    let cursor = page.1["next_cursor"].as_str().unwrap();
    let second = t
        .req("GET", &format!("{query}&cursor={cursor}"), None)
        .await
        .1;
    assert_eq!(second["total"], 2);
    assert!(second["next_cursor"].is_null());
    let mut ids = vec![
        page.1["items"][0]["id"].as_str().unwrap().to_owned(),
        second["items"][0]["id"].as_str().unwrap().to_owned(),
    ];
    ids.sort();
    let mut expected = vec![east.clone(), west.clone()];
    expected.sort();
    assert_eq!(ids, expected);
    let world = format!(
        "/geo/assets?library_id={}&west=-180&east=180&south=-90&north=90",
        t.library
    );
    assert_eq!(t.req("GET", &world, None).await.1["total"], 3);
    let middle = format!(
        "/geo/assets?library_id={}&west=-5&east=5&south=-5&north=5",
        t.library
    );
    assert_eq!(
        t.req("GET", &middle, None).await.1["items"][0]["id"],
        center
    );
    assert_eq!(
        t.req(
            "GET",
            &format!(
                "/geo/assets?library_id={}&west=10&east=15&south=10&north=15",
                t.library
            ),
            None
        )
        .await
        .1["total"],
        0
    );
    assert_eq!(
        t.req(
            "GET",
            &format!(
                "/geo/assets?library_id={}&west=0&east=1&south=20&north=10",
                t.library
            ),
            None
        )
        .await
        .0,
        StatusCode::BAD_REQUEST
    );

    let album = t
        .req(
            "POST",
            "/albums",
            Some(json!({"library_id":t.library,"name":"Viewport scope"})),
        )
        .await
        .1["id"]
        .as_str()
        .unwrap()
        .to_owned();
    t.req("POST", &format!("/albums/{album}/assets/{east}"), None)
        .await;
    let token = t
        .req(
            "POST",
            "/tokens",
            Some(json!({"name":"Map","library_id":t.library,"album_id":album})),
        )
        .await
        .1["token"]
        .as_str()
        .unwrap()
        .to_owned();
    let scoped = request(&t.app, "GET", &world, Some(&token), None).await;
    assert_eq!(scoped.1["total"], 1);
    assert_eq!(scoped.1["items"][0]["id"], east);
    // A requested album cannot broaden an album-scoped token.
    let scoped = request(
        &t.app,
        "GET",
        &format!("{world}&album_id=other"),
        Some(&token),
        None,
    )
    .await;
    assert_eq!(scoped.1["total"], 1);
    t.req("DELETE", &format!("/assets/{west}"), None).await;
    assert_eq!(t.req("GET", &world, None).await.1["total"], 2);
    assert!(!t.req("GET", &world, None).await.1["items"]
        .as_array()
        .unwrap()
        .iter()
        .any(|a| a["id"] == unlocated));
    t.req("POST", "/users", Some(json!({"name":"Map other","email":"map-other@example.test","password":"different-password"}))).await;
    let login = request(
        &t.app,
        "POST",
        "/auth/login",
        None,
        Some(json!({"email":"map-other@example.test","password":"different-password"})),
    )
    .await
    .1;
    assert_eq!(
        request(
            &t.app,
            "GET",
            &world,
            Some(login["token"].as_str().unwrap()),
            None
        )
        .await
        .0,
        StatusCode::NOT_FOUND
    );
}

#[tokio::test]
async fn full_selection_bulk_rejects_cross_family_ids_atomically() {
    let t = Test::new().await;
    let asset = t.store(b"private").await;
    t.req(
        "POST",
        "/users",
        Some(json!({"name":"Other","email":"other@example.test","password":"different-password"})),
    )
    .await;
    let login = request(
        &t.app,
        "POST",
        "/auth/login",
        None,
        Some(json!({"email":"other@example.test","password":"different-password"})),
    )
    .await
    .1;
    let token = login["token"].as_str().unwrap();
    let result = request(
        &t.app,
        "POST",
        "/assets/bulk",
        Some(token),
        Some(json!({"selection":{"ids":[asset]},"action":"trash"})),
    )
    .await;
    assert_eq!(result.0, StatusCode::NOT_FOUND);
    assert!(t.req("GET", &format!("/assets/{asset}"), None).await.1["deleted_at"].is_null());
}
#[tokio::test]
async fn exports_contain_verified_originals_and_honor_revocation() {
    let t = Test::new().await;
    let asset = t.store(b"zip-original").await;
    let result = t
        .req(
            "POST",
            "/exports",
            Some(json!({"selection":{"ids":[asset]}})),
        )
        .await;
    assert_eq!(result.0, StatusCode::OK, "{}", result.1);
    let url = result.1["url"].as_str().unwrap();
    let response = api::router(t.app.clone(), "nonexistent".into())
        .oneshot(Request::builder().uri(url).body(Body::empty()).unwrap())
        .await
        .unwrap();
    assert_eq!(response.status(), StatusCode::OK);
    let bytes = response.into_body().collect().await.unwrap().to_bytes();
    let mut archive = zip::ZipArchive::new(std::io::Cursor::new(bytes)).unwrap();
    let mut file = archive.by_index(0).unwrap();
    let mut content = String::new();
    std::io::Read::read_to_string(&mut file, &mut content).unwrap();
    assert_eq!(content, "zip-original");
    t.req("POST", "/auth/logout", None).await;
    assert_eq!(
        request(
            &t.app,
            "GET",
            url.strip_prefix("/api/v1").unwrap(),
            None,
            None
        )
        .await
        .0,
        StatusCode::NOT_FOUND
    );
}
