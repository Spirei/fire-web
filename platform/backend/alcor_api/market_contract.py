"""Market identities and actual source facts; no source IO, scheduling or inferred OHLC."""

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation, localcontext
from zoneinfo import ZoneInfo

MARKETS = ("US", "HK", "CN", "JP", "KR", "SG", "ASSET")
FUTU_LIVE_MARKETS = ("US", "HK", "CN")
ZONES = {
    "US": "America/New_York",
    "HK": "Asia/Hong_Kong",
    "CN": "Asia/Shanghai",
    "JP": "Asia/Tokyo",
    "KR": "Asia/Seoul",
    "SG": "Asia/Singapore",
    "ASSET": "UTC",
}
CURRENCIES = {"US": "USD", "HK": "HKD", "CN": "CNY", "JP": "JPY", "KR": "KRW", "SG": "SGD", "ASSET": "USD"}


def canonical(value):
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError("non_finite")
        return str(value)
    if value is None or isinstance(value, (str, int, bool)):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, (list, tuple)):
        return "[" + ",".join(canonical(item) for item in value) + "]"
    if isinstance(value, dict) and all(isinstance(key, str) for key in value):
        return (
            "{"
            + ",".join(
                json.dumps(key, ensure_ascii=False) + ":" + canonical(value[key]) for key in sorted(value)
            )
            + "}"
        )
    raise ValueError("exact_json_required")


def digest(value):
    return hashlib.sha256(value if isinstance(value, bytes) else canonical(value).encode()).hexdigest()


def code(market, raw):
    if market not in MARKETS or not isinstance(raw, str):
        raise ValueError("security_invalid")
    value = raw.strip().upper()
    if market == "US":
        value = re.sub(r"\.(AM|N|OQ|PS|K)$", "", value)
    elif market == "HK" and value.isascii() and value.isdigit():
        value = value.lstrip("0").zfill(5)
    elif market == "CN" and value.isascii() and value.isdigit():
        value = value.zfill(6)
    elif market == "JP":
        value = re.sub(r"\.T$", "", value)
    elif market == "KR":
        value = re.sub(r"\.(KS|KQ)$", "", value)
    if not re.fullmatch(r"[A-Z0-9._-]{1,40}", value):
        raise ValueError("security_invalid")
    return value


def public_items(items):
    values = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        try:
            market = item["market"]
            symbol = code(market, item["code"])
        except (ValueError, KeyError, TypeError):
            continue
        key = json.dumps([market, symbol], separators=(",", ":"))
        values[key] = {"id": key, "market": market, "code": symbol}
    return list(values.values())


def number(raw, *, positive=False, signed=False):
    if isinstance(raw, bool) or not isinstance(raw, (str, int, float, Decimal)):
        raise TypeError("observed_number_required")
    try:
        value = Decimal(str(raw))
    except InvalidOperation as exc:
        raise ValueError("invalid_number") from exc
    if (
        not value.is_finite()
        or len(value.as_tuple().digits) > 64
        or abs(value.adjusted()) > 64
        or (value <= 0 if positive else value < 0 and not signed)
    ):
        raise ValueError("invalid_number")
    return value


def source_time(value, timezone):
    """Reject DST ambiguity/nonexistence unless the source supplied an actual offset."""
    if not isinstance(value, str):
        raise TypeError("source_time_required")
    try:
        stamp = datetime.fromisoformat(value)
        zone = ZoneInfo(timezone)
    except (ValueError, KeyError) as exc:
        raise ValueError("source_time_invalid") from exc
    if stamp.tzinfo is not None:
        return stamp.astimezone(UTC)
    candidates = {
        stamp.replace(tzinfo=zone, fold=fold).astimezone(UTC)
        for fold in (0, 1)
        if stamp.replace(tzinfo=zone, fold=fold).astimezone(UTC).astimezone(zone).replace(tzinfo=None)
        == stamp
    }
    if len(candidates) != 1:
        raise ValueError("source_local_time_ambiguous_or_nonexistent")
    return candidates.pop()


