ALTER TABLE assets ADD COLUMN width INTEGER;
ALTER TABLE assets ADD COLUMN height INTEGER;
ALTER TABLE assets ADD COLUMN duration_seconds REAL;
-- Populate the new summary fields through the bounded worker, not expensive
-- per-request JSON parsing. This development migration rebuilds derived previews.
UPDATE jobs SET status='pending',error=NULL WHERE status='done';
CREATE INDEX assets_timeline ON assets(
 library_id,deleted_at,
 (COALESCE(captured_at,strftime('%Y-%m-%dT%H:%M:%SZ',created_at,'unixepoch'))||'|'||id) DESC
);
CREATE INDEX resources_hash ON resources(sha256,size,status);
CREATE INDEX resources_shared_path ON resources(path,status);
CREATE INDEX jobs_queue ON jobs(status,updated_at);
CREATE INDEX changes_library_sequence ON changes(library_id,sequence);
CREATE INDEX albums_library ON albums(library_id);
