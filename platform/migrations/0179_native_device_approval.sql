ALTER TABLE identity_app_grants ADD COLUMN approval_public_key text;
ALTER TABLE identity_app_grants ADD COLUMN pending_until timestamptz;
ALTER TABLE identity_app_grants ADD COLUMN qr_activation_hash text;

CREATE INDEX identity_app_grants_pending_expiry ON identity_app_grants(pending_until)
    WHERE pending_until IS NOT NULL;
CREATE INDEX identity_challenges_qr_owner ON identity_challenges(user_id, expires_at)
    WHERE purpose = 'native-qr-login' AND user_id IS NOT NULL;
