ALTER TABLE identity_app_refresh_tokens
 ADD COLUMN rotation_attempt_hash text,
 ADD COLUMN rotation_receipt bytea;

-- Scope recovery to the latest rotation for each grant. Older rows retain
-- only the hash, so the exact stale request can fail without revoking a newer pair.
CREATE UNIQUE INDEX identity_app_refresh_latest_receipt
 ON identity_app_refresh_tokens(grant_id) WHERE rotation_receipt IS NOT NULL;
