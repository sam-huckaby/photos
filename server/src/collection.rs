use crate::{auth::Auth, db, id, now, App, Error, Result};
use axum::{
    extract::{Path, Query, State},
    http::StatusCode,
    Json,
};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use sqlx::Row;
#[derive(Clone, Default, Deserialize, Serialize)]
pub struct Filter {
    pub library_id: Option<String>,
    pub album_id: Option<String>,
    pub q: Option<String>,
    pub media_type: Option<String>,
    #[serde(default)]
    pub favorite: bool,
    #[serde(default)]
    pub trash: bool,
    #[serde(default)]
    pub archived: bool,
    #[serde(default)]
    pub include_archived: bool,
    #[serde(default)]
    pub unassigned: bool,
    pub tag_id: Option<String>,
    pub from: Option<String>,
    pub to: Option<String>,
    pub min_rating: Option<i64>,
    pub cursor: Option<String>,
    pub limit: Option<i64>,
    pub exclude: Option<String>,
    pub sort: Option<String>,
    pub date_basis: Option<String>,
}
pub fn date_key(f: &Filter) -> &'static str {
    if f.date_basis.as_deref() == Some("deleted") {
        "to_char(to_timestamp(a.deleted_at) AT TIME ZONE 'UTC','YYYY-MM-DD\"T\"HH24:MI:SS\"Z\"')||'|'||a.id"
    } else {
        "a.sort_key"
    }
}
pub fn page_key(f: &Filter) -> &'static str {
    if f.sort.as_deref() == Some("name") {
        "lower(a.name)||'|'||a.id"
    } else {
        date_key(f)
    }
}
pub async fn validate(app: &App, a: &Auth, f: &Filter, scope: &str) -> Result<()> {
    a.scope(scope)?;
    if f.date_basis
        .as_ref()
        .is_some_and(|v| !["capture", "deleted"].contains(&v.as_str()))
        || (f.date_basis.as_deref() == Some("deleted") && !f.trash)
    {
        return Err(Error::bad(
            "date_basis must be capture, or deleted with trash=true",
        ));
    }
    if let Some(library) = f.library_id.as_ref().or(a.library.as_ref()) {
        a.library(app, library, scope).await?;
    }
    if f.min_rating.is_some_and(|v| !(0..=5).contains(&v)) {
        return Err(Error::bad("Rating must be 0–5"));
    }
    if f.sort
        .as_ref()
        .is_some_and(|v| !["newest", "oldest", "name"].contains(&v.as_str()))
    {
        return Err(Error::bad("Invalid sort order"));
    }
    Ok(())
}
pub fn filtered(a: &Auth, f: &Filter, suffix: &str) -> db::Query {
    let album = a.album.clone().or(f.album_id.clone());
    // Archived-only is an explicit filter; include_archived broadens the default.
    let include_archived = f.include_archived && !f.archived;
    let library = a.library.clone().or(f.library_id.clone());
    let key = page_key(f);
    let date = date_key(f);
    let sql=format!("SELECT a.*,{key} AS page_key,{date} AS timeline_key FROM assets a JOIN memberships m ON m.library_id=a.library_id WHERE m.user_id=?
       AND a.current_version>0 AND a.file_state='ready' AND a.purged_at IS NULL
       AND EXISTS(SELECT 1 FROM libraries l WHERE l.id=a.library_id AND l.state<>'removed')
       AND (?::text IS NULL OR a.library_id=?)
      AND (?::text IS NULL OR EXISTS(SELECT 1 FROM album_assets aa WHERE aa.asset_id=a.id AND aa.album_id=?))
      AND ((?::boolean AND a.deleted_at IS NOT NULL) OR (NOT ?::boolean AND a.deleted_at IS NULL))
      AND (?::text IS NULL OR a.media_type=ANY(string_to_array(?,',')))
      AND (NOT ?::boolean OR a.favorite=1) AND (?::boolean OR a.archived=?)
      AND (?::text IS NULL OR strpos(lower(a.name||' '||a.description),lower(?))>0)
      AND (NOT ?::boolean OR NOT EXISTS(SELECT 1 FROM album_assets aa WHERE aa.asset_id=a.id))
      AND (?::text IS NULL OR EXISTS(SELECT 1 FROM asset_tags at WHERE at.asset_id=a.id AND at.tag_id=?))
      AND (?::text IS NULL OR {date}>=?) AND (?::text IS NULL OR {date}<?)
      AND (?::bigint IS NULL OR a.rating>=?) {suffix}");
    db::query(&sql)
        .bind(&a.user)
        .bind(library.clone())
        .bind(library)
        .bind(album.clone())
        .bind(album)
        .bind(f.trash)
        .bind(f.trash)
        .bind(f.media_type.clone())
        .bind(f.media_type.clone())
        .bind(f.favorite)
        .bind(include_archived)
        .bind(i64::from(f.archived))
        .bind(f.q.clone())
        .bind(f.q.clone())
        .bind(f.unassigned)
        .bind(f.tag_id.clone())
        .bind(f.tag_id.clone())
        .bind(f.from.clone())
        .bind(f.from.clone())
        .bind(f.to.clone())
        .bind(f.to.clone())
        .bind(f.min_rating)
        .bind(f.min_rating)
}
#[derive(Deserialize)]
pub struct Selection {
    pub ids: Option<Vec<String>>,
    pub filter: Option<Filter>,
    #[serde(default)]
    pub exclude_ids: Vec<String>,
}
pub async fn resolve(
    app: &App,
    a: &Auth,
    selection: &Selection,
    scope: &str,
) -> Result<Vec<String>> {
    if selection.ids.is_some() == selection.filter.is_some() {
        return Err(Error::bad("Supply either ids or filter"));
    }
    let mut ids = if let Some(ids) = &selection.ids {
        if ids.len() > 20_000 {
            return Err(Error::bad("Select at most 20,000 explicit IDs"));
        }
        a.scope(scope)?;
        let mut requested = ids.clone();
        requested.sort();
        requested.dedup();
        let rows=db::query("SELECT a.id FROM assets a JOIN memberships m ON m.library_id=a.library_id WHERE m.user_id=? AND a.id=ANY(?) AND (?::text IS NULL OR a.library_id=?) AND (?::text IS NULL OR EXISTS(SELECT 1 FROM album_assets WHERE asset_id=a.id AND album_id=?))")
            .bind(&a.user).bind(requested.clone()).bind(a.library.clone()).bind(a.library.clone()).bind(a.album.clone()).bind(a.album.clone()).fetch_all(&app.db).await?;
        if rows.len() != requested.len() {
            return Err(Error::missing());
        }
        requested
    } else {
        let f = selection.filter.as_ref().unwrap();
        validate(app, a, f, scope).await?;
        let rows = filtered(a, f, "")
            .wrap("SELECT id FROM (", ") matching ORDER BY id LIMIT 100001")
            .fetch_all(&app.db)
            .await?;
        if rows.len() > 100_000 {
            return Err(Error::bad("Refine selection below 100,000 assets"));
        }
        rows.iter().map(|r| r.get("id")).collect()
    };
    let excluded: std::collections::HashSet<_> = selection.exclude_ids.iter().collect();
    ids.sort();
    ids.dedup();
    ids.retain(|id| !excluded.contains(id));
    Ok(ids)
}
#[derive(Deserialize)]
pub struct Bulk {
    pub selection: Selection,
    pub action: String,
    pub value: Option<bool>,
    pub album_id: Option<String>,
    pub tag_id: Option<String>,
}
pub async fn bulk(State(app): State<App>, a: Auth, Json(v): Json<Bulk>) -> Result<Json<Value>> {
    let scope = if ["trash", "restore"].contains(&v.action.as_str()) {
        "delete"
    } else {
        "upload"
    };
    if ![
        "favorite",
        "archive",
        "trash",
        "restore",
        "add_to_album",
        "remove_from_album",
        "tag",
    ]
    .contains(&v.action.as_str())
    {
        return Err(Error::bad("Unknown bulk action"));
    }
    let ids = resolve(&app, &a, &v.selection, scope).await?;
    if ["trash", "restore"].contains(&v.action.as_str()) {
        let mut results = vec![];
        for asset in &ids {
            match crate::sources::set_trash(&app, asset, v.action == "trash").await {
                Ok(()) => results.push(json!({"id":asset,"status":"applied"})),
                Err(error) => results.push(json!({"id":asset,"status":"failed","error":error.1})),
            }
        }
        let failed = results.iter().filter(|r| r["status"] == "failed").count();
        return Ok(Json(
            json!({"selected":ids.len(),"applied":ids.len()-failed,"failed":failed,"action":v.action,"results":results}),
        ));
    }
    let _guard = app.writes.lock().await;
    let mut tx = app.db.begin().await?;
    if v.action.ends_with("_album") {
        let album = v
            .album_id
            .as_ref()
            .ok_or_else(|| Error::bad("album_id required"))?;
        let library: String = db::query_scalar("SELECT library_id FROM albums WHERE id=?")
            .bind(album)
            .fetch_optional(&mut *tx)
            .await?
            .ok_or_else(Error::missing)?;
        a.library(&app, &library, "upload").await?;
        let wrong: i64 =
            db::query_scalar("SELECT count(*) FROM assets WHERE id=ANY(?) AND library_id<>?")
                .bind(ids.clone())
                .bind(library)
                .fetch_one(&mut *tx)
                .await?;
        if wrong > 0 {
            return Err(Error::bad(
                "Albums cannot contain assets from another library",
            ));
        }
        if v.action == "add_to_album" {
            db::query("INSERT INTO album_assets(album_id,asset_id) SELECT ?,unnest(?::text[]) ON CONFLICT DO NOTHING").bind(album).bind(ids.clone()).execute(&mut *tx).await?;
        } else {
            db::query("DELETE FROM album_assets WHERE album_id=? AND asset_id=ANY(?)")
                .bind(album)
                .bind(ids.clone())
                .execute(&mut *tx)
                .await?;
        }
    } else if v.action == "tag" {
        let tag = v
            .tag_id
            .as_ref()
            .ok_or_else(|| Error::bad("tag_id required"))?;
        let library: String = db::query_scalar("SELECT library_id FROM tags WHERE id=?")
            .bind(tag)
            .fetch_optional(&mut *tx)
            .await?
            .ok_or_else(Error::missing)?;
        a.library(&app, &library, "upload").await?;
        let wrong: i64 =
            db::query_scalar("SELECT count(*) FROM assets WHERE id=ANY(?) AND library_id<>?")
                .bind(ids.clone())
                .bind(library)
                .fetch_one(&mut *tx)
                .await?;
        if wrong > 0 {
            return Err(Error::bad("Tags must belong to the same library"));
        }
        if v.value.unwrap_or(true) {
            db::query("INSERT INTO asset_tags SELECT unnest(?::text[]),? ON CONFLICT DO NOTHING")
                .bind(ids.clone())
                .bind(tag)
                .execute(&mut *tx)
                .await?;
        } else {
            db::query("DELETE FROM asset_tags WHERE asset_id=ANY(?) AND tag_id=?")
                .bind(ids.clone())
                .bind(tag)
                .execute(&mut *tx)
                .await?;
        }
    } else {
        let sql = match v.action.as_str() {
            "favorite" => "UPDATE assets SET favorite=?,updated_at=? WHERE id=ANY(?)",
            _ => "UPDATE assets SET archived=?,updated_at=? WHERE id=ANY(?)",
        };
        db::query(sql)
            .bind(i64::from(v.value.unwrap_or(true)))
            .bind(now())
            .bind(ids.clone())
            .execute(&mut *tx)
            .await?;
    }
    db::query("UPDATE albums SET cover_asset_id=NULL WHERE cover_asset_id=ANY(?) AND NOT EXISTS(SELECT 1 FROM album_assets aa JOIN assets a ON a.id=aa.asset_id WHERE aa.album_id=albums.id AND a.id=albums.cover_asset_id AND a.deleted_at IS NULL)").bind(ids.clone()).execute(&mut *tx).await?;
    db::query("INSERT INTO changes(library_id,asset_id,kind) SELECT library_id,id,? FROM assets WHERE id=ANY(?)").bind(&v.action).bind(ids.clone()).execute(&mut *tx).await?;
    tx.commit().await?;
    Ok(Json(
        json!({"operation_id":id(),"selected":ids.len(),"action":v.action,"results":ids.iter().map(|id|json!({"id":id,"status":"applied"})).collect::<Vec<_>>()}),
    ))
}
pub async fn buckets(
    State(app): State<App>,
    a: Auth,
    Query(f): Query<Filter>,
) -> Result<Json<Value>> {
    validate(&app, &a, &f, "read").await?;
    let query = filtered(&a, &f, "").wrap(
        "SELECT substring(timeline_key,1,10) AS date,count(*) AS count FROM (",
        ") matching GROUP BY date ORDER BY date DESC",
    );
    let rows = query.fetch_all(&app.db).await?;
    let total: i64 = rows.iter().map(|r| r.get::<i64, _>("count")).sum();
    Ok(Json(
        json!({"total":total,"buckets":rows.iter().map(|r|json!({"date":r.get::<String,_>("date"),"count":r.get::<i64,_>("count")})).collect::<Vec<_>>()}),
    ))
}
#[derive(Deserialize)]
pub struct AlbumUpdate {
    pub name: Option<String>,
    pub description: Option<String>,
    pub cover_asset_id: Option<String>,
    pub sort_order: Option<String>,
}
pub async fn album_update(
    State(app): State<App>,
    a: Auth,
    Path(album): Path<String>,
    Json(v): Json<AlbumUpdate>,
) -> Result<StatusCode> {
    let library: String = db::query_scalar("SELECT library_id FROM albums WHERE id=?")
        .bind(&album)
        .fetch_optional(&app.db)
        .await?
        .ok_or_else(Error::missing)?;
    a.library(&app, &library, "upload").await?;
    if v.name
        .as_ref()
        .is_some_and(|s| s.trim().is_empty() || s.len() > 200)
    {
        return Err(Error::bad("Album name must be 1–200 bytes"));
    }
    if v.sort_order
        .as_ref()
        .is_some_and(|s| !["newest", "oldest", "name"].contains(&s.as_str()))
    {
        return Err(Error::bad("Invalid album ordering"));
    }
    if let Some(cover) = &v.cover_asset_id {
        a.asset(&app, cover, "upload").await?;
        let n:i64=db::query_scalar("SELECT count(*) FROM album_assets aa JOIN assets a ON a.id=aa.asset_id WHERE album_id=? AND asset_id=? AND a.deleted_at IS NULL").bind(&album).bind(cover).fetch_one(&app.db).await?;
        if n == 0 {
            return Err(Error::bad("Cover must be an available album member"));
        }
    }
    db::query("UPDATE albums SET name=COALESCE(?,name),description=COALESCE(?,description),cover_asset_id=COALESCE(?,cover_asset_id),sort_order=COALESCE(?,sort_order) WHERE id=?")
        .bind(v.name).bind(v.description).bind(v.cover_asset_id).bind(v.sort_order).bind(album).execute(&app.db).await?;
    Ok(StatusCode::NO_CONTENT)
}
pub async fn album_delete(
    State(app): State<App>,
    a: Auth,
    Path(album): Path<String>,
) -> Result<StatusCode> {
    let library: String = db::query_scalar("SELECT library_id FROM albums WHERE id=?")
        .bind(&album)
        .fetch_optional(&app.db)
        .await?
        .ok_or_else(Error::missing)?;
    a.library(&app, &library, "upload").await?;
    let mut tx = app.db.begin().await?;
    db::query("UPDATE tokens SET revoked=1 WHERE album_id=?")
        .bind(&album)
        .execute(&mut *tx)
        .await?;
    db::query("DELETE FROM albums WHERE id=?")
        .bind(album)
        .execute(&mut *tx)
        .await?;
    tx.commit().await?;
    Ok(StatusCode::NO_CONTENT)
}
#[derive(Deserialize)]
pub struct TagInput {
    pub library_id: String,
    pub name: String,
}
pub async fn tags(State(app): State<App>, a: Auth, Query(f): Query<Filter>) -> Result<Json<Value>> {
    let library = f
        .library_id
        .or(a.library.clone())
        .ok_or_else(|| Error::bad("library_id required"))?;
    a.library(&app, &library, "read").await?;
    if a.album.is_some() {
        return Err(Error::forbidden());
    }
    let rows = db::query("SELECT id,name FROM tags WHERE library_id=? ORDER BY name")
        .bind(library)
        .fetch_all(&app.db)
        .await?;
    Ok(Json(json!(rows
        .iter()
        .map(|r| json!({"id":r.get::<String,_>("id"),"name":r.get::<String,_>("name")}))
        .collect::<Vec<_>>())))
}
pub async fn create_tag(
    State(app): State<App>,
    a: Auth,
    Json(v): Json<TagInput>,
) -> Result<Json<Value>> {
    a.library(&app, &v.library_id, "upload").await?;
    if v.name.trim().is_empty() || v.name.len() > 100 {
        return Err(Error::bad("Tag name must be 1–100 bytes"));
    }
    let tag = id();
    db::query("INSERT INTO tags VALUES(?,?,?)")
        .bind(&tag)
        .bind(v.library_id)
        .bind(v.name.trim())
        .execute(&app.db)
        .await?;
    Ok(Json(json!({"id":tag})))
}
