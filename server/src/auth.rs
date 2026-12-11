use crate::db as sqlx;
use crate::{id, now, App, Error, Result};
use argon2::{
    password_hash::{PasswordHasher, PasswordVerifier, SaltString},
    Argon2,
};
use axum::{
    extract::{FromRequestParts, State},
    http::{request::Parts, StatusCode},
    Json,
};
use rand::rngs::OsRng;
use serde::Deserialize;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use sqlx::Row;

pub fn hash(value: &str) -> String {
    hex::encode(Sha256::digest(value.as_bytes()))
}
pub fn password_hash(value: &str) -> anyhow::Result<String> {
    Argon2::default()
        .hash_password(value.as_bytes(), &SaltString::generate(&mut OsRng))
        .map(|v| v.to_string())
        .map_err(|e| anyhow::anyhow!("{e}"))
}
pub fn password_valid(value: &str, encoded: &str) -> bool {
    argon2::PasswordHash::new(encoded).ok().is_some_and(|h| {
        Argon2::default()
            .verify_password(value.as_bytes(), &h)
            .is_ok()
    })
}

#[derive(Clone, Debug)]
pub struct Auth {
    pub user: String,
    pub token_id: String,
    pub scopes: Vec<String>,
    pub library: Option<String>,
    pub album: Option<String>,
    pub admin: bool,
}
impl FromRequestParts<App> for Auth {
    type Rejection = Error;
    async fn from_request_parts(parts: &mut Parts, app: &App) -> Result<Self> {
        let token = parts
            .headers
            .get("authorization")
            .and_then(|v| v.to_str().ok())
            .and_then(|v| v.strip_prefix("Bearer "))
            .ok_or_else(|| Error(StatusCode::UNAUTHORIZED, "Bearer token required".into()))?;
        let row = sqlx::query("SELECT t.*,u.admin FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.hash=? AND t.revoked=0 AND t.expires_at>?")
            .bind(hash(token)).bind(now()).fetch_optional(&app.db).await?
            .ok_or_else(|| Error(StatusCode::UNAUTHORIZED, "Token invalid or expired".into()))?;
        Ok(Self {
            user: row.get("user_id"),
            token_id: row.get("id"),
            scopes: serde_json::from_str(row.get("scopes"))?,
            library: row.get("library_id"),
            album: row.get("album_id"),
            admin: row.get::<i64, _>("admin") != 0,
        })
    }
}
impl Auth {
    pub fn scope(&self, scope: &str) -> Result<()> {
        if self.scopes.iter().any(|s| s == scope) {
            Ok(())
        } else {
            Err(Error::forbidden())
        }
    }
    pub fn account(&self) -> Result<()> {
        self.scope("account")?;
        if self.library.is_some() || self.album.is_some() {
            return Err(Error::forbidden());
        }
        Ok(())
    }
    pub async fn library(&self, app: &App, library: &str, scope: &str) -> Result<()> {
        self.scope(scope)?;
        if self.library.as_deref().is_some_and(|v| v != library) {
            return Err(Error::missing());
        }
        let allowed: i64 =
            sqlx::query_scalar("SELECT COUNT(*) FROM memberships WHERE user_id=? AND library_id=?")
                .bind(&self.user)
                .bind(library)
                .fetch_one(&app.db)
                .await?;
        if allowed == 0 {
            return Err(Error::missing());
        }
        let state: String = sqlx::query_scalar("SELECT state FROM libraries WHERE id=?")
            .bind(library)
            .fetch_one(&app.db)
            .await?;
        if state == "removed" {
            return Err(Error::missing());
        }
        if state != "active" && (scope != "read" || self.account().is_err()) {
            return Err(Error::conflict("Library is being deleted or transferred; only account browsing and owner recovery are available"));
        }
        if scope != "read" {
            let incoming:i64=sqlx::query_scalar("SELECT count(*) FROM library_operations WHERE destination_id=? AND state='transferring'")
                .bind(library).fetch_one(&app.db).await?;
            if incoming > 0 {
                return Err(Error::conflict(
                    "Destination is receiving a library transfer; mutations are temporarily paused",
                ));
            }
        }
        Ok(())
    }
    pub async fn asset(
        &self,
        app: &App,
        asset: &str,
        scope: &str,
    ) -> Result<sqlx::postgres::PgRow> {
        let row = sqlx::query("SELECT * FROM assets WHERE id=?")
            .bind(asset)
            .fetch_optional(&app.db)
            .await?
            .ok_or_else(Error::missing)?;
        self.library(app, row.get("library_id"), scope).await?;
        if scope != "read"
            && (row.get::<Option<i64>, _>("purged_at").is_some()
                || row.get::<String, _>("file_state") == "purging")
        {
            return Err(Error::conflict(
                "Permanent deletion has started; originals are no longer restorable",
            ));
        }
        if let Some(album) = &self.album {
            let n: i64 = sqlx::query_scalar(
                "SELECT COUNT(*) FROM album_assets WHERE album_id=? AND asset_id=?",
            )
            .bind(album)
            .bind(asset)
            .fetch_one(&app.db)
            .await?;
            if n == 0 {
                return Err(Error::missing());
            }
        }
        Ok(row)
    }
}

