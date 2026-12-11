ALTER TABLE libraries ADD COLUMN owner_id TEXT REFERENCES users(id);
-- Existing single-member libraries have an unambiguous owner. Do not guess an
-- owner for any manually shared legacy library; that requires operator review.
UPDATE libraries l SET owner_id=(SELECT min(user_id) FROM memberships m WHERE m.library_id=l.id)
 WHERE (SELECT count(*) FROM memberships m WHERE m.library_id=l.id)=1;
CREATE TABLE library_sources(
 id TEXT PRIMARY KEY,library_id TEXT NOT NULL REFERENCES libraries(id),path TEXT UNIQUE NOT NULL,
 device BIGINT NOT NULL,inode BIGINT NOT NULL,created_at BIGINT NOT NULL
);
ALTER TABLE assets ADD COLUMN source_id TEXT REFERENCES library_sources(id);
ALTER TABLE assets ADD COLUMN file_state TEXT NOT NULL DEFAULT 'ready';
CREATE TABLE library_ingests(
 id TEXT PRIMARY KEY,sequence BIGSERIAL,source_id TEXT NOT NULL REFERENCES library_sources(id),
 phase TEXT NOT NULL DEFAULT 'scan',state TEXT NOT NULL DEFAULT 'queued',
 error TEXT,created_at BIGINT NOT NULL,updated_at BIGINT NOT NULL
);
CREATE UNIQUE INDEX source_active_ingest ON library_ingests(source_id) WHERE state NOT IN ('done','cancelled');
CREATE TABLE index_files(
 id TEXT PRIMARY KEY,run_id TEXT NOT NULL REFERENCES library_ingests(id),
 path TEXT NOT NULL,relative_path TEXT NOT NULL,size BIGINT NOT NULL,mime TEXT NOT NULL,
 state TEXT NOT NULL DEFAULT 'pending',error TEXT,UNIQUE(run_id,relative_path)
);
CREATE TABLE indexed_paths(
 source_id TEXT REFERENCES library_sources(id),relative_path TEXT NOT NULL,
 asset_id TEXT UNIQUE NOT NULL REFERENCES assets(id),PRIMARY KEY(source_id,relative_path)
);
CREATE TABLE source_operations(
 id TEXT PRIMARY KEY,asset_id TEXT NOT NULL REFERENCES assets(id),operation TEXT NOT NULL,
 state TEXT NOT NULL DEFAULT 'pending',error TEXT,created_at BIGINT NOT NULL
);
CREATE UNIQUE INDEX active_source_operation ON source_operations(asset_id) WHERE state IN ('pending','failed');
CREATE TABLE source_moves(
 id TEXT PRIMARY KEY,operation_id TEXT NOT NULL REFERENCES source_operations(id),resource_id TEXT NOT NULL REFERENCES resources(id),
 from_path TEXT NOT NULL,to_path TEXT NOT NULL,sha256 TEXT NOT NULL,state TEXT NOT NULL DEFAULT 'pending'
);
CREATE INDEX indexing_queue ON library_ingests(state,created_at);
CREATE INDEX indexing_files_queue ON index_files(run_id,state);