@dataclass(frozen=True)
class Query:
    kind: str
    market: str
    code: str
    frame: str = "latest"
    adjust: str = "none"
    session: str = "REGULAR"
    instrument: str = "equity"
    start: str | None = None
    through: str | None = None

    def validate(self):
        if self.kind not in {"latest", "bars", "price_series"} or self.code != code(self.market, self.code):
            raise ValueError("query_invalid")
        if (
            self.frame not in {"latest", "minute", "day", "week", "month", "quarter", "year"}
            or self.adjust not in {"none", "qfq", "hfq"}
            or self.session not in {"REGULAR", "ALL", "PRE", "AFTER", "OVERNIGHT"}
            or self.instrument not in {"equity", "index", "asset"}
        ):
            raise ValueError("query_semantics_invalid")
        if self.kind == "latest":
            if (
                self.frame != "latest"
                or self.adjust != "none"
                or self.start is not None
                or self.through is not None
            ):
                raise ValueError("latest_not_history")
        else:
            try:
                begin, end = date.fromisoformat(self.start), date.fromisoformat(self.through)
            except (ValueError, TypeError) as exc:
                raise ValueError("explicit_history_window_required") from exc
            if begin > end or (end - begin).days > 366 * 15 or self.frame == "latest":
                raise ValueError("history_window_invalid")
            if self.kind == "price_series" and self.adjust != "none":
                raise ValueError("price_series_has_no_corporate_adjustment_claim")
        return self


def series_fingerprint(query):
    from dataclasses import asdict

    return digest({key: value for key, value in asdict(query).items() if key not in {"start", "through"}})


def snapshot_metrics(row):
    """Observed SDK metrics only; equity-only values require its explicit validity marker."""
    value = row.get("equity_valid")
    valid = (
        value
        if type(value) is bool
        else value.lower() == "true"
        if isinstance(value, str) and value.lower() in ("true", "false")
        else None
    )
    result = {"equityValid": valid} if valid is not None else {}
    trust = row.get('trust_valid')
    trust_valid = trust if type(trust) is bool else trust.lower() == 'true' if isinstance(trust, str) and trust.lower() in ('true', 'false') else None
    if trust_valid is not None:
        result['fundValid'] = trust_valid
    if trust_valid is True:
        # The provider's fund units/AUM are separate from equity issued shares and market cap.
        for source, field in (('trust_outstanding_units', 'fundUnits'), ('trust_aum', 'fundAssetsUnderManagement'),
                              ('trust_netAssetValue', 'fundNetAssetValue')):
            if row.get(source) is not None:
                try:
                    result[field] = str(number(row[source], positive=True))
                except (ValueError, TypeError, OverflowError):
                    pass
    fields = [
        ("turnover_rate", "turnover", False, False),
        ("amplitude", "amplitude", False, False),
        ("volume_ratio", "volumeRatio", False, False),
        ("avg_price", "averagePrice", True, False),
        ("highest52weeks_price", "weekHigh", True, False),
        ("lowest52weeks_price", "weekLow", True, False),
    ]
    if valid is True:
        fields += [
            ("total_market_val", "marketCap", True, False),
            ("circular_market_val", "circularMarketVal", True, False),
            ("issued_shares", "totalShares", True, False),
            ("outstanding_shares", "floatShares", True, False),
            ("dividend_ratio_ttm", "dividendYieldTtm", False, False),
            ("dividend_ttm", "dividendTtm", False, False),
            ("earning_per_share", "earningPerShare", False, True),
            ("pe_ttm_ratio", "peTtm", False, True),
            ("pe_ratio", "peRatio", False, True),
            ("pb_ratio", "pb", False, True),
        ]
    for source, target, positive, signed in fields:
        if row.get(source) is None:
            continue
        try:
            metric = number(row[source], positive=positive, signed=signed)
            if signed and metric == 0 and target in ("peTtm", "peRatio", "pb"):
                continue
            result[target] = str(metric)
        except (ValueError, TypeError, OverflowError):
            continue
    if "earningPerShare" in result:
        result["earningPerSharePeriod"] = "unspecified"
    if (
        "weekHigh" in result
        and "weekLow" in result
        and Decimal(result["weekHigh"]) < Decimal(result["weekLow"])
    ):
        result.pop("weekHigh")
        result.pop("weekLow")
    if "peTtm" in result:
        result.update(pe=result["peTtm"], peBasis="pe_ttm_ratio")
    elif "peRatio" in result:
        result.update(pe=result["peRatio"], peBasis="pe_ratio")
    return result



