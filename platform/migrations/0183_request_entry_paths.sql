-- Earlier collectors stored only the internal handler template. Keep those counts
-- and the original suffix distinct from verified client entry paths, even on cutover day.
UPDATE request_observations SET path = '入口未知' || substr(path, 5)
WHERE imported_source IS NULL AND (path LIKE '/api/v2/%' OR path LIKE '/api/v{version}/%' OR path IN (
    '/api/v1/auth/authorize', '/api/auth/register', '/api/auth/register/email/request',
    '/api/auth/register/email/confirm', '/api/market/sources', '/api/market/history', '/api/portfolio/series'
));

UPDATE request_rollups SET path = '入口未知' || substr(path, 5)
WHERE (path LIKE '/api/v2/%' OR path LIKE '/api/v{version}/%' OR path IN (
    '/api/v1/auth/authorize', '/api/auth/register', '/api/auth/register/email/request',
    '/api/auth/register/email/confirm', '/api/market/sources', '/api/market/history', '/api/portfolio/series'
));
