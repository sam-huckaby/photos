PRAGMA foreign_keys = ON;
CREATE TABLE users (
 id TEXT PRIMARY KEY, email TEXT UNIQUE NOT NULL COLLATE NOCASE,
 password_hash TEXT NOT NULL, name TEXT NOT NULL, admin INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE libraries (
 id TEXT PRIMARY KEY, name TEXT NOT NULL, created_at INTEGER NOT NULL DEFAULT (unixepoch())
);
CREATE TABLE memberships (
 user_id TEXT NOT NULL REFERENCES users(id), library_id TEXT NOT NULL REFERENCES libraries(id),
 PRIMARY KEY(user_id, library_id)
);
CREATE TABLE tokens (
 id TEXT PRIMARY KEY, hash TEXT UNIQUE NOT NULL, user_id TEXT NOT NULL REFERENCES users(id),
 name TEXT NOT NULL, scopes TEXT NOT NULL, library_id TEXT REFERENCES libraries(id),
 album_id TEXT, expires_at INTEGER NOT NULL, revoked INTEGER NOT NULL DEFAULT 0,
 created_at INTEGER NOT NULL DEFAULT (unixepoch())
);
CREATE TABLE assets (
 id TEXT PRIMARY KEY, library_id TEXT NOT NULL REFERENCES libraries(id),
 name TEXT NOT NULL, media_type TEXT NOT NULL, captured_at TEXT, favorite INTEGER NOT NULL DEFAULT 0,
 current_version INTEGER NOT NULL DEFAULT 0, deleted_at INTEGER,
 created_at INTEGER NOT NULL DEFAULT (unixepoch()), updated_at INTEGER NOT NULL DEFAULT (unixepoch())
);
CREATE TABLE renditions (
 asset_id TEXT NOT NULL REFERENCES assets(id), version INTEGER NOT NULL,
 state TEXT NOT NULL DEFAULT 'pending', expected_resources INTEGER NOT NULL,
 metadata TEXT NOT NULL DEFAULT '{}', created_at INTEGER NOT NULL DEFAULT (unixepoch()),
 superseded_at INTEGER, PRIMARY KEY(asset_id, version)
);
CREATE TABLE resources (
 id TEXT PRIMARY KEY, asset_id TEXT NOT NULL REFERENCES assets(id), version INTEGER NOT NULL,
 role TEXT NOT NULL, name TEXT NOT NULL, mime TEXT NOT NULL, size INTEGER NOT NULL,
 sha256 TEXT NOT NULL, path TEXT, status TEXT NOT NULL DEFAULT 'pending', source_path TEXT,
 FOREIGN KEY(asset_id,version) REFERENCES renditions(asset_id,version)
);
CREATE INDEX resources_asset ON resources(asset_id,version);
CREATE TABLE uploads (
 id TEXT PRIMARY KEY, resource_id TEXT UNIQUE NOT NULL REFERENCES resources(id),
 offset INTEGER NOT NULL DEFAULT 0, created_at INTEGER NOT NULL DEFAULT (unixepoch())
);
CREATE TABLE albums (
 id TEXT PRIMARY KEY, library_id TEXT NOT NULL REFERENCES libraries(id), name TEXT NOT NULL
);
CREATE TABLE album_assets (
 album_id TEXT NOT NULL REFERENCES albums(id), asset_id TEXT NOT NULL REFERENCES assets(id),
 PRIMARY KEY(album_id,asset_id)
);
CREATE TABLE device_items (
 library_id TEXT NOT NULL REFERENCES libraries(id), device_id TEXT NOT NULL,
 local_id TEXT NOT NULL, fingerprint TEXT NOT NULL, asset_id TEXT NOT NULL REFERENCES assets(id),
 PRIMARY KEY(library_id,device_id,local_id)
);
CREATE TABLE changes (
 sequence INTEGER PRIMARY KEY AUTOINCREMENT, library_id TEXT NOT NULL,
 asset_id TEXT NOT NULL, kind TEXT NOT NULL, created_at INTEGER NOT NULL DEFAULT (unixepoch())
);
CREATE TABLE jobs (
 id TEXT PRIMARY KEY, asset_id TEXT NOT NULL REFERENCES assets(id), version INTEGER NOT NULL,
 status TEXT NOT NULL DEFAULT 'pending', attempts INTEGER NOT NULL DEFAULT 0, error TEXT,
 updated_at INTEGER NOT NULL DEFAULT (unixepoch()), UNIQUE(asset_id,version)
);
CREATE TABLE previews (
 asset_id TEXT NOT NULL, version INTEGER NOT NULL, kind TEXT NOT NULL, path TEXT NOT NULL,
 mime TEXT NOT NULL, size INTEGER NOT NULL, PRIMARY KEY(asset_id,version,kind)
);
CREATE TABLE imports (
 id TEXT PRIMARY KEY, source TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'inventoried',
 created_at INTEGER NOT NULL DEFAULT (unixepoch())
);
CREATE TABLE import_files (
 id TEXT PRIMARY KEY, import_id TEXT NOT NULL REFERENCES imports(id), source TEXT NOT NULL,
 relative_path TEXT NOT NULL, size INTEGER NOT NULL, sha256 TEXT NOT NULL, mime TEXT NOT NULL,
 safety_path TEXT, destination TEXT, asset_id TEXT, state TEXT NOT NULL DEFAULT 'inventoried',
 error TEXT, UNIQUE(import_id,source)
);
