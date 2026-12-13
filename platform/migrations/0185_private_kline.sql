-- Scheduling metadata only. Originals, bars and coverage stay in the licensed owner tables.
ALTER TABLE market_demands DROP CONSTRAINT market_demands_origin_check;
ALTER TABLE market_demands ADD CONSTRAINT market_demands_origin_check
 CHECK(origin IN ('client','price.alert','portfolio.daily','portfolio.latest','kline.archive'));

CREATE TABLE kline_plans (
 owner_id text PRIMARY KEY, source_revision uuid NOT NULL,
 revision bigint NOT NULL DEFAULT 1, enabled boolean NOT NULL DEFAULT false,
 opportunistic boolean NOT NULL DEFAULT true, expand_catalog boolean NOT NULL DEFAULT true,
 start_minute integer NOT NULL DEFAULT 510 CHECK(start_minute BETWEEN 0 AND 1439),
 duration integer NOT NULL DEFAULT 30 CHECK(duration BETWEEN 5 AND 180),
 daily_limit integer CHECK(daily_limit BETWEEN 0 AND 10000),
 reserve integer NOT NULL DEFAULT 20 CHECK(reserve BETWEEN 0 AND 10000),
 next_tick timestamptz NOT NULL DEFAULT now(), next_seed timestamptz NOT NULL DEFAULT now(),
 directory_checks jsonb NOT NULL DEFAULT '{}', quota_at timestamptz, quota_used integer, quota_left integer,
 state text NOT NULL DEFAULT 'waiting', last_run timestamptz,
 FOREIGN KEY(owner_id,source_revision) REFERENCES market_source_configs(owner_id,revision)
);
CREATE TABLE kline_items (
 owner_id text NOT NULL, source_revision uuid NOT NULL, market text NOT NULL CHECK(market IN ('US','HK','CN')),
 code text NOT NULL, name text NOT NULL DEFAULT '', provider_id text, identity_conflict boolean NOT NULL DEFAULT false,
 priority smallint NOT NULL DEFAULT 4 CHECK(priority BETWEEN 0 AND 4),
 on_demand boolean NOT NULL DEFAULT false, requested_at timestamptz, checked_at timestamptz,
 next_due timestamptz NOT NULL DEFAULT now(), last_attempt timestamptz, admitted_on date,
 listing_day date, data_bytes bigint NOT NULL DEFAULT 0, last_collected timestamptz,
 first_day date, last_day date, day_count integer NOT NULL DEFAULT 0,
 gaps date[] NOT NULL DEFAULT '{}', state text NOT NULL DEFAULT 'waiting',
 stream_id uuid, generation bigint, failures int NOT NULL DEFAULT 0, last_issue text,
 PRIMARY KEY(owner_id,source_revision,market,code),
 FOREIGN KEY(owner_id,source_revision) REFERENCES market_source_configs(owner_id,revision),
 FOREIGN KEY(owner_id,stream_id) REFERENCES market_streams(owner_id,id)
);
CREATE INDEX kline_due ON kline_items(owner_id,source_revision,priority,next_due);
CREATE UNIQUE INDEX kline_one_active ON kline_items(owner_id) WHERE stream_id IS NOT NULL;
CREATE INDEX kline_admitted ON kline_items(owner_id,admitted_on) WHERE admitted_on IS NOT NULL;

-- Calendar dates only. A missing annual Fire calendar must not stop the archive in January.
CREATE TABLE kline_calendars (
 owner_id text NOT NULL, source_revision uuid NOT NULL, market text NOT NULL CHECK(market IN ('US','HK','CN')),
 since_day date, through_day date, trading_days date[] NOT NULL DEFAULT '{}', retry_at timestamptz NOT NULL,
 PRIMARY KEY(owner_id,source_revision,market),
 FOREIGN KEY(owner_id,source_revision) REFERENCES market_source_configs(owner_id,revision)
);

-- One collection source per Fire installation. Pausing collection retains read access.
CREATE UNIQUE INDEX kline_site_plan ON kline_plans ((true));
