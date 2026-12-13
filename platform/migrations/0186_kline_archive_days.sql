-- Daily archive receipts contain coverage counts only. OHLC and source evidence
-- stay in their existing licensed tables.
CREATE TABLE kline_archive_days (
 owner_id text NOT NULL,
 source_revision uuid NOT NULL,
 market text NOT NULL,
 code text NOT NULL,
 archive_day date NOT NULL,
 collected_at timestamptz NOT NULL,
 day_count integer NOT NULL,
 week_count integer NOT NULL,
 month_count integer NOT NULL,
 year_count integer NOT NULL,
 PRIMARY KEY(owner_id,source_revision,archive_day,market,code),
 FOREIGN KEY(owner_id,source_revision,market,code)
  REFERENCES kline_items(owner_id,source_revision,market,code) ON DELETE CASCADE
);

CREATE INDEX kline_archived_items ON kline_items(owner_id,source_revision,last_collected DESC,market,code)
 WHERE day_count>0 AND NOT identity_conflict AND last_collected IS NOT NULL;