def price_changes(price, previous, basis):
    with localcontext() as context:
        context.prec = 160
        change = price - previous
        return {"prevClose": str(previous), "change": str(change),
                "changePct": str(change / previous * 100), "changeBasis": basis}


def session_stats(row, session):
    """Never substitute regular volume, value or OHLC for an extended session."""
    prefix = {"PRE": "pre_", "AFTER": "after_", "OVERNIGHT": "overnight_"}.get(session, "")
    result = {}
    for key, field in (("open_price", "open"), ("high_price", "high"), ("low_price", "low"),
                       ("volume", "volume"), ("turnover", "amount")):
        try:
            result[field] = str(number(row.get(prefix + key), positive=field in ("open", "high", "low")))
        except (TypeError, ValueError):
            continue
    return result


def latest_snapshot(row, query, stamp):
    # Derived baselines/ratios must not truncate a provider observation to Decimal's default 28 digits.
    with localcontext() as context:
        context.prec = 160
        return _latest_snapshot(row, query, stamp)


def _latest_snapshot(row, query, stamp):
    """Select a source field, never relabel regular prices as an extended session."""
    requested = query.session
    if requested == 'ALL' or requested != 'REGULAR' and query.market != 'US':
        raise ValueError('latest_session_not_supported')
    prefix = {'PRE':'pre','AFTER':'after','OVERNIGHT':'overnight'}.get(requested)
    local = stamp.astimezone(ZoneInfo(ZONES[query.market]))
    minute = local.hour * 60 + local.minute
    if prefix and not ({'PRE':240 <= minute < 570, 'AFTER':960 < minute < 1200,
                        'OVERNIGHT':minute >= 1200 or minute < 240}[requested]):
        raise ValueError('snapshot_update_outside_requested_session')
    price = number(row.get(prefix + '_price' if prefix else 'last_price'), positive=True)
    result = {'price':str(price),'name':row.get('name') if isinstance(row.get('name'),str) else '',
              'session':requested if prefix else 'UNKNOWN','requestedSession':requested,
              'priceField':prefix + '_price' if prefix else 'last_price',
              'cached':None,'providerCacheState':'unknown',
              'sourceTimestampAuthority':'snapshot_update_time_not_individual_extended_trade_time' if prefix else 'snapshot_update_time_not_individual_trade_time',
              'sessionWindowAuthority':'source_snapshot_local_clock_window_not_verified_trading_calendar',
              'individualSessionTradeTimeKnown':False,
              'priceNumberAuthority':'sdk_scalar_decimal_text_not_wire_precision',
              'prevClose':None,'change':None,'changePct':None}
    def optional(source, target, *, positive=False, signed=False):
        if row.get(source) is not None:
            try:
                result[target] = str(number(row[source],positive=positive,signed=signed))
            except (ValueError,TypeError,OverflowError):
                pass
    result.update(session_stats(row, requested))
    optional('prev_close_price','regularPrevClose',positive=True)
    if prefix:
        optional(prefix+'_change_val','providerSessionChange',signed=True)
        optional(prefix+'_change_rate','providerSessionChangePct',signed=True)
        if requested in ('PRE','OVERNIGHT'):
            delta = result.get('providerSessionChange')
            if delta is None:
                # An older regular baseline is not proof of this extended cycle.
                raise ValueError('extended_session_baseline_unknown')
            previous = price - Decimal(delta)
            if previous <= 0:
                raise ValueError('extended_session_baseline_invalid')
            result.update(prevClose=str(previous),change=delta,
                          changePct=str(Decimal(delta)/previous*100),
                          changeBasis='source_session_price_minus_source_session_change')
        elif 'regularPrevClose' in result:
            result.update(price_changes(price, Decimal(result['regularPrevClose']), 'extended_price_vs_regular_previous_close'))
    elif 'regularPrevClose' in result:
        result.update(price_changes(price, Decimal(result['regularPrevClose']), 'last_price_vs_source_prev_close'))
    # Source instrument identity is explicit; OTC/underlying classification is never guessed from ticker.
    for source,target in (('stock_owner','underlyingSymbol'),('sec_status','securityStatus')):
        if isinstance(row.get(source),str) and row[source]:
            result[target] = row[source]
    for source,target in (('suspension','suspended'),('equity_valid','equityValid'),('index_valid','indexValid'),
                          ('trust_valid','fundValid'),('wrt_valid','warrantValid'),('option_valid','optionValid')):
        if type(row.get(source)) is bool:
            result[target] = row[source]
    optional('price_spread','priceSpread',positive=True)
    optional('lot_size','lotSize',positive=True)
    result['otc'] = None
    return result


