use crate::db as sqlx;
use crate::{
    auth::{self, Auth},
    id, now, storage, App, Error, Result,
};
use axum::{
    body::{Body, Bytes},
    extract::{DefaultBodyLimit, Path, Query, State},
    http::{header, HeaderMap, StatusCode},
    response::{IntoResponse, Response},
    routing::{delete, get, post},
    Json, Router,
};
use serde::Deserialize;
use serde_json::{json, Value};
use sqlx::Row;
use std::{collections::HashMap, path::PathBuf};
use tokio::io::{AsyncSeekExt, AsyncWriteExt};
use tokio_util::io::ReaderStream;
use tower_http::services::{ServeDir, ServeFile};

pub fn router(app: App, web: PathBuf) -> Router {
    Router::new()
        .route("/api/v1/health", get(health))
        .route("/api/v1/ready", get(crate::ops::ready))
        .route("/api/v1/ops", get(crate::ops::status))
        .route("/api/v1/visual/search", post(crate::visual::search))
        .route(
            "/api/v1/libraries/{id}/visual",
            get(crate::visual::status).post(crate::visual::control),
        )
        .route("/api/v1/auth/bootstrap", post(auth::bootstrap))
        .route("/api/v1/auth/login", post(auth::login))
        .route("/api/v1/auth/logout", post(logout))
        .route("/api/v1/me", get(me))
        .route("/api/v1/users", get(users).post(create_user))
        .route("/api/v1/libraries", get(libraries).post(create_library))
        .route(
            "/api/v1/libraries/{id}",
            get(crate::sources::library).patch(crate::sources::rename_library),
        )
        .route(
            "/api/v1/libraries/{id}/deletion",
            post(crate::libraries::start),
        )
        .route(
            "/api/v1/libraries/{id}/deletion/cancel",
            post(crate::libraries::cancel),
        )
        .route(
            "/api/v1/libraries/{id}/trash/empty-indexed",
            post(crate::libraries::empty_indexed),
        )
        .route(
            "/api/v1/libraries/{id}/members",
            post(crate::sources::add_member),
        )
        .route(
            "/api/v1/libraries/{id}/members/{user}",
            delete(crate::sources::remove_member),
        )
        .route(
            "/api/v1/libraries/{id}/sources",
            post(crate::sources::add_source),
        )
        .route(
            "/api/v1/sources/{id}/scan",
            post(crate::sources::queue_scan),
        )
        .route("/api/v1/ingests", get(crate::sources::ingests))
        .route(
            "/api/v1/ingests/{id}/{action}",
            post(crate::sources::control),
        )
        .route(
            "/api/v1/source-operations/{id}/retry",
            post(crate::sources::retry_operation),
        )
        .route("/api/v1/tokens", get(tokens).post(create_token))
        .route("/api/v1/tokens/{id}", delete(revoke_token))
        .route("/api/v1/assets", get(assets).post(create_asset))
        .route("/api/v1/assets/random", get(random_assets))
        .route("/api/v1/assets/bulk", post(crate::collection::bulk))
        .route("/api/v1/timeline/buckets", get(crate::collection::buckets))
        .route("/api/v1/geo/clusters", get(crate::geo::clusters))
        .route("/api/v1/geo/assets", get(crate::geo::viewport_assets))
        .route("/api/v1/geo/nearby", get(crate::geo::nearby))
        .route(
            "/api/v1/tags",
            get(crate::collection::tags).post(crate::collection::create_tag),
        )
        .route("/api/v1/exports", post(crate::exports::create))
        .route(
            "/api/v1/exports/file/{ticket}",
            get(crate::exports::download),
        )
        .route(
            "/api/v1/assets/{id}",
            get(asset).patch(update_asset).delete(trash_asset),
        )
        .route("/api/v1/assets/{id}/restore", post(restore))
        .route(
            "/api/v1/assets/{id}/versions",
            get(versions).post(new_version),
        )
        .route("/api/v1/assets/{id}/finalize", post(finalize))
        .route("/api/v1/assets/{id}/resources", get(resources))
        .route("/api/v1/assets/{id}/thumbnail", get(thumbnail))
        .route("/api/v1/assets/{id}/preview", get(preview))
        .route("/api/v1/assets/{id}/playback", get(playback))
        .route("/api/v1/assets/{id}/original", get(original))
        .route("/api/v1/resources/{id}", get(resource_download))
        .route(
            "/api/v1/uploads/{id}",
            get(upload_status).patch(upload_chunk),
        )
        .route("/api/v1/uploads/{id}/complete", post(upload_complete))
        .route("/api/v1/albums", get(albums).post(create_album))
        .route(
            "/api/v1/albums/{id}",
            axum::routing::patch(crate::collection::album_update)
                .delete(crate::collection::album_delete),
        )
        .route(
            "/api/v1/albums/{id}/assets/{asset}",
            post(album_add).delete(album_remove),
        )
        .route("/api/v1/device-items/reconcile", post(reconcile))
        .route("/api/v1/changes", get(changes))
        .route("/api/v1/status", get(status))
        .route("/api/v1/jobs/{id}/retry", post(retry_job))
        .route("/api/v1/media-tickets", post(create_ticket))
        .route("/api/v1/media/{ticket}", get(ticket_media))
        .fallback_service(
            ServeDir::new(&web).not_found_service(ServeFile::new(web.join("index.html"))),
        )
        .layer(DefaultBodyLimit::max(8 * 1024 * 1024))
        .layer(axum::middleware::from_fn_with_state(
            app.clone(),
            lifecycle_gate,
        ))
        .layer(axum::middleware::from_fn(request_budget))
        .with_state(app)
}
async fn lifecycle_gate(
    State(app): State<App>,
    request: axum::extract::Request,
    next: axum::middleware::Next,
) -> Response {
    let path = request.uri().path();
    let lifecycle_action = request.method() == axum::http::Method::POST
        && path.starts_with("/api/v1/libraries/")
        && (path.ends_with("/deletion")
            || path.ends_with("/deletion/cancel")
            || path.ends_with("/trash/empty-indexed"));
    if lifecycle_action
        || request.method() == axum::http::Method::GET
        || request.method() == axum::http::Method::HEAD
    {
        next.run(request).await
    } else {
        let _guard = app.lifecycle.read().await;
        next.run(request).await
    }
}
async fn request_budget(request: axum::extract::Request, next: axum::middleware::Next) -> Response {
    static REQUESTS: tokio::sync::Semaphore = tokio::sync::Semaphore::const_new(16);
    let Ok(_permit) = REQUESTS.try_acquire() else {
        return (
            StatusCode::SERVICE_UNAVAILABLE,
            Json(json!({"error":"Server busy; retry shortly"})),
        )
            .into_response();
    };
    let api_path = request.uri().path().starts_with("/api/");
    let mut response = next.run(request).await;
    let headers = response.headers_mut();
    headers.insert("referrer-policy", "no-referrer".parse().unwrap());
    headers.insert("x-content-type-options", "nosniff".parse().unwrap());
    headers.insert("content-security-policy", "default-src 'self'; script-src 'self' 'wasm-unsafe-eval'; style-src 'self' 'unsafe-inline'; img-src 'self' blob: data: https://tile.openstreetmap.org; media-src 'self' blob:; connect-src 'self'; font-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'".parse().unwrap());
    if headers
        .get("content-type")
        .and_then(|v| v.to_str().ok())
        .is_some_and(|v| v.starts_with("application/json"))
    {
        headers.insert("cache-control", "no-store".parse().unwrap());
    }
    if api_path
        && headers
            .get("content-type")
            .and_then(|v| v.to_str().ok())
            .is_some_and(|v| v.starts_with("text/html"))
    {
        return (
            StatusCode::NOT_FOUND,
            Json(json!({"error":"Unknown API endpoint"})),
        )
            .into_response();
    }
    response
}
async fn health(State(app): State<App>) -> Result<Json<Value>> {
    let initialized: i64 = sqlx::query_scalar("SELECT COUNT(*) FROM users")
        .fetch_one(&app.db)
        .await?;
    Ok(Json(
        json!({"status":"ok","initialized":initialized>0,"version":env!("CARGO_PKG_VERSION")}),
    ))
}
async fn logout(State(app): State<App>, a: Auth) -> Result<StatusCode> {
    sqlx::query("UPDATE tokens SET revoked=1 WHERE id=?")
        .bind(a.token_id)
        .execute(&app.db)
        .await?;
    Ok(StatusCode::NO_CONTENT)
}
async fn me(State(app): State<App>, a: Auth) -> Result<Json<Value>> {
    let r = sqlx::query("SELECT id,email,name,admin FROM users WHERE id=?")
        .bind(&a.user)
        .fetch_one(&app.db)
        .await?;
    Ok(Json(
        json!({"id":r.get::<String,_>("id"),"email":r.get::<String,_>("email"),
        "name":r.get::<String,_>("name"),"admin":r.get::<i64,_>("admin")!=0,"scopes":a.scopes}),
    ))
}
fn admin(a: &Auth) -> Result<()> {
    a.account()?;
    if !a.admin {
        return Err(Error::forbidden());
    }
    Ok(())
}
async fn users(State(app): State<App>, a: Auth) -> Result<Json<Value>> {
    admin(&a)?;
    let rows = sqlx::query("SELECT id,email,name,admin FROM users ORDER BY name")
        .fetch_all(&app.db)
        .await?;
    Ok(Json(json!(rows.iter().map(|r| json!({"id":r.get::<String,_>("id"),"email":r.get::<String,_>("email"),"name":r.get::<String,_>("name"),"admin":r.get::<i64,_>("admin")!=0})).collect::<Vec<_>>())))
}
#[derive(Deserialize)]
struct UserInput {
    email: String,
    name: String,
    password: String,
}
async fn create_user(
    State(app): State<App>,
    a: Auth,
    Json(v): Json<UserInput>,
) -> Result<Json<Value>> {
    admin(&a)?;
    auth::validate_password(&v.password)?;
    if v.email.trim().is_empty() || v.name.trim().is_empty() {
        return Err(Error::bad("Name and email required"));
    }
    let hash = tokio::task::spawn_blocking(move || auth::password_hash(&v.password)).await??;
    let uid = id();
    let lid = id();
    let mut tx = app.db.begin().await?;
    sqlx::query("INSERT INTO users(id,email,name,password_hash) VALUES(?,?,?,?)")
        .bind(&uid)
        .bind(v.email)
        .bind(&v.name)
        .bind(hash)
        .execute(&mut *tx)
        .await?;
    sqlx::query("INSERT INTO libraries(id,name,owner_id) VALUES(?,?,?)")
        .bind(&lid)
        .bind(format!("{}'s library", v.name))
        .bind(&uid)
        .execute(&mut *tx)
        .await?;
    sqlx::query("INSERT INTO memberships VALUES(?,?)")
        .bind(&uid)
        .bind(&lid)
        .execute(&mut *tx)
        .await?;
    tx.commit().await?;
    Ok(Json(json!({"id":uid,"library_id":lid})))
}
async fn libraries(State(app): State<App>, a: Auth) -> Result<Json<Value>> {
    a.scope("read")?;
    let rows=sqlx::query("SELECT l.* FROM libraries l JOIN memberships m ON m.library_id=l.id WHERE l.state<>'removed' AND m.user_id=? AND (? IS NULL OR l.id=?) AND (l.state='active' OR ?::boolean)")
        .bind(&a.user).bind(&a.library).bind(&a.library).bind(a.account().is_ok()).fetch_all(&app.db).await?;
    Ok(Json(json!(rows
        .iter()
        .map(|r| json!({"id":r.get::<String,_>("id"),"name":r.get::<String,_>("name"),"state":r.get::<String,_>("state"),"owner":r.get::<Option<String>,_>("owner_id").as_deref()==Some(a.user.as_str())}))
        .collect::<Vec<_>>())))
}
#[derive(Deserialize)]
struct NameInput {
    name: String,
}
async fn create_library(
    State(app): State<App>,
    a: Auth,
    Json(v): Json<NameInput>,
) -> Result<Json<Value>> {
    a.account()?;
    if v.name.trim().is_empty() || v.name.len() > 200 {
        return Err(Error::bad("Library name must be 1–200 bytes"));
    }
    let lid = id();
    let mut tx = app.db.begin().await?;
    sqlx::query("INSERT INTO libraries(id,name,owner_id) VALUES(?,?,?)")
        .bind(&lid)
        .bind(v.name)
        .bind(&a.user)
        .execute(&mut *tx)
        .await?;
    sqlx::query("INSERT INTO memberships VALUES(?,?)")
        .bind(&a.user)
        .bind(&lid)
        .execute(&mut *tx)
        .await?;
    tx.commit().await?;
    Ok(Json(json!({"id":lid})))
}
async fn tokens(State(app): State<App>, a: Auth) -> Result<Json<Value>> {
    a.account()?;
    let rows =
        sqlx::query("SELECT * FROM tokens WHERE user_id=? AND revoked=0 ORDER BY created_at DESC")
            .bind(&a.user)
            .fetch_all(&app.db)
            .await?;
    Ok(Json(json!(rows.iter().map(|r|json!({"id":r.get::<String,_>("id"),"name":r.get::<String,_>("name"),"scopes":serde_json::from_str::<Value>(r.get("scopes")).unwrap_or_default(),"library_id":r.get::<Option<String>,_>("library_id"),"album_id":r.get::<Option<String>,_>("album_id"),"expires_at":r.get::<i64,_>("expires_at")})).collect::<Vec<_>>())))
}
#[derive(Deserialize)]
struct TokenInput {
    name: String,
    library_id: String,
    album_id: Option<String>,
    #[serde(default)]
    originals: bool,
}
async fn create_token(
    State(app): State<App>,
    a: Auth,
    Json(v): Json<TokenInput>,
) -> Result<Json<Value>> {
    a.account()?;
    a.library(&app, &v.library_id, "read").await?;
    crate::libraries::active(&app, &v.library_id).await?;
    if let Some(album) = &v.album_id {
        let r = sqlx::query("SELECT library_id FROM albums WHERE id=?")
            .bind(album)
            .fetch_optional(&app.db)
            .await?
            .ok_or_else(Error::missing)?;
        if r.get::<String, _>("library_id") != v.library_id {
            return Err(Error::missing());
        }
    }
    let mut scopes = vec!["read".into()];
    if v.originals {
        scopes.push("original".into());
    }
    Ok(Json(
        auth::issue(
            &app,
            &a.user,
            &v.name,
            &scopes,
            Some(&v.library_id),
            v.album_id.as_deref(),
            86400 * 365,
        )
        .await?,
    ))
}
async fn revoke_token(
    State(app): State<App>,
    a: Auth,
    Path(t): Path<String>,
) -> Result<StatusCode> {
    a.account()?;
    sqlx::query("UPDATE tokens SET revoked=1 WHERE id=? AND user_id=?")
        .bind(t)
        .bind(a.user)
        .execute(&app.db)
        .await?;
    Ok(StatusCode::NO_CONTENT)
}
pub(crate) fn asset_json(r: &sqlx::postgres::PgRow) -> Value {
    json!({"id":r.get::<String,_>("id"),"library_id":r.get::<String,_>("library_id"),"name":r.get::<String,_>("name"),
        "media_type":r.get::<String,_>("media_type"),"captured_at":r.get::<Option<String>,_>("captured_at"),
        "favorite":r.get::<i64,_>("favorite")!=0,"version":r.get::<i64,_>("current_version"),
        "deleted_at":r.get::<Option<i64>,_>("deleted_at"),"purged_at":r.get::<Option<i64>,_>("purged_at"),"updated_at":r.get::<i64,_>("updated_at"),"created_at":r.get::<i64,_>("created_at"),
        "width":r.get::<Option<i64>,_>("width"),"height":r.get::<Option<i64>,_>("height"),
        "duration_seconds":r.get::<Option<f64>,_>("duration_seconds"),
        "archived":r.get::<i64,_>("archived")!=0,"description":r.get::<String,_>("description"),"rating":r.get::<i64,_>("rating"),
        "latitude":r.get::<Option<f64>,_>("latitude"),"longitude":r.get::<Option<f64>,_>("longitude"),
        "storage_type":if r.get::<Option<String>,_>("source_id").is_some(){"indexed"}else{"managed"},"file_state":r.get::<String,_>("file_state")})
}
type List = crate::collection::Filter;
async fn list(app: &App, a: &Auth, mut v: List, random: bool) -> Result<Json<Value>> {
    crate::collection::validate(app, a, &v, "read").await?;
    if v.sort.is_none() {
        if let Some(album) = a.album.as_ref().or(v.album_id.as_ref()) {
            v.sort = sqlx::query_scalar("SELECT sort_order FROM albums WHERE id=?")
                .bind(album)
                .fetch_optional(&app.db)
                .await?;
        }
    }
    let limit = v.limit.unwrap_or(60).clamp(1, 200);
    let key = crate::collection::page_key(&v);
    let ascending = ["oldest", "name"].contains(&v.sort.as_deref().unwrap_or("newest"));
    let suffix=format!("AND (?::text IS NULL OR {key} {} ?) AND NOT (a.id=ANY(string_to_array(?,','))) ORDER BY {} LIMIT ?",
        if ascending{">"}else{"<"},if random{"random()".to_owned()}else{format!("{key} {}",if ascending{"ASC"}else{"DESC"})});
    let rows = crate::collection::filtered(a, &v, &suffix)
        .bind(&v.cursor)
        .bind(&v.cursor)
        .bind(v.exclude.unwrap_or_default())
        .bind(limit + 1)
        .fetch_all(&app.db)
        .await?;
    let next = if rows.len() > limit as usize {
        Some(rows[limit as usize - 1].get::<String, _>("page_key"))
    } else {
        None
    };
    Ok(Json(
        json!({"items":rows.iter().take(limit as usize).map(asset_json).collect::<Vec<_>>(),"next_cursor":next}),
    ))
}
async fn assets(State(app): State<App>, a: Auth, Query(v): Query<List>) -> Result<Json<Value>> {
    list(&app, &a, v, false).await
}
async fn random_assets(
    State(app): State<App>,
    a: Auth,
    Query(v): Query<List>,
) -> Result<Json<Value>> {
    list(&app, &a, v, true).await
}
async fn asset(State(app): State<App>, a: Auth, Path(asset): Path<String>) -> Result<Json<Value>> {
    let r = a.asset(&app, &asset, "read").await?;
    Ok(Json(asset_json(&r)))
}
#[derive(Deserialize)]
pub struct ResourceInput {
    pub name: String,
    pub role: String,
    pub mime: String,
    pub size: i64,
    pub sha256: String,
}
#[derive(Deserialize)]
pub struct AssetInput {
    pub library_id: String,
    pub name: String,
    pub media_type: String,
    pub captured_at: Option<String>,
    pub resources: Vec<ResourceInput>,
    pub device_id: Option<String>,
    pub local_id: Option<String>,
    pub fingerprint: Option<String>,
}
fn validate_resources(resources: &[ResourceInput]) -> Result<()> {
    if resources.is_empty() || resources.len() > 8 {
        return Err(Error::bad("Provide 1–8 resources"));
    }
    let mut names = std::collections::HashSet::new();
    for r in resources {
        if r.size <= 0
            || r.sha256.len() != 64
            || !r.sha256.bytes().all(|b| b.is_ascii_hexdigit())
            || r.name.is_empty()
            || r.name.len() > 512
            || !names.insert(&r.name)
            || !["still", "motion", "video", "sidecar"].contains(&r.role.as_str())
        {
            return Err(Error::bad("Invalid resource size, SHA-256, name or role"));
        }
        if !r.mime.is_ascii() || r.mime.contains(['\r', '\n']) {
            return Err(Error::bad("Invalid MIME type"));
        }
    }
    Ok(())
}
async fn insert_rendition(
    tx: &mut sqlx::Transaction<'_, sqlx::Postgres>,
    asset: &str,
    version: i64,
    rs: &[ResourceInput],
) -> Result<Value> {
    validate_resources(rs)?;
    sqlx::query("INSERT INTO renditions(asset_id,version,expected_resources) VALUES(?,?,?)")
        .bind(asset)
        .bind(version)
        .bind(rs.len() as i64)
        .execute(&mut **tx)
        .await?;
    let mut uploads = vec![];
    for r in rs {
        let rid = id();
        let upload = id();
        sqlx::query("INSERT INTO resources(id,asset_id,version,role,name,mime,size,sha256) VALUES(?,?,?,?,?,?,?,?)")
            .bind(&rid).bind(asset).bind(version).bind(&r.role).bind(&r.name).bind(&r.mime).bind(r.size).bind(r.sha256.to_lowercase()).execute(&mut **tx).await?;
        sqlx::query("INSERT INTO uploads(id,resource_id) VALUES(?,?)")
            .bind(&upload)
            .bind(&rid)
            .execute(&mut **tx)
            .await?;
        uploads.push(json!({"id":upload,"resource_id":rid,"name":r.name,"offset":0,"size":r.size}));
    }
    Ok(json!({"id":asset,"version":version,"uploads":uploads}))
}
async fn existing_uploads(app: &App, asset: &str) -> Result<Value> {
    let rows=sqlx::query("SELECT u.*,r.name,r.size,r.status,r.version FROM uploads u JOIN resources r ON r.id=u.resource_id WHERE r.asset_id=? AND r.version=(SELECT MAX(version) FROM renditions WHERE asset_id=?)")
        .bind(asset).bind(asset).fetch_all(&app.db).await?;
    Ok(
        json!({"id":asset,"version":rows.first().map(|r|r.get::<i64,_>("version")),"uploads":rows.iter().map(|r|json!({"id":r.get::<String,_>("id"),"resource_id":r.get::<String,_>("resource_id"),"name":r.get::<String,_>("name"),"size":r.get::<i64,_>("size"),"offset":r.get::<i64,_>("offset"),"status":r.get::<String,_>("status")})).collect::<Vec<_>>()}),
    )
}
async fn create_asset(
    State(app): State<App>,
    a: Auth,
    Json(v): Json<AssetInput>,
) -> Result<Json<Value>> {
    a.library(&app, &v.library_id, "upload").await?;
    validate_resources(&v.resources)?;
    let supplied = [
        v.device_id.is_some(),
        v.local_id.is_some(),
        v.fingerprint.is_some(),
    ];
    if supplied.iter().any(|v| *v) && !supplied.iter().all(|v| *v) {
        return Err(Error::bad(
            "device_id, local_id and fingerprint must be supplied together",
        ));
    }
    if v.name.is_empty() || v.name.len() > 512 {
        return Err(Error::bad("Asset name must be 1–512 bytes"));
    }
    if a.album.is_some() {
        return Err(Error::forbidden());
    }
    if !["photo", "video", "live"].contains(&v.media_type.as_str()) {
        return Err(Error::bad("Invalid media_type"));
    }
    if v.media_type == "live"
        && !(v.resources.iter().any(|r| r.role == "still")
            && v.resources.iter().any(|r| r.role == "motion"))
    {
        return Err(Error::bad("Live Photos require still and motion resources"));
    }
    let _guard = app.writes.lock().await;
    let aid = id();
    let mut tx = app.db.begin().await?;
    if let (Some(device), Some(local), Some(fingerprint)) =
        (&v.device_id, &v.local_id, &v.fingerprint)
    {
        let device = format!("{}:{device}", a.user);
        if let Some(r)=sqlx::query("SELECT d.*,a.deleted_at FROM device_items d JOIN assets a ON a.id=d.asset_id WHERE d.library_id=? AND d.device_id=? AND d.local_id=?")
            .bind(&v.library_id).bind(&device).bind(local).fetch_optional(&mut *tx).await? {
            let asset:String=r.get("asset_id");
            if r.get::<Option<i64>,_>("deleted_at").is_some() {return Err(Error::conflict("Server-deleted item; explicit restore required"));}
            if r.get::<String,_>("fingerprint")==*fingerprint {
                tx.rollback().await?; return Ok(Json(existing_uploads(&app,&asset).await?));
            }
            return Err(Error::conflict(format!("Item changed; create a new rendition of {asset}")));
        }
        sqlx::query(
            "INSERT INTO assets(id,library_id,name,media_type,captured_at) VALUES(?,?,?,?,?)",
        )
        .bind(&aid)
        .bind(&v.library_id)
        .bind(&v.name)
        .bind(&v.media_type)
        .bind(&v.captured_at)
        .execute(&mut *tx)
        .await?;
        sqlx::query("INSERT INTO device_items VALUES(?,?,?,?,?)")
            .bind(&v.library_id)
            .bind(device)
            .bind(local)
            .bind(fingerprint)
            .bind(&aid)
            .execute(&mut *tx)
            .await?;
    } else {
        sqlx::query(
            "INSERT INTO assets(id,library_id,name,media_type,captured_at) VALUES(?,?,?,?,?)",
        )
        .bind(&aid)
        .bind(&v.library_id)
        .bind(v.name)
        .bind(v.media_type)
        .bind(v.captured_at)
        .execute(&mut *tx)
        .await?;
    }
    let value = insert_rendition(&mut tx, &aid, 1, &v.resources).await?;
    tx.commit().await?;
    Ok(Json(value))
}
#[derive(Deserialize)]
struct VersionInput {
    resources: Vec<ResourceInput>,
    device_id: Option<String>,
    local_id: Option<String>,
    fingerprint: Option<String>,
}
async fn new_version(
    State(app): State<App>,
    a: Auth,
    Path(asset): Path<String>,
    Json(v): Json<VersionInput>,
) -> Result<Json<Value>> {
    let row = a.asset(&app, &asset, "upload").await?;
    if row.get::<Option<String>, _>("source_id").is_some() {
        return Err(Error::conflict(
            "Indexed assets cannot receive uploaded renditions; upload as a separate asset",
        ));
    }
    if row.get::<Option<i64>, _>("deleted_at").is_some() {
        return Err(Error::conflict("Restore before updating"));
    }
    validate_resources(&v.resources)?;
    if row.get::<String, _>("media_type") == "live"
        && !(v.resources.iter().any(|r| r.role == "still")
            && v.resources.iter().any(|r| r.role == "motion"))
    {
        return Err(Error::bad(
            "A Live Photo rendition must contain still and motion resources",
        ));
    }
    let _guard = app.writes.lock().await;
    let mut tx = app.db.begin().await?;
    let pending: i64 =
        sqlx::query_scalar("SELECT COUNT(*) FROM renditions WHERE asset_id=? AND state='pending'")
            .bind(&asset)
            .fetch_one(&mut *tx)
            .await?;
    if pending > 0 {
        tx.rollback().await?;
        return Ok(Json(existing_uploads(&app, &asset).await?));
    }
    let version: i64 =
        sqlx::query_scalar("SELECT COALESCE(MAX(version),0)+1 FROM renditions WHERE asset_id=?")
            .bind(&asset)
            .fetch_one(&mut *tx)
            .await?;
    let value = insert_rendition(&mut tx, &asset, version, &v.resources).await?;
    if let (Some(device), Some(local), Some(fingerprint)) = (v.device_id, v.local_id, v.fingerprint)
    {
        sqlx::query("UPDATE device_items SET fingerprint=? WHERE library_id=? AND device_id=? AND local_id=? AND asset_id=?")
            .bind(fingerprint).bind(row.get::<String,_>("library_id")).bind(format!("{}:{device}",a.user)).bind(local).bind(&asset).execute(&mut *tx).await?;
    }
    tx.commit().await?;
    Ok(Json(value))
}
async fn upload_row(app: &App, a: &Auth, upload: &str) -> Result<sqlx::postgres::PgRow> {
    let r=sqlx::query("SELECT u.id AS upload_id,u.offset,r.*,a.library_id FROM uploads u JOIN resources r ON r.id=u.resource_id JOIN assets a ON a.id=r.asset_id WHERE u.id=?")
        .bind(upload).fetch_optional(&app.db).await?.ok_or_else(Error::missing)?;
    let asset = a.asset(app, r.get("asset_id"), "upload").await?;
    if asset.get::<Option<i64>, _>("deleted_at").is_some() {
        return Err(Error::conflict("Asset is trashed; uploads are paused"));
    }
    Ok(r)
}
async fn upload_status(
    State(app): State<App>,
    a: Auth,
    Path(upload): Path<String>,
) -> Result<Json<Value>> {
    let r = upload_row(&app, &a, &upload).await?;
    Ok(Json(
        json!({"id":upload,"offset":r.get::<i64,_>("offset"),"size":r.get::<i64,_>("size"),"status":r.get::<String,_>("status")}),
    ))
}
async fn upload_chunk(
    State(app): State<App>,
    a: Auth,
    Path(upload): Path<String>,
    headers: HeaderMap,
    body: Bytes,
) -> Result<Json<Value>> {
    let _guard = app.writes.lock().await;
    let r = upload_row(&app, &a, &upload).await?;
    app.check_originals()?;
    if r.get::<String, _>("status") == "verified" {
        return Err(Error::conflict("Already complete"));
    }
    let offset = headers
        .get("upload-offset")
        .and_then(|v| v.to_str().ok())
        .and_then(|v| v.parse::<i64>().ok())
        .ok_or_else(|| Error::bad("Upload-Offset required"))?;
    if offset != r.get::<i64, _>("offset") {
        return Err(Error::conflict("Offset mismatch; query upload status"));
    }
    if body.is_empty() || offset + body.len() as i64 > r.get::<i64, _>("size") {
        return Err(Error::bad("Chunk exceeds expected size"));
    }
    let _space = app.reserve_space(&app.config.originals, body.len() as u64)?;
    let path = app
        .resource_path(
            r.get("library_id"),
            r.get("asset_id"),
            r.get("version"),
            r.get("id"),
        )
        .with_extension("partial");
    tokio::fs::create_dir_all(path.parent().unwrap()).await?;
    let mut f = tokio::fs::OpenOptions::new()
        .create(true)
        .truncate(false)
        .write(true)
        .open(&path)
        .await?;
    // Truncate uncommitted tail left by a crash, then replay from the committed offset.
    f.set_len(offset as u64).await?;
    f.seek(std::io::SeekFrom::Start(offset as u64)).await?;
    f.write_all(&body).await?;
    f.sync_all().await?;
    let next = offset + body.len() as i64;
    sqlx::query("UPDATE uploads SET \"offset\"=? WHERE id=?")
        .bind(next)
        .bind(upload)
        .execute(&app.db)
        .await?;
    Ok(Json(json!({"offset":next})))
}
async fn upload_complete(
    State(app): State<App>,
    a: Auth,
    Path(upload): Path<String>,
) -> Result<Json<Value>> {
    let _guard = app.writes.lock().await;
    let r = upload_row(&app, &a, &upload).await?;
    app.check_originals()?;
    let path = app.resource_path(
        r.get("library_id"),
        r.get("asset_id"),
        r.get("version"),
        r.get("id"),
    );
    if r.get::<String, _>("status") == "verified" {
        return Ok(Json(json!({"status":"verified"})));
    }
    if r.get::<i64, _>("offset") != r.get::<i64, _>("size") {
        return Err(Error::conflict("Upload incomplete"));
    }
    let partial = path.with_extension("partial");
    let candidate = if path.exists() { &path } else { &partial };
    if storage::sha256(candidate).await? != r.get::<String, _>("sha256") {
        sqlx::query("UPDATE uploads SET \"offset\"=0 WHERE id=?")
            .bind(&upload)
            .execute(&app.db)
            .await?;
        return Err(Error::bad("SHA-256 mismatch; restart upload"));
    }
    if partial.exists() {
        tokio::fs::rename(&partial, &path).await?;
    }
    storage::sync_parent(&path).await?;
    let shared:Option<String>=sqlx::query_scalar("SELECT r.path FROM resources r JOIN assets a ON a.id=r.asset_id WHERE a.source_id IS NULL AND a.library_id=? AND r.sha256=? AND r.size=? AND r.status='verified' AND r.id<>? LIMIT 1")
        .bind(r.get::<String,_>("library_id")).bind(r.get::<String,_>("sha256")).bind(r.get::<i64,_>("size")).bind(r.get::<String,_>("id")).fetch_optional(&app.db).await?;
    let stored = shared
        .filter(|p| std::path::Path::new(p).is_file())
        .unwrap_or_else(|| path.to_string_lossy().into_owned());
    // Commit the shared reference before removing the redundant newly-uploaded file.
    sqlx::query("UPDATE resources SET status='verified',path=? WHERE id=?")
        .bind(&stored)
        .bind(r.get::<String, _>("id"))
        .execute(&app.db)
        .await?;
    if std::path::Path::new(&stored) != path {
        tokio::fs::remove_file(&path).await?;
        storage::sync_parent(&path).await?;
    }
    Ok(Json(json!({"status":"verified"})))
}
#[derive(Deserialize)]
struct Finalize {
    version: i64,
}
async fn finalize(
    State(app): State<App>,
    a: Auth,
    Path(asset): Path<String>,
    Json(v): Json<Finalize>,
) -> Result<Json<Value>> {
    let row = a.asset(&app, &asset, "upload").await?;
    if row.get::<Option<i64>, _>("deleted_at").is_some() {
        return Err(Error::conflict("Asset is trashed"));
    }
    finalize_asset(&app, &asset, v.version).await?;
    Ok(Json(
        json!({"status":"stored","independently_protected":false}),
    ))
}
pub async fn finalize_asset(app: &App, asset: &str, version: i64) -> Result<()> {
    let _guard = app.writes.lock().await;
    let mut tx = app.db.begin().await?;
    let r = sqlx::query("SELECT * FROM renditions WHERE asset_id=? AND version=?")
        .bind(asset)
        .bind(version)
        .fetch_optional(&mut *tx)
        .await?
        .ok_or_else(Error::missing)?;
    if r.get::<String, _>("state") == "ready" {
        return Ok(());
    }
    let n: i64 = sqlx::query_scalar(
        "SELECT COUNT(*) FROM resources WHERE asset_id=? AND version=? AND status='verified'",
    )
    .bind(asset)
    .bind(version)
    .fetch_one(&mut *tx)
    .await?;
    if n != r.get::<i64, _>("expected_resources") {
        return Err(Error::conflict("Not all required resources are verified"));
    }
    sqlx::query("UPDATE renditions SET superseded_at=? WHERE asset_id=? AND state='ready' AND superseded_at IS NULL").bind(now()).bind(asset).execute(&mut *tx).await?;
    sqlx::query("UPDATE renditions SET state='ready' WHERE asset_id=? AND version=?")
        .bind(asset)
        .bind(version)
        .execute(&mut *tx)
        .await?;
    sqlx::query("UPDATE assets SET current_version=?,updated_at=?,width=NULL,height=NULL,duration_seconds=NULL WHERE id=?")
        .bind(version)
        .bind(now())
        .bind(asset)
        .execute(&mut *tx)
        .await?;
    sqlx::query("INSERT INTO jobs(id,asset_id,version) VALUES(?,?,?) ON CONFLICT DO NOTHING")
        .bind(id())
        .bind(asset)
        .bind(version)
        .execute(&mut *tx)
        .await?;
    sqlx::query("INSERT INTO changes(library_id,asset_id,kind) SELECT library_id,id,'stored' FROM assets WHERE id=?").bind(asset).execute(&mut *tx).await?;
    tx.commit().await?;
    Ok(())
}
async fn versions(
    State(app): State<App>,
    a: Auth,
    Path(asset): Path<String>,
) -> Result<Json<Value>> {
    a.asset(&app, &asset, "read").await?;
    let rows = sqlx::query("SELECT * FROM renditions WHERE asset_id=? ORDER BY version DESC")
        .bind(asset)
        .fetch_all(&app.db)
        .await?;
    Ok(Json(json!(rows.iter().map(|r|json!({"version":r.get::<i64,_>("version"),"state":r.get::<String,_>("state"),"created_at":r.get::<i64,_>("created_at"),"superseded_at":r.get::<Option<i64>,_>("superseded_at"),"metadata":serde_json::from_str::<Value>(r.get("metadata")).unwrap_or_default()})).collect::<Vec<_>>())))
}
#[derive(Deserialize)]
struct VersionQuery {
    version: Option<i64>,
}
async fn resources(
    State(app): State<App>,
    a: Auth,
    Path(asset): Path<String>,
    Query(v): Query<VersionQuery>,
) -> Result<Json<Value>> {
    let row = a.asset(&app, &asset, "read").await?;
    let rows = sqlx::query(
        "SELECT id,role,name,mime,size,sha256,status FROM resources WHERE asset_id=? AND version=?",
    )
    .bind(asset)
    .bind(v.version.unwrap_or(row.get("current_version")))
    .fetch_all(&app.db)
    .await?;
    Ok(Json(json!(rows.iter().map(|r|json!({"id":r.get::<String,_>("id"),"role":r.get::<String,_>("role"),"name":r.get::<String,_>("name"),"mime":r.get::<String,_>("mime"),"size":r.get::<i64,_>("size"),"sha256":r.get::<String,_>("sha256"),"status":r.get::<String,_>("status")})).collect::<Vec<_>>())))
}
#[derive(Deserialize)]
struct Update {
    favorite: Option<bool>,
    name: Option<String>,
    archived: Option<bool>,
    description: Option<String>,
    rating: Option<i64>,
    captured_at: Option<String>,
    latitude: Option<f64>,
    longitude: Option<f64>,
    #[serde(default)]
    clear_location: bool,
}
async fn update_asset(
    State(app): State<App>,
    a: Auth,
    Path(asset): Path<String>,
    Json(v): Json<Update>,
) -> Result<StatusCode> {
    let r = a.asset(&app, &asset, "upload").await?;
    if v.rating.is_some_and(|n| !(0..=5).contains(&n)) {
        return Err(Error::bad("Rating must be 0–5"));
    }
    if v.name
        .as_ref()
        .is_some_and(|s| s.is_empty() || s.len() > 512)
        || v.description.as_ref().is_some_and(|s| s.len() > 10000)
    {
        return Err(Error::bad("Name or description exceeds allowed length"));
    }
    if let Some(date) = &v.captured_at {
        if chrono::DateTime::parse_from_rfc3339(date).is_err() {
            return Err(Error::bad("Capture date must be RFC3339"));
        }
    }
    if v.latitude.is_some() != v.longitude.is_some() {
        return Err(Error::bad("Supply both coordinates"));
    }
    let coordinate = if let (Some(lat), Some(lon)) = (v.latitude, v.longitude) {
        Some(crate::geo::Coordinate::new(lat, lon)?)
    } else {
        None
    };
    let mut tx = app.db.begin().await?;
    sqlx::query("UPDATE assets SET favorite=COALESCE(?,favorite),name=COALESCE(?,name),updated_at=? WHERE id=?").bind(v.favorite.map(i64::from)).bind(v.name).bind(now()).bind(&asset).execute(&mut *tx).await?;
    sqlx::query("UPDATE assets SET archived=COALESCE(?,archived),description=COALESCE(?,description),rating=COALESCE(?,rating),captured_at=COALESCE(?,captured_at) WHERE id=?")
        .bind(v.archived.map(i64::from)).bind(v.description).bind(v.rating).bind(v.captured_at).bind(&asset).execute(&mut *tx).await?;
    if v.clear_location || coordinate.is_some() {
        sqlx::query("UPDATE assets SET latitude=?,longitude=?,location_override=1 WHERE id=?")
            .bind(if v.clear_location {
                None
            } else {
                coordinate.map(|p| p.latitude)
            })
            .bind(if v.clear_location {
                None
            } else {
                coordinate.map(|p| p.longitude)
            })
            .bind(&asset)
            .execute(&mut *tx)
            .await?;
    }
    tx.commit().await?;
    app.change(r.get("library_id"), &asset, "updated").await?;
    Ok(StatusCode::NO_CONTENT)
}
async fn trash_asset(
    State(app): State<App>,
    a: Auth,
    Path(asset): Path<String>,
) -> Result<StatusCode> {
    a.asset(&app, &asset, "delete").await?;
    crate::sources::set_trash(&app, &asset, true).await?;
    Ok(StatusCode::NO_CONTENT)
}
async fn restore(State(app): State<App>, a: Auth, Path(asset): Path<String>) -> Result<StatusCode> {
    a.asset(&app, &asset, "delete").await?;
    crate::sources::set_trash(&app, &asset, false).await?;
    Ok(StatusCode::NO_CONTENT)
}
async fn albums(
    State(app): State<App>,
    a: Auth,
    Query(q): Query<HashMap<String, String>>,
) -> Result<Json<Value>> {
    a.scope("read")?;
    let rows=sqlx::query("SELECT al.*,c.id AS display_cover,c.current_version AS cover_version,(SELECT COUNT(*) FROM album_assets aa JOIN assets a ON a.id=aa.asset_id WHERE aa.album_id=al.id AND a.deleted_at IS NULL AND a.current_version>0 AND a.file_state='ready') AS count FROM albums al JOIN memberships m ON m.library_id=al.library_id LEFT JOIN LATERAL(SELECT a.id,a.current_version FROM album_assets aa JOIN assets a ON a.id=aa.asset_id WHERE aa.album_id=al.id AND a.deleted_at IS NULL AND a.current_version>0 AND a.file_state='ready' ORDER BY (a.id=al.cover_asset_id) DESC NULLS LAST,a.sort_key DESC LIMIT 1)c ON true WHERE m.user_id=? AND (?::text IS NULL OR al.library_id=?) AND (?::text IS NULL OR al.id=?) AND (?::text IS NULL OR al.library_id=?) ORDER BY al.name")
        .bind(&a.user).bind(&a.library).bind(&a.library).bind(&a.album).bind(&a.album).bind(q.get("library_id")).bind(q.get("library_id")).fetch_all(&app.db).await?;
    Ok(Json(json!(rows.iter().map(|r|json!({"id":r.get::<String,_>("id"),"library_id":r.get::<String,_>("library_id"),"name":r.get::<String,_>("name"),"count":r.get::<i64,_>("count"),"description":r.get::<String,_>("description"),"sort_order":r.get::<String,_>("sort_order"),"cover_asset_id":r.get::<Option<String>,_>("display_cover"),"cover_version":r.get::<Option<i64>,_>("cover_version")})).collect::<Vec<_>>())))
}
#[derive(Deserialize)]
struct AlbumInput {
    library_id: String,
    name: String,
    description: Option<String>,
}
async fn create_album(
    State(app): State<App>,
    a: Auth,
    Json(v): Json<AlbumInput>,
) -> Result<Json<Value>> {
    a.library(&app, &v.library_id, "upload").await?;
    if v.name.trim().is_empty()
        || v.name.len() > 200
        || v.description.as_ref().is_some_and(|s| s.len() > 10000)
    {
        return Err(Error::bad("Invalid album name or description"));
    }
    let aid = id();
    sqlx::query("INSERT INTO albums(id,library_id,name,description) VALUES(?,?,?,?)")
        .bind(&aid)
        .bind(v.library_id)
        .bind(v.name)
        .bind(v.description.unwrap_or_default())
        .execute(&app.db)
        .await?;
    Ok(Json(json!({"id":aid})))
}
async fn check_album(app: &App, a: &Auth, album: &str, asset: &str) -> Result<()> {
    let r = a.asset(app, asset, "upload").await?;
    let l: Option<String> = sqlx::query_scalar("SELECT library_id FROM albums WHERE id=?")
        .bind(album)
        .fetch_optional(&app.db)
        .await?;
    if l.as_deref() != Some(r.get("library_id")) {
        return Err(Error::missing());
    }
    Ok(())
}
async fn album_add(
    State(app): State<App>,
    a: Auth,
    Path((album, asset)): Path<(String, String)>,
) -> Result<StatusCode> {
    check_album(&app, &a, &album, &asset).await?;
    sqlx::query("INSERT INTO album_assets(album_id,asset_id) VALUES(?,?) ON CONFLICT DO NOTHING")
        .bind(album)
        .bind(asset)
        .execute(&app.db)
        .await?;
    Ok(StatusCode::NO_CONTENT)
}
async fn album_remove(
    State(app): State<App>,
    a: Auth,
    Path((album, asset)): Path<(String, String)>,
) -> Result<StatusCode> {
    check_album(&app, &a, &album, &asset).await?;
    sqlx::query("DELETE FROM album_assets WHERE album_id=? AND asset_id=?")
        .bind(album)
        .bind(asset)
        .execute(&app.db)
        .await?;
    Ok(StatusCode::NO_CONTENT)
}
#[derive(Deserialize)]
struct Reconcile {
    library_id: String,
    device_id: String,
    items: Vec<DeviceItem>,
}
#[derive(Deserialize)]
struct DeviceItem {
    local_id: String,
    fingerprint: String,
}
async fn reconcile(
    State(app): State<App>,
    a: Auth,
    Json(v): Json<Reconcile>,
) -> Result<Json<Value>> {
    a.library(&app, &v.library_id, "upload").await?;
    if v.items.len() > 500 {
        return Err(Error::bad("At most 500 items per batch"));
    }
    let mut items = vec![];
    for item in v.items {
        let r=sqlx::query("SELECT d.*,a.deleted_at,a.current_version,r.state FROM device_items d JOIN assets a ON a.id=d.asset_id LEFT JOIN renditions r ON r.asset_id=a.id AND r.version=(SELECT MAX(version) FROM renditions WHERE asset_id=a.id) WHERE d.library_id=? AND d.device_id=? AND d.local_id=?")
            .bind(&v.library_id).bind(format!("{}:{}",a.user,v.device_id)).bind(&item.local_id).fetch_optional(&app.db).await?;
        let result = if let Some(r) = r {
            let state = if r.get::<Option<i64>, _>("deleted_at").is_some() {
                "deleted"
            } else if r.get::<String, _>("fingerprint") != item.fingerprint {
                "changed"
            } else if r.get::<Option<String>, _>("state").as_deref() == Some("ready") {
                "stored"
            } else {
                "pending"
            };
            json!({"local_id":item.local_id,"state":state,"asset_id":r.get::<String,_>("asset_id")})
        } else {
            json!({"local_id":item.local_id,"state":"new"})
        };
        items.push(result);
    }
    Ok(Json(json!({"items":items})))
}
async fn changes(
    State(app): State<App>,
    a: Auth,
    Query(q): Query<HashMap<String, String>>,
) -> Result<Json<Value>> {
    let library = q
        .get("library_id")
        .ok_or_else(|| Error::bad("library_id required"))?;
    a.library(&app, library, "read").await?;
    let after = q
        .get("after")
        .and_then(|v| v.parse::<i64>().ok())
        .unwrap_or(0);
    let rows=sqlx::query("SELECT c.* FROM changes c WHERE library_id=? AND sequence>? AND (? IS NULL OR EXISTS(SELECT 1 FROM album_assets WHERE album_id=? AND asset_id=c.asset_id)) ORDER BY sequence LIMIT 500")
        .bind(library).bind(after).bind(&a.album).bind(&a.album).fetch_all(&app.db).await?;
    Ok(Json(
        json!({"items":rows.iter().map(|r|json!({"sequence":r.get::<i64,_>("sequence"),"asset_id":r.get::<String,_>("asset_id"),"kind":r.get::<String,_>("kind")})).collect::<Vec<_>>()}),
    ))
}
async fn status(State(app): State<App>, a: Auth) -> Result<Json<Value>> {
    a.account()?;
    let jobs=sqlx::query("SELECT j.*,a.name FROM jobs j JOIN assets a ON a.id=j.asset_id JOIN memberships m ON m.library_id=a.library_id WHERE m.user_id=? ORDER BY j.updated_at DESC LIMIT 100").bind(&a.user).fetch_all(&app.db).await?;
    let imports = if a.admin {
        sqlx::query("SELECT i.*,(SELECT COUNT(*) FROM import_files f WHERE f.import_id=i.id) AS files,(SELECT COUNT(*) FROM import_files f WHERE f.import_id=i.id AND f.state='adopted') AS adopted FROM imports i ORDER BY created_at DESC LIMIT 20").fetch_all(&app.db).await?
    } else {
        vec![]
    };
    Ok(Json(
        json!({"originals_available":app.check_originals().is_ok(),"originals_free_bytes":fs2::available_space(&app.config.originals).ok(),"data_free_bytes":fs2::available_space(&app.config.data).ok(),
        "reserve_bytes":app.config.reserve_bytes,"cache_limit_bytes":app.config.cache_limit_bytes,"cache_used_bytes":app.cache_used.load(std::sync::atomic::Ordering::Relaxed),"independent_backup_verified":false,
        "jobs":jobs.iter().map(|r|json!({"id":r.get::<String,_>("id"),"name":r.get::<String,_>("name"),"status":r.get::<String,_>("status"),"error":r.get::<Option<String>,_>("error"),"attempts":r.get::<i64,_>("attempts")})).collect::<Vec<_>>(),
        "imports":imports.iter().map(|r|json!({"id":r.get::<String,_>("id"),"state":r.get::<String,_>("state"),"files":r.get::<i64,_>("files"),"adopted":r.get::<i64,_>("adopted")})).collect::<Vec<_>>()}),
    ))
}
async fn retry_job(State(app): State<App>, a: Auth, Path(job): Path<String>) -> Result<StatusCode> {
    let asset: Option<String> = sqlx::query_scalar("SELECT asset_id FROM jobs WHERE id=?")
        .bind(&job)
        .fetch_optional(&app.db)
        .await?;
    a.asset(&app, &asset.ok_or_else(Error::missing)?, "upload")
        .await?;
    sqlx::query("UPDATE jobs SET status='pending',error=NULL WHERE id=? AND status='failed'")
        .bind(job)
        .execute(&app.db)
        .await?;
    Ok(StatusCode::NO_CONTENT)
}
async fn thumbnail(
    State(app): State<App>,
    a: Auth,
    Path(asset): Path<String>,
    headers: HeaderMap,
) -> Result<Response> {
    serve_kind(&app, &a, &asset, "thumbnail", &headers).await
}
async fn preview(
    State(app): State<App>,
    a: Auth,
    Path(asset): Path<String>,
    headers: HeaderMap,
) -> Result<Response> {
    serve_kind(&app, &a, &asset, "preview", &headers).await
}
async fn playback(
    State(app): State<App>,
    a: Auth,
    Path(asset): Path<String>,
    headers: HeaderMap,
) -> Result<Response> {
    serve_kind(&app, &a, &asset, "playback", &headers).await
}
async fn original(
    State(app): State<App>,
    a: Auth,
    Path(asset): Path<String>,
    headers: HeaderMap,
) -> Result<Response> {
    serve_kind(&app, &a, &asset, "original", &headers).await
}
fn authorize_trash_media(a: &Auth, row: &sqlx::postgres::PgRow, kind: &str) -> Result<()> {
    if row.get::<String, _>("file_state") != "ready" {
        return Err(Error::conflict(
            "File move is pending; see Library settings",
        ));
    }
    if row.get::<Option<i64>, _>("deleted_at").is_some() {
        if !["thumbnail", "preview"].contains(&kind) {
            return Err(Error::missing());
        }
        // Trash previews require restore permission, including for older tickets.
        a.scope("delete")?;
    }
    Ok(())
}
async fn serve_kind(
    app: &App,
    a: &Auth,
    asset: &str,
    kind: &str,
    headers: &HeaderMap,
) -> Result<Response> {
    let row = a
        .asset(
            app,
            asset,
            if kind == "original" || kind.starts_with("resource:") {
                "original"
            } else {
                "read"
            },
        )
        .await?;
    authorize_trash_media(a, &row, kind)?;
    if !["thumbnail", "preview"].contains(&kind) {
        crate::sources::guard_asset(app, asset)
            .await
            .map_err(|e| Error::conflict(e.to_string()))?;
    }
    let version: i64 = row.get("current_version");
    if let Some(resource) = kind.strip_prefix("resource:") {
        app.check_originals()?;
        let r =
            sqlx::query("SELECT * FROM resources WHERE id=? AND asset_id=? AND status='verified'")
                .bind(resource)
                .bind(asset)
                .fetch_optional(&app.db)
                .await?
                .ok_or_else(Error::missing)?;
        return stream_file(
            r.get("path"),
            r.get("mime"),
            r.get("sha256"),
            Some(r.get("name")),
            headers,
        )
        .await;
    }
    if kind == "original" {
        app.check_originals()?;
        let r=sqlx::query("SELECT * FROM resources WHERE asset_id=? AND version=? AND status='verified' ORDER BY CASE role WHEN 'still' THEN 0 ELSE 1 END LIMIT 1")
            .bind(asset).bind(version).fetch_optional(&app.db).await?.ok_or_else(Error::missing)?;
        return stream_file(
            r.get("path"),
            r.get("mime"),
            r.get("sha256"),
            Some(r.get("name")),
            headers,
        )
        .await;
    }
    let r = sqlx::query("SELECT * FROM previews WHERE asset_id=? AND version=? AND kind=?")
        .bind(asset)
        .bind(version)
        .bind(kind)
        .fetch_optional(&app.db)
        .await?;
    if let Some(r) = r {
        return stream_file(
            r.get("path"),
            r.get("mime"),
            &format!("{asset}-{version}-{kind}"),
            None,
            headers,
        )
        .await;
    }
    // Direct playback is safe for originals with browser-friendly containers; codec support varies.
    if kind == "playback" {
        // A display-only token must not receive original video bytes through a
        // playback alias. Generate a derivative first, or grant original access.
        a.scope("original")?;
        app.check_originals()?;
        let r=sqlx::query("SELECT * FROM resources WHERE asset_id=? AND version=? AND role IN ('video','motion') AND mime IN ('video/mp4','video/webm') AND status='verified' LIMIT 1")
            .bind(asset).bind(version).fetch_optional(&app.db).await?.ok_or_else(Error::missing)?;
        return stream_file(r.get("path"), r.get("mime"), r.get("sha256"), None, headers).await;
    }
    Err(Error::missing())
}
async fn resource_download(
    State(app): State<App>,
    a: Auth,
    Path(resource): Path<String>,
    headers: HeaderMap,
) -> Result<Response> {
    let r = sqlx::query("SELECT * FROM resources WHERE id=? AND status='verified'")
        .bind(&resource)
        .fetch_optional(&app.db)
        .await?
        .ok_or_else(Error::missing)?;
    serve_kind(
        &app,
        &a,
        r.get("asset_id"),
        &format!("resource:{resource}"),
        &headers,
    )
    .await
}
pub async fn stream_file(
    path: &str,
    mime: &str,
    etag: &str,
    name: Option<&str>,
    headers: &HeaderMap,
) -> Result<Response> {
    let mut file = tokio::fs::File::open(path)
        .await
        .map_err(|_| Error::missing())?;
    let size = file.metadata().await?.len();
    let etag = format!("\"{etag}\"");
    if headers
        .get(header::IF_NONE_MATCH)
        .and_then(|v| v.to_str().ok())
        == Some(&etag)
    {
        return Ok((StatusCode::NOT_MODIFIED, [(header::ETAG, etag)]).into_response());
    }
    let mut start = 0u64;
    let mut end = size.saturating_sub(1);
    let mut partial = false;
    if let Some(range) = headers.get(header::RANGE).and_then(|v| v.to_str().ok()) {
        let invalid = || {
            Error(
                StatusCode::RANGE_NOT_SATISFIABLE,
                format!("Invalid range; file size {size}"),
            )
        };
        let (left, right) = range
            .strip_prefix("bytes=")
            .and_then(|r| r.split_once('-'))
            .ok_or_else(invalid)?;
        if left.is_empty() {
            let suffix = right.parse::<u64>().map_err(|_| invalid())?;
            if suffix == 0 {
                return Err(invalid());
            }
            start = size.saturating_sub(suffix);
        } else {
            start = left.parse().map_err(|_| invalid())?;
            if !right.is_empty() {
                end = right.parse::<u64>().map_err(|_| invalid())?.min(end);
            }
        }
        if size == 0 || start > end || start >= size {
            return Err(invalid());
        }
        partial = true;
    }
    let count = if size == 0 { 0 } else { end - start + 1 };
    file.seek(std::io::SeekFrom::Start(start)).await?;
    use tokio::io::AsyncReadExt;
    let mut response = Response::builder()
        .status(if partial {
            StatusCode::PARTIAL_CONTENT
        } else {
            StatusCode::OK
        })
        .header(header::CONTENT_TYPE, mime)
        .header(header::CONTENT_LENGTH, count)
        .header(header::ACCEPT_RANGES, "bytes")
        .header(header::ETAG, etag)
        .header(header::CACHE_CONTROL, "private, max-age=300")
        .header("X-Content-Type-Options", "nosniff");
    if partial {
        response = response.header(header::CONTENT_RANGE, format!("bytes {start}-{end}/{size}"));
    }
    if let Some(name) = name {
        let safe: String = name
            .chars()
            .filter(|c| c.is_ascii_alphanumeric() || ".-_ ".contains(*c))
            .take(160)
            .collect();
        response = response.header(
            header::CONTENT_DISPOSITION,
            format!("attachment; filename=\"{safe}\""),
        );
    }
    Ok(response.body(Body::from_stream(ReaderStream::new(file.take(count))))?)
}
// Media tickets retain the originating token's permissions and revocation checks.
#[derive(Deserialize)]
struct TicketInput {
    asset_id: String,
    kind: String,
}
async fn create_ticket(
    State(app): State<App>,
    a: Auth,
    Json(v): Json<TicketInput>,
) -> Result<Json<Value>> {
    if !["thumbnail", "preview", "playback", "original"].contains(&v.kind.as_str())
        && !v.kind.starts_with("resource:")
    {
        return Err(Error::bad("Invalid media kind"));
    }
    let asset = a
        .asset(
            &app,
            &v.asset_id,
            if v.kind == "original" || v.kind.starts_with("resource:") {
                "original"
            } else {
                "read"
            },
        )
        .await?;
    authorize_trash_media(&a, &asset, &v.kind)?;
    if let Some(resource) = v.kind.strip_prefix("resource:") {
        let n: i64 = sqlx::query_scalar(
            "SELECT COUNT(*) FROM resources WHERE id=? AND asset_id=? AND status='verified'",
        )
        .bind(resource)
        .bind(&v.asset_id)
        .fetch_one(&app.db)
        .await?;
        if n != 1 {
            return Err(Error::missing());
        }
    }
    let expires = now() + 300;
    // Random short-lived capability stored hashed, not a permanent credential in the URL.
    let ticket = format!("{}{}", id().replace('-', ""), id().replace('-', ""));
    sqlx::query("DELETE FROM media_tickets WHERE expires_at<?")
        .bind(now())
        .execute(&app.db)
        .await?;
    sqlx::query("INSERT INTO media_tickets VALUES(?,?,?,?,?)")
        .bind(auth::hash(&ticket))
        .bind(&a.token_id)
        .bind(v.asset_id)
        .bind(v.kind)
        .bind(expires)
        .execute(&app.db)
        .await?;
    Ok(Json(
        json!({"url":format!("/api/v1/media/{ticket}"),"expires_at":expires}),
    ))
}
async fn ticket_media(
    State(app): State<App>,
    Path(ticket): Path<String>,
    headers: HeaderMap,
) -> Result<Response> {
    let r=sqlx::query("SELECT mt.asset_id,mt.kind,t.*,u.admin FROM media_tickets mt JOIN tokens t ON t.id=mt.token_id JOIN users u ON u.id=t.user_id WHERE mt.hash=? AND mt.expires_at>? AND t.expires_at>? AND t.revoked=0")
        .bind(auth::hash(&ticket)).bind(now()).bind(now()).fetch_optional(&app.db).await?.ok_or_else(Error::missing)?;
    let a = Auth {
        user: r.get("user_id"),
        token_id: r.get("id"),
        scopes: serde_json::from_str(r.get("scopes"))?,
        library: r.get("library_id"),
        album: r.get("album_id"),
        admin: r.get::<i64, _>("admin") != 0,
    };
    serve_kind(&app, &a, r.get("asset_id"), r.get("kind"), &headers).await
}
