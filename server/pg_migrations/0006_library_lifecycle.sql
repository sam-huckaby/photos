ALTER TABLE libraries ADD COLUMN state TEXT NOT NULL DEFAULT 'active'
 CHECK(state IN ('active','transferring','deleting','removed'));
ALTER TABLE libraries ADD COLUMN empty_indexed BOOLEAN NOT NULL DEFAULT false;
ALTER TABLE assets ADD COLUMN purged_at BIGINT;
ALTER TABLE assets ADD COLUMN purge_error TEXT;
ALTER TABLE assets ADD COLUMN purge_retry_at BIGINT NOT NULL DEFAULT 0;
ALTER TABLE library_sources ADD COLUMN retired BOOLEAN NOT NULL DEFAULT false;
ALTER TABLE library_sources DROP CONSTRAINT library_sources_path_key;
CREATE UNIQUE INDEX active_source_path ON library_sources(path) WHERE NOT retired;
CREATE TABLE library_operations(
 id TEXT PRIMARY KEY,library_id TEXT NOT NULL REFERENCES libraries(id),
 mode TEXT NOT NULL CHECK(mode IN ('transfer','delete')),
 destination_id TEXT REFERENCES libraries(id),
 state TEXT NOT NULL CHECK(state IN ('transferring','trashing','waiting','restoring','done','cancelled')),
 error TEXT,created_at BIGINT NOT NULL,updated_at BIGINT NOT NULL
);
CREATE UNIQUE INDEX library_pending_operation ON library_operations(library_id)
 WHERE state NOT IN ('done','cancelled');
CREATE TABLE library_operation_assets(
 operation_id TEXT REFERENCES library_operations(id),asset_id TEXT REFERENCES assets(id),
 state TEXT NOT NULL DEFAULT 'pending',PRIMARY KEY(operation_id,asset_id)
);
-- An unlink intent survives a crash between filesystem removal and catalog commit.
CREATE TABLE resource_purges(
 resource_id TEXT PRIMARY KEY REFERENCES resources(id),path TEXT NOT NULL,
 sha256 TEXT NOT NULL,created_at BIGINT NOT NULL
);
CREATE TABLE indexed_purge_requests(
 asset_id TEXT PRIMARY KEY REFERENCES assets(id),created_at BIGINT NOT NULL
);
CREATE TABLE lifecycle_health(
 id BIGINT PRIMARY KEY CHECK(id=1),checked_at BIGINT,error TEXT
);
CREATE INDEX managed_trash_expiry ON assets(deleted_at) WHERE source_id IS NULL AND purged_at IS NULL;