def futu_extended_clock(stamp, session, *, minute_sample=False):
    local = stamp.astimezone(ZoneInfo(ZONES["US"]))
    minute = local.hour * 60 + local.minute
    if session == "PRE":
        return 240 <= minute < 570
    if session == "OVERNIGHT":
        return minute >= 1200 or minute < 240
    if session == "AFTER":
        # A provider minute stamped 16:00 can still be the regular close.
        return 960 < minute < 1200 or (
            minute == 960 and not minute_sample and bool(local.second or local.microsecond)
        )
    return False


def latest_trade(payload, query, symbol, row, snapshot_at, observed_at):
    ticks = payload.get("tradeTicks")
    if not isinstance(ticks, list) or not 1 <= len(ticks) <= 4 or observed_at is None:
        raise ValueError("source_individual_trade_unavailable")
    candidates = []
    for tick in ticks:
        if (not isinstance(tick, dict) or tick.get("code") != symbol
                or tick.get("type") not in ("AUTO_MATCH", "ODD_LOT")
                or type(tick.get("sequence")) is not int or tick["sequence"] < 0):
            continue
        try:
            stamp = source_time(tick.get("time"), ZONES["US"])
            price = number(tick.get("price"), positive=True)
        except (TypeError, ValueError):
            continue
        if stamp <= observed_at + timedelta(seconds=5) and futu_extended_clock(stamp, query.session):
            candidates.append((stamp, tick["sequence"], price))
    if not candidates:
        raise ValueError("source_individual_trade_unavailable")
    key = max(item[:2] for item in candidates)
    prices = {item[2] for item in candidates if item[:2] == key}
    if len(prices) != 1:
        raise ValueError("source_individual_trade_ambiguous")
    stamp, sequence = key
    price = prices.pop()
    anchor = {"at": stamp.isoformat(), "session": query.session, "prevClose": row.get("last_price")}
    regular = futu_regular_close(row, snapshot_at, anchor)
    if regular is not None:
        baseline = Decimal(regular["price"])
    elif (query.session == "AFTER" and snapshot_at <= observed_at + timedelta(seconds=5)
          and futu_extended_clock(snapshot_at, "AFTER")
          and snapshot_at.astimezone(ZoneInfo(ZONES["US"])).date() == stamp.astimezone(ZoneInfo(ZONES["US"])).date()):
        baseline = number(row.get("prev_close_price"), positive=True)
    else:
        # The same provider session's minute data can carry a verified baseline
        # even when the snapshot has moved on to another trading day.
        minute = latest_realtime(payload, query, symbol, observed_at)
        def trading_day(when):
            local = when.astimezone(ZoneInfo(ZONES["US"]))
            return local.date() + timedelta(days=query.session == "OVERNIGHT" and local.hour >= 20)

        if trading_day(source_time(minute["at"], ZONES["US"])) != trading_day(stamp):
            raise ValueError("source_trade_baseline_unavailable")
        baseline = number(minute["prevClose"], positive=True)
    with localcontext() as context:
        context.prec = 160
        change = price - baseline
        return {
            "at": stamp.isoformat(), "name": str(row.get("name") or ""),
            "price": str(price), "prevClose": str(baseline),
            "change": str(change), "changePct": str(change / baseline * 100),
            "session": query.session, "requestedSession": query.session,
            "priceField": "ticker.price", "tradeSequence": sequence,
            "sourceTimestampAuthority": "provider_individual_trade_clock",
            "individualSessionTradeTimeKnown": True,
            "rangeBasis": "individual_trade_not_whole_session_range",
            "cached": None, "providerCacheState": "unknown",
        }


