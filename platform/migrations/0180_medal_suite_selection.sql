ALTER TABLE site_settings DROP CONSTRAINT site_settings_check;
UPDATE site_settings
SET settings = jsonb_set(settings, '{medalSuite}', '"03"'), revision = revision + 1
WHERE settings ? 'medalSuite' AND (settings->>'medalSuite' IN ('03', '23')) IS NOT TRUE;
ALTER TABLE site_settings ADD CONSTRAINT site_settings_check CHECK(
 jsonb_typeof(settings)='object' AND settings-ARRAY['appDisplayIcon','appDisplayName','assetAnalysisOrder','assetMarketOrder','domain','footerDesc','holdingColumns','homeNav','homepageBg','ico','indicesOrder','loginSideImage','logoFont','logoText','marketBadges','marketBadgesVisible','marketLabels','markets','medalSuite','mobileNavigationOrder','pwaIcon','siteLogo','stockIconCdn','tabs','title']='{}'::jsonb);
ALTER TABLE site_settings ADD CONSTRAINT site_settings_medal_suite_check CHECK (
    NOT settings ? 'medalSuite' OR (settings->>'medalSuite' IN ('03', '23')) IS TRUE
);
