CREATE TABLE auth_limits(
 key TEXT PRIMARY KEY, started_at BIGINT NOT NULL,
 attempts BIGINT NOT NULL, expires_at BIGINT NOT NULL
);
CREATE INDEX auth_limits_expiry ON auth_limits(expires_at);
CREATE TABLE backup_runs(
 id TEXT PRIMARY KEY, completed_at BIGINT NOT NULL, is_full BOOLEAN NOT NULL,
 resources BIGINT NOT NULL, indexed_sources BIGINT NOT NULL
);