def latest_realtime(payload,query,symbol,observed_at=None):
    if query.market!='US' or query.session not in ('PRE','AFTER','OVERNIGHT'):
        raise ValueError('source_extended_clock_unavailable')
    rows=payload.get('realTimeRecords')
    if not isinstance(rows,list) or not 1<=len(rows)<=4:
        raise ValueError('source_extended_clock_unavailable')
    # The caller supplies the immutable transport observation clock, including
    # on replay. Never consult wall time or use it as the source trade time.
    if (len(rows)>1 and observed_at is None
            or observed_at is not None and (not isinstance(observed_at,datetime) or observed_at.tzinfo is None)):
        raise ValueError('source_observation_clock_required')
    candidates=[]
    for row in rows:
        try:
            if not isinstance(row,dict) or row.get('code')!=symbol or row.get('is_blank') is not False:
                continue
            stamp=source_time(row.get('time'),ZONES['US'])
            if not futu_extended_clock(stamp, query.session, minute_sample=True):
                continue
            if observed_at is not None and stamp>observed_at+timedelta(seconds=5):
                continue
            price=number(row.get('cur_price'),positive=True);baseline=number(row.get('last_close'),positive=True)
            candidates.append((stamp,row,price,baseline))
        except (ValueError,TypeError,KeyError):
            continue
    if not candidates:raise ValueError('source_extended_clock_unavailable')
    stamp=max(candidate[0] for candidate in candidates)
    newest=[candidate for candidate in candidates if candidate[0]==stamp]
    if len({(candidate[2],candidate[3]) for candidate in newest})!=1:
        raise ValueError('source_extended_same_time_ambiguous')
    stamp,row,price,baseline=newest[0]
    with localcontext() as context:
        context.prec=160
        change=price-baseline
        result={'at':stamp.isoformat(),'name':row.get('name') if isinstance(row.get('name'),str) else '',
            'price':str(price),'prevClose':str(baseline),'change':str(change),'changePct':str(change/baseline*100),
            'session':query.session,'requestedSession':query.session,'priceField':'rt_data.cur_price',
            'baselineField':'rt_data.last_close','changeBasis':'source_minute_price_vs_same_time_frame_last_close',
            'sourceTimestampAuthority':'provider_real_time_minute_clock','individualSessionTradeTimeKnown':False,
            'sessionWindowAuthority':'source_minute_local_clock_window_not_verified_trading_calendar',
            'rangeBasis':'source_minute_point_not_whole_session_range','sourceBlank':False,
            'cached':None,'providerCacheState':'unknown','priceNumberAuthority':'sdk_scalar_decimal_text_not_wire_precision'}
    return result


def futu_regular_close(row, snapshot_time, extended):
    """Keep the provider's verified regular close beside the extended tick."""
    zone = ZoneInfo(ZONES['US'])
    regular = snapshot_time.astimezone(zone)
    tick = datetime.fromisoformat(extended['at']).astimezone(zone)
    session = extended['session']
    expected_date = tick.date()
    if session == 'PRE' or session == 'OVERNIGHT' and tick.hour < 4:
        expected_date -= timedelta(days=1)
    if session != 'AFTER':
        expected_date -= timedelta(days=max(0, expected_date.weekday() - 4))
    if (
        regular.weekday() >= 5 or regular.date() != expected_date or regular >= tick
        or (regular.hour, regular.minute, regular.second) not in ((15, 59, 59), (16, 0, 0))
    ):
        return None
    try:
        price = number(row.get('last_price'), positive=True)
        if price != number(extended['prevClose'], positive=True):
            return None
    except (ValueError, TypeError, KeyError, OverflowError):
        return None
    result = {'price': str(price), 'time': snapshot_time.isoformat()}
    for source, target in (('prev_close_price', 'previousClose'), ('open_price', 'open'),
                           ('high_price', 'high'), ('low_price', 'low')):
        try:
            result[target] = str(number(row.get(source), positive=True))
        except (ValueError, TypeError, OverflowError):
            continue
    values = [Decimal(result[key]) for key in ('price', 'open') if key in result]
    if (
        'high' in result and Decimal(result['high']) < max(values)
        or 'low' in result and Decimal(result['low']) > min(values)
    ):
        for key in ('open', 'high', 'low'):
            result.pop(key, None)
    return result


