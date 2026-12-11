-- The database administrator installs pgvector; disabled servers need not load a model.
CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public;
CREATE TABLE visual_settings(
 library_id TEXT PRIMARY KEY REFERENCES libraries(id),
 enabled BOOLEAN NOT NULL DEFAULT false,
 paused BOOLEAN NOT NULL DEFAULT false,
 backfill_pending BOOLEAN NOT NULL DEFAULT false,
 backfill_after TEXT NOT NULL DEFAULT '',
 model_key TEXT NOT NULL,
 updated_at BIGINT NOT NULL
);
CREATE TABLE visual_jobs(
 asset_id TEXT NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
 version BIGINT NOT NULL,
 model_key TEXT NOT NULL,
 generation BIGINT NOT NULL DEFAULT 1,
 status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','running','done','failed')),
 attempts BIGINT NOT NULL DEFAULT 0,
 error TEXT,
 updated_at BIGINT NOT NULL DEFAULT 0,
 PRIMARY KEY(asset_id,version,model_key)
);
CREATE INDEX visual_jobs_queue ON visual_jobs(status,updated_at);
CREATE TABLE visual_embeddings(
 asset_id TEXT NOT NULL,
 version BIGINT NOT NULL,
 model_key TEXT NOT NULL,
 generation BIGINT NOT NULL,
 preview_sha256 TEXT NOT NULL,
 embedding public.vector(512) NOT NULL,
 updated_at BIGINT NOT NULL,
 PRIMARY KEY(asset_id,version,model_key),
 FOREIGN KEY(asset_id,version,model_key) REFERENCES visual_jobs(asset_id,version,model_key) ON DELETE CASCADE
);
-- Exact cosine search initially: filter permissions BEFORE ranking, with no ANN
-- recall loss for small libraries or highly selective album/token filters.
CREATE FUNCTION visual_preview_changed() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF TG_OP = 'DELETE' THEN
  IF OLD.kind = 'preview' THEN
   DELETE FROM visual_jobs WHERE asset_id=OLD.asset_id AND version=OLD.version;
  END IF;
  RETURN OLD;
 END IF;
 IF NEW.kind = 'preview' THEN
  -- Serialize with opt-in before the following statement takes its snapshot.
  -- Otherwise a long-running producer could miss both the new gate and backfill.
  PERFORM id FROM libraries WHERE id=(SELECT library_id FROM assets WHERE id=NEW.asset_id) FOR KEY SHARE;
  INSERT INTO visual_jobs(asset_id,version,model_key)
   SELECT a.id,a.current_version,s.model_key FROM assets a
   JOIN visual_settings s ON s.library_id=a.library_id
   WHERE a.id=NEW.asset_id AND a.current_version=NEW.version
    AND a.media_type='photo' AND a.deleted_at IS NULL AND a.file_state='ready'
   ON CONFLICT(asset_id,version,model_key) DO UPDATE
    SET generation=visual_jobs.generation+1,status='pending',attempts=0,error=NULL;
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER visual_preview_change AFTER INSERT OR UPDATE OR DELETE ON previews
 FOR EACH ROW EXECUTE FUNCTION visual_preview_changed();
CREATE FUNCTION visual_asset_changed() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 PERFORM id FROM libraries WHERE id=NEW.library_id FOR KEY SHARE;
 INSERT INTO visual_jobs(asset_id,version,model_key)
  SELECT NEW.id,NEW.current_version,s.model_key FROM visual_settings s
  WHERE s.library_id=NEW.library_id AND NEW.media_type='photo'
   AND NEW.current_version>0 AND NEW.deleted_at IS NULL AND NEW.file_state='ready'
   AND EXISTS(SELECT 1 FROM previews p WHERE p.asset_id=NEW.id AND p.version=NEW.current_version AND p.kind='preview')
  ON CONFLICT DO NOTHING;
 RETURN NEW;
END $$;
CREATE TRIGGER visual_asset_change AFTER UPDATE OF current_version,file_state,deleted_at ON assets
 FOR EACH ROW EXECUTE FUNCTION visual_asset_changed();
