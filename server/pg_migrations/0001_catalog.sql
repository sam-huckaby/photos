CREATE TABLE users(id TEXT PRIMARY KEY,email TEXT NOT NULL,password_hash TEXT NOT NULL,name TEXT NOT NULL,admin BIGINT NOT NULL DEFAULT 0);
CREATE UNIQUE INDEX users_email ON users(lower(email));
CREATE TABLE libraries(id TEXT PRIMARY KEY,name TEXT NOT NULL,created_at BIGINT NOT NULL DEFAULT (extract(epoch FROM now())::bigint));
CREATE TABLE memberships(user_id TEXT REFERENCES users(id),library_id TEXT REFERENCES libraries(id),PRIMARY KEY(user_id,library_id));
CREATE TABLE tokens(id TEXT PRIMARY KEY,hash TEXT UNIQUE NOT NULL,user_id TEXT NOT NULL REFERENCES users(id),name TEXT NOT NULL,scopes TEXT NOT NULL,library_id TEXT REFERENCES libraries(id),album_id TEXT,expires_at BIGINT NOT NULL,revoked BIGINT NOT NULL DEFAULT 0,created_at BIGINT NOT NULL DEFAULT (extract(epoch FROM now())::bigint));
CREATE TABLE assets(
 id TEXT PRIMARY KEY,library_id TEXT NOT NULL REFERENCES libraries(id),name TEXT NOT NULL,media_type TEXT NOT NULL,
 captured_at TEXT,favorite BIGINT NOT NULL DEFAULT 0,current_version BIGINT NOT NULL DEFAULT 0,deleted_at BIGINT,
 created_at BIGINT NOT NULL DEFAULT (extract(epoch FROM now())::bigint),updated_at BIGINT NOT NULL DEFAULT (extract(epoch FROM now())::bigint),
 width BIGINT,height BIGINT,duration_seconds DOUBLE PRECISION,archived BIGINT NOT NULL DEFAULT 0,
 description TEXT NOT NULL DEFAULT '',rating BIGINT NOT NULL DEFAULT 0 CHECK(rating BETWEEN 0 AND 5),
 latitude DOUBLE PRECISION CHECK(latitude BETWEEN -90 AND 90),
 longitude DOUBLE PRECISION CHECK(longitude BETWEEN -180 AND 180),location_override BIGINT NOT NULL DEFAULT 0,
 CHECK((latitude IS NULL)=(longitude IS NULL)),
 sort_key TEXT NOT NULL DEFAULT ''
);
CREATE FUNCTION asset_sort_key() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 NEW.sort_key := COALESCE(NEW.captured_at,to_char(to_timestamp(NEW.created_at) AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS"Z"'))||'|'||NEW.id;
 RETURN NEW;
END $$;
CREATE TRIGGER assets_sort BEFORE INSERT OR UPDATE OF captured_at,created_at,id ON assets FOR EACH ROW EXECUTE FUNCTION asset_sort_key();
CREATE TABLE renditions(asset_id TEXT REFERENCES assets(id),version BIGINT,state TEXT NOT NULL DEFAULT 'pending',expected_resources BIGINT NOT NULL,metadata TEXT NOT NULL DEFAULT '{}',created_at BIGINT NOT NULL DEFAULT (extract(epoch FROM now())::bigint),superseded_at BIGINT,PRIMARY KEY(asset_id,version));
CREATE TABLE resources(id TEXT PRIMARY KEY,asset_id TEXT NOT NULL REFERENCES assets(id),version BIGINT NOT NULL,role TEXT NOT NULL,name TEXT NOT NULL,mime TEXT NOT NULL,size BIGINT NOT NULL,sha256 TEXT NOT NULL,path TEXT,status TEXT NOT NULL DEFAULT 'pending',source_path TEXT,FOREIGN KEY(asset_id,version) REFERENCES renditions(asset_id,version));
CREATE TABLE uploads(id TEXT PRIMARY KEY,resource_id TEXT UNIQUE REFERENCES resources(id),"offset" BIGINT NOT NULL DEFAULT 0,created_at BIGINT NOT NULL DEFAULT (extract(epoch FROM now())::bigint));
CREATE TABLE albums(id TEXT PRIMARY KEY,library_id TEXT REFERENCES libraries(id),name TEXT NOT NULL,description TEXT NOT NULL DEFAULT '',cover_asset_id TEXT REFERENCES assets(id) DEFERRABLE INITIALLY DEFERRED,sort_order TEXT NOT NULL DEFAULT 'newest',created_at BIGINT NOT NULL DEFAULT (extract(epoch FROM now())::bigint));
CREATE TABLE album_assets(album_id TEXT REFERENCES albums(id) ON DELETE CASCADE,asset_id TEXT REFERENCES assets(id),position BIGINT NOT NULL DEFAULT 0,PRIMARY KEY(album_id,asset_id));
CREATE TABLE device_items(library_id TEXT REFERENCES libraries(id),device_id TEXT,local_id TEXT,fingerprint TEXT NOT NULL,asset_id TEXT REFERENCES assets(id),PRIMARY KEY(library_id,device_id,local_id));
CREATE TABLE changes(sequence BIGSERIAL PRIMARY KEY,library_id TEXT NOT NULL,asset_id TEXT NOT NULL,kind TEXT NOT NULL,created_at BIGINT NOT NULL DEFAULT (extract(epoch FROM now())::bigint));
CREATE TABLE jobs(id TEXT PRIMARY KEY,asset_id TEXT REFERENCES assets(id),version BIGINT NOT NULL,status TEXT NOT NULL DEFAULT 'pending',attempts BIGINT NOT NULL DEFAULT 0,error TEXT,updated_at BIGINT NOT NULL DEFAULT (extract(epoch FROM now())::bigint),UNIQUE(asset_id,version));
CREATE TABLE previews(asset_id TEXT NOT NULL,version BIGINT NOT NULL,kind TEXT NOT NULL,path TEXT NOT NULL,mime TEXT NOT NULL,size BIGINT NOT NULL,PRIMARY KEY(asset_id,version,kind));
CREATE TABLE imports(id TEXT PRIMARY KEY,source TEXT NOT NULL,state TEXT NOT NULL DEFAULT 'inventoried',created_at BIGINT NOT NULL DEFAULT (extract(epoch FROM now())::bigint));
CREATE TABLE import_files(id TEXT PRIMARY KEY,import_id TEXT REFERENCES imports(id),source TEXT NOT NULL,relative_path TEXT NOT NULL,size BIGINT NOT NULL,sha256 TEXT NOT NULL,mime TEXT NOT NULL,safety_path TEXT,destination TEXT,asset_id TEXT,state TEXT NOT NULL DEFAULT 'inventoried',error TEXT,pair_key TEXT,UNIQUE(import_id,source));
CREATE TABLE media_tickets(hash TEXT PRIMARY KEY,token_id TEXT REFERENCES tokens(id),asset_id TEXT REFERENCES assets(id),kind TEXT NOT NULL,expires_at BIGINT NOT NULL);
CREATE TABLE tags(id TEXT PRIMARY KEY,library_id TEXT REFERENCES libraries(id),name TEXT NOT NULL,UNIQUE(library_id,name));
CREATE TABLE asset_tags(asset_id TEXT REFERENCES assets(id),tag_id TEXT REFERENCES tags(id) ON DELETE CASCADE,PRIMARY KEY(asset_id,tag_id));
CREATE INDEX assets_timeline ON assets(library_id,deleted_at,sort_key DESC);
CREATE INDEX assets_coordinates ON assets(library_id,latitude,longitude) WHERE deleted_at IS NULL AND latitude IS NOT NULL;
CREATE INDEX assets_longitude ON assets(library_id,longitude) WHERE deleted_at IS NULL AND latitude IS NOT NULL;
CREATE INDEX resources_asset ON resources(asset_id,version);
CREATE INDEX resources_hash ON resources(sha256,size,status);
CREATE INDEX resources_path ON resources(path,status);
CREATE INDEX jobs_queue ON jobs(status,updated_at);
CREATE INDEX changes_library_sequence ON changes(library_id,sequence);
CREATE INDEX albums_library ON albums(library_id);