def futu_tick_details(row, market, session, stamp, price, snapshot_at):
    """Match a real trade to a snapshot without assigning its clock to the trade."""
    from .market_sessions import us_trade_session

    zone = ZoneInfo(ZONES[market])
    local, updated = stamp.astimezone(zone), snapshot_at.astimezone(zone)
    same_day = local.date() == updated.date()
    if session == "REGULAR":
        if not same_day:
            return {}
        fields = session_stats(row, session)
    else:
        # The main snapshot clock can remain at 16:00 while new trades
        # arrive. Only a verified close may bridge different sessions.
        same_window = us_trade_session(snapshot_at)[0] == session and (
            same_day if session != "OVERNIGHT" else
            (local - timedelta(hours=4)).date() == (updated - timedelta(hours=4)).date()
        )
        anchor = {"at": stamp.isoformat(), "session": session, "prevClose": row.get("last_price")}
        close = futu_regular_close(row, snapshot_at, anchor)
        if not same_window and not close:
            return {}
        prefix = session.lower() + "_"
        baseline = None
        try:
            with localcontext() as context:
                context.prec = 160
                baseline = number(row.get(prefix + "price"), positive=True) - number(
                    row.get(prefix + "change_val"), signed=True)
                if baseline <= 0:
                    baseline = None
        except (TypeError, ValueError):
            pass
        matched = False
        if close:
            close_price = Decimal(close["price"])
            matched = baseline == close_price
            if session == "AFTER":
                # The accompanying regular close is authoritative for
                # sub-session moves, even with no after-hours snapshot.
                baseline = close_price
            elif not matched:
                baseline = None
        fields = session_stats(row, session) if same_window or matched else {}
        if close and (session == "AFTER" or matched):
            fields["regularSession"] = close
        if baseline is not None:
            moves = price_changes(price, baseline, "source_session_price_minus_source_session_change")
            fields.update(providerSessionChange=moves["change"], providerSessionChangePct=moves["changePct"])
            if session != "AFTER":
                fields.update(moves)
    fields["snapshotObservedAt"] = snapshot_at.isoformat()
    if session in ("REGULAR", "AFTER"):
        try:
            previous = number(row.get("prev_close_price"), positive=True)
            basis = "extended_price_vs_regular_previous_close" if session == "AFTER" else "last_price_vs_source_prev_close"
            fields.update(price_changes(price, previous, basis))
        except (TypeError, ValueError):
            pass
    return fields