pub async fn issue(
    app: &App,
    user: &str,
    name: &str,
    scopes: &[String],
    library: Option<&str>,
    album: Option<&str>,
    ttl: i64,
) -> Result<Value> {
    let token = format!("ph_{}{}", id().replace('-', ""), id().replace('-', ""));
    let token_id = id();
    sqlx::query("INSERT INTO tokens(id,hash,user_id,name,scopes,library_id,album_id,expires_at) VALUES(?,?,?,?,?,?,?,?)")
        .bind(&token_id).bind(hash(&token)).bind(user).bind(name).bind(serde_json::to_string(scopes)?)
        .bind(library).bind(album).bind(now()+ttl).execute(&app.db).await?;
    Ok(json!({"id":token_id,"token":token,"expires_at":now()+ttl}))
}
#[derive(Deserialize)]
pub struct Credentials {
    pub email: String,
    pub password: String,
    pub name: Option<String>,
    pub bootstrap_token: Option<String>,
    pub device_name: Option<String>,
}
// Persistent global and normalized-account buckets. Never trust forwarding
// headers here; nginx supplies an additional real-peer IP limit.
async fn login_budget(app: &App, email: &str) -> Result<()> {
    let mut tx = app.db.begin().await?;
    sqlx::query(
        "SELECT pg_advisory_xact_lock(hashtextextended(current_schema()||':auth-budget',0))",
    )
    .execute(&mut *tx)
    .await?;
    sqlx::query("DELETE FROM auth_limits WHERE expires_at<=?")
        .bind(now())
        .execute(&mut *tx)
        .await?;
    for (key, seconds, maximum) in [
        ("global".to_owned(), 300_i64, 60_i64),
        (format!("account:{}", hash(email)), 900, 8),
    ] {
        let attempts: i64 = sqlx::query_scalar(
            "INSERT INTO auth_limits(key,started_at,attempts,expires_at) VALUES(?,?,1,?)
            ON CONFLICT(key) DO UPDATE SET attempts=auth_limits.attempts+1 RETURNING attempts",
        )
        .bind(key)
        .bind(now())
        .bind(now() + seconds)
        .fetch_one(&mut *tx)
        .await?;
        if attempts > maximum {
            return Err(Error(
                StatusCode::TOO_MANY_REQUESTS,
                "Too many login attempts; retry after the cooldown".into(),
            ));
        }
    }
    tx.commit().await?;
    Ok(())
}
pub async fn bootstrap(State(app): State<App>, Json(c): Json<Credentials>) -> Result<Json<Value>> {
    let expected = app
        .config
        .bootstrap_token
        .as_deref()
        .ok_or_else(Error::forbidden)?;
    if c.bootstrap_token.as_deref().map(hash) != Some(hash(expected)) {
        return Err(Error::forbidden());
    }
    validate_password(&c.password)?;
    let guard = app.writes.lock().await;
    let count: i64 = sqlx::query_scalar("SELECT COUNT(*) FROM users")
        .fetch_one(&app.db)
        .await?;
    if count != 0 {
        return Err(Error::conflict("Already initialized"));
    }
    let user = id();
    let library = id();
    let password = c.password.clone();
    let encoded = tokio::task::spawn_blocking(move || password_hash(&password)).await??;
    let mut tx = app.db.begin().await?;
    sqlx::query("INSERT INTO users(id,email,password_hash,name,admin) VALUES(?,?,?,?,1)")
        .bind(&user)
        .bind(&c.email)
        .bind(encoded)
        .bind(c.name.unwrap_or_else(|| "Owner".into()))
        .execute(&mut *tx)
        .await?;
    sqlx::query("INSERT INTO libraries(id,name,owner_id) VALUES(?,?,?)")
        .bind(&library)
        .bind("Personal library")
        .bind(&user)
        .execute(&mut *tx)
        .await?;
    sqlx::query("INSERT INTO memberships VALUES(?,?)")
        .bind(&user)
        .bind(&library)
        .execute(&mut *tx)
        .await?;
    tx.commit().await?;
    drop(guard);
    Ok(Json(
        issue(
            &app,
            &user,
            "Web session",
            &[
                "read".into(),
                "original".into(),
                "upload".into(),
                "delete".into(),
                "account".into(),
            ],
            None,
            None,
            86400 * 7,
        )
        .await?,
    ))
}
pub fn validate_password(password: &str) -> Result<()> {
    if password.len() < 12 || password.len() > 256 {
        return Err(Error::bad("Password must be 12–256 bytes"));
    }
    Ok(())
}
pub async fn login(State(app): State<App>, Json(mut c): Json<Credentials>) -> Result<Json<Value>> {
    static LOGINS: tokio::sync::Semaphore = tokio::sync::Semaphore::const_new(2);
    let _permit = LOGINS.try_acquire().map_err(|_| {
        Error(
            StatusCode::TOO_MANY_REQUESTS,
            "Too many login attempts; retry shortly".into(),
        )
    })?;
    c.email = c.email.trim().to_lowercase();
    if c.password.len() > 256 || c.email.len() > 254 || c.email.is_empty() {
        return Err(Error::forbidden());
    }
    login_budget(&app, &c.email).await?;
    let email = c.email.clone();
    let row = sqlx::query("SELECT id,password_hash FROM users WHERE lower(email)=lower(?)")
        .bind(c.email)
        .fetch_optional(&app.db)
        .await?;
    // Perform an expensive verification even for an unknown account to reduce account enumeration.
    let encoded = row.as_ref().map(|r| r.get::<String, _>("password_hash"));
    let valid = tokio::task::spawn_blocking(move || {
        let fallback = "$argon2id$v=19$m=19456,t=2,p=1$c29tZXNhbHRzb21lc2FsdA$AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA";
        password_valid(&c.password, encoded.as_deref().unwrap_or(fallback))
    }).await?;
    if !valid || row.is_none() {
        return Err(Error(
            StatusCode::UNAUTHORIZED,
            "Invalid credentials".into(),
        ));
    }
    let user: String = row.unwrap().get("id");
    sqlx::query("DELETE FROM auth_limits WHERE key=?")
        .bind(format!("account:{}", hash(&email)))
        .execute(&app.db)
        .await?;
    let device = c.device_name.is_some();
    let scopes = if device {
        vec!["read".into(), "original".into(), "upload".into()]
    } else {
        vec![
            "read".into(),
            "original".into(),
            "upload".into(),
            "delete".into(),
            "account".into(),
        ]
    };
    Ok(Json(
        issue(
            &app,
            &user,
            c.device_name.as_deref().unwrap_or("Web session"),
            &scopes,
            None,
            None,
            if device { 86400 * 90 } else { 86400 * 7 },
        )
        .await?,
    ))
}
/// Offline recovery only; CLI takes the process lock before calling this.
pub async fn reset_password(app: &App, email: &str, password: &str) -> Result<Value> {
    validate_password(password)?;
    let password = password.to_owned();
    let encoded = tokio::task::spawn_blocking(move || password_hash(&password)).await??;
    let mut tx = app.db.begin().await?;
    let user: String = sqlx::query_scalar(
        "UPDATE users SET password_hash=? WHERE lower(email)=lower(?) RETURNING id",
    )
    .bind(encoded)
    .bind(email.trim())
    .fetch_optional(&mut *tx)
    .await?
    .ok_or_else(Error::missing)?;
    sqlx::query("UPDATE tokens SET revoked=1 WHERE user_id=?")
        .bind(&user)
        .execute(&mut *tx)
        .await?;
    sqlx::query("DELETE FROM auth_limits WHERE key=?")
        .bind(format!("account:{}", hash(&email.trim().to_lowercase())))
        .execute(&mut *tx)
        .await?;
    tx.commit().await?;
    Ok(json!({"password_reset":true,"credentials_revoked":true}))
}
