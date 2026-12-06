ALTER TABLE market_demands DROP CONSTRAINT market_demands_origin_check;
ALTER TABLE market_demands ADD CONSTRAINT market_demands_origin_check
    CHECK (origin IN ('client','price.alert','portfolio.daily','portfolio.latest'));