def futu_rows(payload, query, *, observed_at=None):
    """Normalize the real SDK records representation; an invalid row never becomes zero."""
    query.validate()
    if (
        not isinstance(payload, dict)
        or not isinstance(payload.get("records"), list)
        or len(payload["records"]) > (6000 if query.kind == "price_series" else 1000)
    ):
        raise ValueError("futu_records_invalid")
    from .dividend_sources import security

    symbol = security("futu", query.market, query.code)
    facts, issues = [], []
    for position, row in enumerate(payload["records"]):
        try:
            if not isinstance(row, dict) or row.get("code") != symbol:
                raise ValueError("source_security_mismatch")
            stamp = source_time(
                row.get("update_time" if query.kind == "latest" else "time" if query.kind == "price_series" else "time_key"), ZONES[query.market]
            )
            if (
                query.kind != "latest"
                and not query.start
                <= stamp.astimezone(ZoneInfo(ZONES[query.market])).date().isoformat()
                <= query.through
            ):
                raise ValueError("source_outside_requested_window")
            fact = {
                "at": stamp.isoformat(),
                "currency": CURRENCIES[query.market],
                "marketTimezone": ZONES[query.market],
                "source": "futu",
                "sourceVersion": "futu-sdk-records-v1",
                "session": "UNKNOWN" if query.kind == "latest" else query.session,
            }
            if query.kind == "latest":
                used_realtime = False
                try:
                    fact.update(latest_trade(payload, query, symbol, row, stamp, observed_at))
                    used_realtime = True
                except ValueError:
                    try:
                        if query.session in ('PRE', 'AFTER', 'OVERNIGHT') and observed_at is not None and stamp > observed_at + timedelta(seconds=5):
                            raise ValueError('source_future_snapshot')
                        fact.update(latest_snapshot(row, query, stamp))
                    except ValueError:
                        fact.update(latest_realtime(payload, query, symbol, observed_at))
                        used_realtime = True
                if used_realtime:
                    fact["snapshotObservedAt"] = stamp.isoformat()
                    if query.instrument == 'equity':
                        regular_close = futu_regular_close(row, stamp, fact)
                        if regular_close is not None:
                            fact['regularSession'] = regular_close
                        verified_time = observed_at is None or stamp <= observed_at + timedelta(seconds=5)
                        details = futu_tick_details(row, query.market, query.session, datetime.fromisoformat(fact["at"]),
                                                    Decimal(fact["price"]), stamp) if verified_time else {}
                        if query.session == "AFTER":
                            # A minute's last_close may mean today's close. Keep it
                            # out of the full-day change unless yesterday is known.
                            for key in ("change", "changePct", "prevClose", "changeBasis", "baselineField"):
                                fact.pop(key, None)
                            fact.update(details)
                        elif details.get("prevClose") and Decimal(details["prevClose"]) == Decimal(fact["prevClose"]):
                            # Retain the original minute/print baseline and its
                            # evidence. Only supplement a matching session.
                            for key in ("open", "high", "low", "volume", "amount"):
                                if key in details:
                                    fact[key] = details[key]
                metrics = snapshot_metrics(row)
                if query.session != 'REGULAR':
                    fact['regularSnapshotMetrics'] = {key:metrics.pop(key) for key in
                        ('turnover','amplitude','volumeRatio','averagePrice') if key in metrics}
                    for source,target in (({'PRE':'pre','AFTER':'after','OVERNIGHT':'overnight'}[query.session]+'_amplitude','amplitude'),):
                        if not used_realtime and row.get(source) is not None:
                            try:
                                fact[target] = str(number(row[source]))
                            except (ValueError,TypeError):
                                pass
                fact.update(metrics)
                fact["snapshotMetricsVersion"] = 2
            elif query.kind == "bars":
                values = {
                    key: number(row.get(source), positive=True)
                    for key, source in (("o", "open"), ("h", "high"), ("l", "low"), ("c", "close"))
                }
                if values["h"] < max(values.values()) or values["l"] > min(values.values()):
                    raise ValueError("source_ohlc_inconsistent")
                fact.update({key: str(value) for key, value in values.items()})
                for source, target in (("volume", "v"), ("turnover", "amount")):
                    if row.get(source) is not None:
                        fact[target] = str(number(row[source]))
            elif query.kind == 'price_series':
                # Futu explicitly calls is_blank=True forged data. Never persist such points as facts.
                if row.get('is_blank') is not False:
                    raise ValueError('source_blank_or_unverified_point')
                fact.update(price=str(number(row.get('cur_price'),positive=True)), dataKind='provider_real_time_time_frame', sourceBlank=False)
                for source,target,positive in (('avg_price','avgPrice',True),('last_close','prevClose',True),('volume','volume',False),('turnover','amount',False)):
                    fact[target] = None
                    if row.get(source) is not None:
                        try:
                            fact[target] = str(number(row[source],positive=positive))
                        except (ValueError,TypeError):
                            pass
            else:
                raise ValueError("futu_price_series_protocol_not_installed")
            facts.append(fact)
        except (ValueError, TypeError, KeyError):
            issues.append({"position": position, "reason": "source_record_invalid_or_unknown"})
    return facts, issues


def installed_latest_semantics(query):
    return (query.kind == 'latest' and query.frame == 'latest' and query.adjust == 'none'
            and query.instrument == 'equity' and query.market in ('US','HK','CN')
            and (query.session == 'REGULAR' or query.market == 'US' and query.session in ('PRE','AFTER','OVERNIGHT')))


def installed_bar_semantics(query):
    return (
        query.kind == "bars"
        and query.instrument == "equity"
        and (
            query.frame in ("day", "week", "month", "quarter", "year")
            and query.session == "REGULAR"
            or query.frame == "minute"
            and (query.session == "REGULAR" or query.session == "ALL" and query.market == "US")
        )
    )



def installed_price_series_semantics(query):
    return (query.kind == 'price_series' and query.frame == 'minute' and query.adjust == 'none'
            and query.instrument == 'equity' and query.market in ('US','HK','CN')
            and (query.session == 'REGULAR' or query.session == 'ALL' and query.market == 'US'))


def collection_purpose(query):
    if query.kind == "latest":
        return "latest"
    value = query.kind + "." + query.frame
    return value + "." + query.session if query.frame == "minute" else value
