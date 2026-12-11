ALTER TABLE import_files ADD COLUMN pair_key TEXT;
CREATE TABLE IF NOT EXISTS media_tickets (
 hash TEXT PRIMARY KEY, token_id TEXT NOT NULL REFERENCES tokens(id),
 asset_id TEXT NOT NULL REFERENCES assets(id), kind TEXT NOT NULL, expires_at INTEGER NOT NULL
);
