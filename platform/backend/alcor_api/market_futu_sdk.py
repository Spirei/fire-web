"""Shared read-only SDK child protocol. No context is created by import."""

import base64
import contextlib
import json
import math
import sys
import time


def records(frame, limit=1000):
    values = frame.to_dict("records")
    if not isinstance(values, list) or len(values) > limit:
        raise ValueError("sdk_records_invalid")

    def convert(value):
        if isinstance(value, float) and not math.isfinite(value):
            return None
        if isinstance(value, list):
            return [convert(item) for item in value]
        if isinstance(value, dict):
            return {key: convert(item) for key, item in value.items()}
        if value is None or isinstance(value, (str, int, float, bool)):
            return value
        raise ValueError("sdk_unrecognized_scalar")

    return convert(values)


def diagnostic_collect(factory, ret_ok, payload):
    action = payload["action"]
    context = factory(host=payload["host"], port=payload["port"])
    try:
        if action == "futu.test":
            ret, data = context.get_global_state()
            logged = data.get("qot_logined") if ret == ret_ok and isinstance(data, dict) else None
            result = {
                "qotLogined": logged if type(logged) is bool else None,
                "responded": ret == ret_ok,
                "quotePermissionVerified": False,
            }
            if logged is True and payload.get("quoteProbe") is True:
                try:
                    started = time.perf_counter()
                    ret, frame = context.get_market_snapshot(["US.AAPL"])
                    elapsed = round((time.perf_counter() - started) * 1000)
                    rows = records(frame, limit=1) if ret == ret_ok else []
                    row = rows[0] if len(rows) == 1 else {}
                    price = row.get("last_price")
                    if row.get("code") == "US.AAPL" and type(price) in (int, float) and math.isfinite(price) and price > 0:
                        result.update(quotePermissionVerified=True, quote={"code": "US.AAPL", "price": price}, quoteElapsedMs=elapsed)
                        stamp = row.get("update_time")
                        if isinstance(stamp, str) and len(stamp) <= 64:
                            result["quoteUpdateTime"] = stamp
                except Exception:  # noqa: BLE001 -- SDK text may contain private target details.
                    pass
            return result
        subscription, historical = {}, {}
        try:
            ret, data = context.query_subscription(is_all_conn=False)
            if ret == ret_ok and isinstance(data, dict):
                subscription = {
                    key: data[key]
                    for key in ("total_used", "remain", "own_used")
                    if type(data.get(key)) is int and data[key] >= 0
                }
        except Exception:  # noqa: BLE001 -- No SDK error text or other connections' securities leave this child.
            subscription = {}
        try:
            ret, data = context.get_history_kl_quota(get_detail=False)
            if ret == ret_ok and isinstance(data, (tuple, list)) and len(data) >= 2:
                historical = {
                    key: value
                    for key, value in zip(("used_quota", "remain_quota"), data[:2], strict=True)
                    if type(value) is int and value >= 0
                }
        except Exception:  # noqa: BLE001 -- Missing counters remain unknown, never zero.
            historical = {}
        return {
            "subscription": subscription,
            "historyKl": historical,
            "subscriptionScope": "current_temporary_quote_connection",
            "detailsRequested": False,
        }
    finally:
        context.close()


def _transient_snapshot_error(message):
    text = str(message).lower()
    return any(
        token in text
        for token in (
            'frequency', 'freq', 'rate limit', 'too frequent', 'too many',
            'timeout', 'timed out', 'connect', 'disconnect', 'broken pipe',
            'not login', 'unlogin', 'qot_logined',
            '频繁', '频次', '频率', '限流', '超时', '连接', '断开', '未登录',
        )
    )


def snapshot_records(context, ret_ok, symbols):
    """An unsupported security cannot reject the other requested snapshots."""
    import re

    pending, result, skipped = [symbols], [], []
    budget = min(41, len(symbols) * 2 + 1)
    while pending and budget:
        group = pending.pop(0)
        budget -= 1
        ret, frame = context.get_market_snapshot(group)
        if ret == ret_ok:
            result.extend(records(frame))
            if len(result) > 1000:
                raise ValueError('sdk_records_invalid')
            continue
        if len(group) == 1:
            if not result and _transient_snapshot_error(frame):
                raise ValueError('sdk_read_rejected')
            skipped.extend(group)
            continue
        # Provider error text stays in this process. Only an exact requested
        # symbol may be pruned; otherwise isolate with bounded bisection.
        named = [symbol for symbol in group if re.search(r'(?<![A-Z0-9._])' + re.escape(symbol) + r'(?![A-Z0-9._])', str(frame))]
        if len(named) == 1:
            skipped.extend(named)
            pending.insert(0, [symbol for symbol in group if symbol != named[0]])
        elif _transient_snapshot_error(frame):
            # Rate-limit or connection faults affect the whole OpenD link;
            # bisecting would amplify RPC traffic and exhaust quota further.
            if not result:
                raise ValueError('sdk_read_rejected')
            skipped.extend(group)
            break
        else:
            middle = len(group) // 2
            pending[:0] = [group[:middle], group[middle:]]
    skipped.extend(symbol for group in pending for symbol in group)
    if not result:
        raise ValueError('sdk_read_rejected')
    return result, sorted(set(skipped))


def trade_tails(context, ret_ok, symbols, subtype, session_enum, session):
    """Read bounded, actual trades on this temporary context only."""
    from alcor_api.market_contract import ZONES, futu_extended_clock, source_time

    ticker = getattr(subtype, "TICKER", None)
    if ticker is None or not symbols or not hasattr(context, "get_rt_ticker"):
        return []
    try:
        status, _ = context.subscribe(
            symbols, [ticker], subscribe_push=False, is_first_push=False, session=session_enum.ALL,
        )
    except Exception:
        return []
    if status != ret_ok:
        return []
    try:
        result = []
        for symbol in symbols:
            try:
                status, frame = context.get_rt_ticker(symbol, num=500)
                if status != ret_ok:
                    continue
                candidates = []
                for row in records(frame, limit=500):
                    if (row.get("code") != symbol or row.get("type") not in ("AUTO_MATCH", "ODD_LOT")
                            or type(row.get("sequence")) is not int):
                        continue
                    try:
                        stamp = source_time(row.get("time"), ZONES["US"])
                        if futu_extended_clock(stamp, session):
                            candidates.append((stamp, row["sequence"], row))
                    except (TypeError, ValueError):
                        continue
                result.extend(row for _, _, row in sorted(candidates, key=lambda item: item[:2])[-4:])
            except Exception:
                # Preserve the independent minute feed if a symbol is unavailable.
                continue
        return result
    finally:
        with contextlib.suppress(Exception):
            context.unsubscribe(symbols, [ticker])


def live_trade(factory, ret_ok, payload, enums):
    """New pushes and the provider's retained trades are distinct observations."""
    import re
    from datetime import UTC, datetime
    from queue import Empty, Full, Queue
    from alcor_api.market_contract import ZONES, number, source_time
    from futu import TickerHandlerBase

    symbol = payload.get("symbol")
    symbol_pattern = r"(US)\.[A-Z0-9._-]{1,40}|(HK)\.[0-9]{5}|(SH|SZ|BJ)\.[0-9]{6}"
    if not isinstance(symbol, str) or not re.fullmatch(symbol_pattern, symbol):
        raise ValueError("sdk_live_symbol_invalid")
    prefix = symbol.split(".", 1)[0]
    market = {"SH": "CN", "SZ": "CN", "BJ": "CN"}.get(prefix, prefix)
    trades = Queue(maxsize=64)
    matched = {"AUTO_MATCH", "ODD_LOT", "AUCTION", "INTER_AUTO_MATCH", "NON_AUTO_MATCH", "INTER_NON_AUTO_MATCH"}

    def actual_trade(row, *, retained=False):
        if row.get("code") != symbol or type(row.get("sequence")) is not int or row["sequence"] < 0:
            return None
        try:
            if row.get("type") not in matched:
                if not (retained and market == "CN" and row.get("type") == "UNKNOWN"):
                    return None
                # The A-share closing-price session can carry an unclassified
                # print. Require execution size and turnover from the source.
                number(row.get("volume"), positive=True)
                number(row.get("turnover"), positive=True)
            stamp = source_time(row.get("time"), ZONES[market])
            price = number(row.get("price"), positive=True)
        except (TypeError, ValueError):
            return None
        return stamp, row["sequence"], price

    def details(stamp, price, delivery, snapshot=None):
        from zoneinfo import ZoneInfo
        from alcor_api.market_contract import snapshot_metrics
        from alcor_api.market_sessions import us_trade_session

        fields = {}
        with contextlib.suppress(AttributeError, OSError, ValueError, TypeError):
            if snapshot is None:
                status, frame = context.get_market_snapshot([symbol])
                rows = records(frame, limit=1) if status == ret_ok else []
                if len(rows) != 1 or rows[0].get("code") != symbol:
                    return fields
                snapshot = rows[0]
            updated = source_time(snapshot.get("update_time"), ZONES[market])
            zone = ZoneInfo(ZONES[market])
            if updated.astimezone(zone).date() != stamp.astimezone(zone).date():
                return fields
            session = "REGULAR"
            if market == "US" and delivery != "LAST_SNAPSHOT":
                session, _ = us_trade_session(stamp, market_state if delivery == "REALTIME" else None)
            prefix = {"PRE": "pre_", "AFTER": "after_", "OVERNIGHT": "overnight_"}.get(session, "")
            if prefix and us_trade_session(updated)[0] != session:
                return fields
            for field in ("open", "high", "low"):
                with contextlib.suppress(ValueError, TypeError):
                    fields[field] = float(number(snapshot.get(prefix + field + "_price"), positive=True))
            metrics = snapshot_metrics(snapshot)
            for field in ("turnover", "pe", "peTtm", "marketCap"):
                if field in metrics:
                    fields[field] = float(metrics[field])
            with contextlib.suppress(ValueError, TypeError):
                fields["amount"] = float(number(snapshot.get(prefix + "turnover")))
            if prefix:
                previous = number(snapshot.get(prefix + "price"), positive=True) - number(
                    snapshot.get(prefix + "change_val"), signed=True)
            else:
                previous = number(snapshot.get("prev_close_price"), positive=True)
            if previous > 0:
                change = price - previous
                fields.update(prevClose=float(previous), change=float(change), changePct=float(change / previous * 100))
        return fields

    class FreshTradeHandler(TickerHandlerBase):
        def on_recv_rsp(self, response):
            status, frame = super().on_recv_rsp(response)
            if status == ret_ok:
                for row in records(frame):
                    if row.get("code") == symbol and row.get("push_data_type") == "REALTIME":
                        with contextlib.suppress(Full):
                            trades.put_nowait(row)
            return status, frame

    context = factory(host=payload["host"], port=payload["port"])
    subtype = enums["SubType"].TICKER
    market_state = None
    try:
        with contextlib.suppress(AttributeError, OSError, ValueError, TypeError):
            status, frame = context.get_market_state([symbol])
            rows = records(frame, limit=1) if status == ret_ok else []
            if len(rows) == 1 and rows[0].get("code") == symbol:
                market_state = rows[0].get("market_state")
        closed = market_state in {"CLOSED", "WAITING_OPEN", "REST", "AFTER_HOURS_END", "NIGHT_END",
                                  "ASHARE_AFTER_HOURS_END", "STIB_AFTER_HOURS_END"}
        if not closed:
            context.set_handler(FreshTradeHandler())
        session = enums["Session"].ALL if market == "US" else enums["Session"].NONE
        status, _ = context.subscribe([symbol], [subtype], subscribe_push=not closed, is_first_push=False, session=session)
        subscribed = status == ret_ok
        if subscribed and not closed:
            acknowledged = datetime.now(UTC)
            deadline = time.monotonic() + .49
            while time.monotonic() < deadline:
                try:
                    row = trades.get(timeout=max(0, deadline - time.monotonic()))
                except Empty:
                    break
                observed = actual_trade(row)
                if observed and acknowledged <= observed[0] <= datetime.now(UTC):
                    at, sequence, price = observed
                    return {"symbol": symbol, "priceExact": str(price), "sourceTime": at.isoformat(),
                            "sequence": sequence, "delivery": "REALTIME", "marketState": market_state,
                            **details(at, price, "REALTIME")}

        if subscribed:
            with contextlib.suppress(AttributeError, OSError, ValueError, TypeError):
                status, frame = context.get_rt_ticker(symbol, num=64)
                rows = records(frame, limit=64) if status == ret_ok else []
                now = datetime.now(UTC)
                candidates = [trade for row in rows if (trade := actual_trade(row, retained=True)) and trade[0] <= now]
                if candidates:
                    last = max(trade[:2] for trade in candidates)
                    prices = {trade[2] for trade in candidates if trade[:2] == last}
                    if len(prices) == 1:
                        price = prices.pop()
                        return {"symbol": symbol, "priceExact": str(price), "sourceTime": last[0].isoformat(),
                                "delivery": "LAST_TRADE", "marketState": market_state, "marketClosed": closed,
                                **details(last[0], price, "LAST_TRADE")}

        # Some entitlements provide snapshots without ticker access. Preserve
        # the provider's time and do not attach an invented trade sequence.
        with contextlib.suppress(AttributeError, OSError, ValueError, TypeError):
            status, frame = context.get_market_snapshot([symbol])
            rows = records(frame, limit=1) if status == ret_ok else []
            if len(rows) == 1 and rows[0].get("code") == symbol:
                stamp = source_time(rows[0].get("update_time"), ZONES[market])
                price = number(rows[0].get("last_price"), positive=True)
                if stamp <= datetime.now(UTC):
                    return {"symbol": symbol, "priceExact": str(price), "sourceTime": stamp.isoformat(),
                            "delivery": "LAST_SNAPSHOT", "marketState": market_state, "marketClosed": closed,
                            **details(stamp, price, "LAST_SNAPSHOT", rows[0])}
        return {"symbol": symbol, "delivery": "unavailable"}
    finally:
        context.close()


def collect(factory, ret_ok, payload, enums, *, close_context=True):
    """One bounded quote read; only explicit price_series may subscribe its own symbol."""
    action = payload.get("action")
    if action == "futu.live_trade":
        return live_trade(factory, ret_ok, payload, enums)
    if action in {"futu.test", "futu.quota"}:
        return diagnostic_collect(factory, ret_ok, payload)
    if action == "dividends.announcement":
        from alcor_api.dividend_futu_sdk import collect as announcements

        return announcements(factory, ret_ok, payload["host"], payload["port"], payload["symbol"])
    if action not in {"latest", "history", "price_series"}:
        raise ValueError("sdk_read_action_invalid")
    symbols = payload.get("symbols")
    if not isinstance(symbols, list) or not 1 <= len(symbols) <= 100 or len(set(symbols)) != len(symbols):
        raise ValueError("sdk_symbols_invalid")
    import re

    if any(
        not isinstance(symbol, str) or not re.fullmatch(r"(?:US|HK|SH|SZ|BJ)\.[A-Z0-9._-]{1,40}", symbol)
        for symbol in symbols
    ):
        raise ValueError("sdk_symbols_invalid")
    # Earlier latest-only callers had no query object; their snapshot remains regular.
    config = payload.get("query", {'frame':'latest','adjust':'none','session':'REGULAR'} if action=='latest' else {})
    if action == "history":
        from datetime import date

        if (
            len(symbols) != 1
            or config.get("frame") not in {"minute", "day", "week", "month", "quarter", "year"}
            or config.get("adjust") not in {"none", "qfq", "hfq"}
            or config.get("session") not in {"REGULAR", "ALL"}
        ):
            raise ValueError("sdk_history_semantics_invalid")
        begin, end = date.fromisoformat(config["start"]), date.fromisoformat(config["through"])
        if begin > end or (end - begin).days > 366 * 15:
            raise ValueError("sdk_history_window_invalid")
        if config["session"] != "REGULAR" and config["frame"] != "minute":
            raise ValueError("sdk_extended_only_minute")
    if action == "price_series" and (len(symbols)!=1 or config.get('frame')!='minute' or config.get('adjust')!='none' or config.get('session') not in ('REGULAR','ALL')):
        raise ValueError('sdk_price_series_semantics_invalid')
    if action == 'latest' and (config.get('frame') != 'latest' or config.get('adjust') != 'none'
            or config.get('session') not in ('REGULAR','PRE','AFTER','OVERNIGHT')
            or config.get('session') != 'REGULAR' and any(not symbol.startswith('US.') for symbol in symbols)):
        raise ValueError('sdk_latest_semantics_invalid')
    context = factory(host=payload["host"], port=payload["port"])
    subscribed = False
    subscribed_symbols = symbols
    realtime = []
    ticks = []
    snapshot = None
    skipped = []
    try:
        if action == "price_series":
            arguments = {'subscribe_push': False, 'is_first_push': False}
            if symbols[0].startswith('US.'):
                arguments['session'] = getattr(enums['Session'], 'ALL' if config['session']=='ALL' else 'RTH')
            ret, _ = context.subscribe(symbols, [enums['SubType'].RT_DATA], **arguments)
            if ret != ret_ok:
                raise ValueError('sdk_own_subscription_rejected')
            subscribed = True
            ret, frame = context.get_rt_data(symbols[0])
            next_key = None
        elif action == "latest":
            snapshot, skipped = snapshot_records(context, ret_ok, symbols)
            ret = ret_ok
            next_key = None
            if symbols[0].startswith('US.') and config['session'] in ('PRE','AFTER','OVERNIGHT'):
                # Snapshot update_time is the regular close even while extended
                # fields change. Obtain an actual source minute clock instead.
                subscribed_symbols = [symbol for symbol in symbols if symbol not in skipped]
                ticks = trade_tails(context, ret_ok, subscribed_symbols, enums["SubType"], enums["Session"], config["session"])
                try:
                    subscribed_ret,_=context.subscribe(subscribed_symbols,[enums['SubType'].RT_DATA],subscribe_push=False,is_first_push=False,session=getattr(enums['Session'],'ALL'))
                    subscribed=subscribed_ret==ret_ok
                    if subscribed:
                        for symbol in subscribed_symbols:
                            try:
                                rt_ret,rt_frame=context.get_rt_data(symbol)
                                if rt_ret==ret_ok:
                                    observed=records(rt_frame,limit=6000)
                                    # Preserve each security's own latest real
                                    # candidate tail, clock and previous close.
                                    realtime.extend([row for row in observed if row.get('code')==symbol and row.get('is_blank') is False and type(row.get('cur_price')) in (int,float) and row['cur_price']>0][-4:])
                            except Exception:
                                continue
                except Exception:
                    realtime=[]
        else:
            cursor = payload.get("cursor")
            if cursor is not None and (not isinstance(cursor, str) or not 1 <= len(cursor) <= 87384):
                raise ValueError("sdk_cursor_invalid")
            key = base64.b64decode(cursor, validate=True) if cursor is not None else None
            if key is not None and not 1 <= len(key) <= 65536:
                raise ValueError("sdk_cursor_invalid")
            frames = {
                "minute": "K_1M",
                "day": "K_DAY",
                "week": "K_WEEK",
                "month": "K_MON",
                "quarter": "K_QUARTER",
                "year": "K_YEAR",
            }
            adjusts = {"none": "NONE", "qfq": "QFQ", "hfq": "HFQ"}
            sessions = {"REGULAR": "RTH", "ALL": "ALL"}
            arguments = {
                "start": config["start"],
                "end": config["through"],
                "ktype": getattr(enums["KLType"], frames[config["frame"]]),
                "autype": getattr(enums["AuType"], adjusts[config["adjust"]]),
                "max_count": 100,
                "page_req_key": key,
            }
            if config["frame"] == "minute" and symbols[0].startswith("US."):
                arguments["session"] = getattr(enums["Session"], sessions[config["session"]])
            else:
                # The provider's session parameter supports intraday bars only.
                arguments["extended_time"] = False
            ret, frame, next_key = context.request_history_kline(symbols[0], **arguments)
        if ret != ret_ok:
            raise ValueError("sdk_read_rejected")
        if next_key is not None and (not isinstance(next_key, bytes) or len(next_key) > 65536):
            raise ValueError("sdk_cursor_invalid")
        return {
            "records": snapshot if snapshot is not None else records(frame, limit=6000 if action=='price_series' else 1000),
            **({'skipped': skipped} if skipped else {}),
            **({"realTimeRecords":realtime} if realtime else {}),
            **({"tradeTicks": ticks} if ticks else {}),
            "nextCursor": base64.b64encode(next_key).decode() if next_key is not None else None,
            "representation": "sdk_json_representation_not_wire_bytes",
            **({'subscriptionScope':'own_temporary_context_requested_symbol_only','subscriptionRelease':'unsubscribe_requested_and_context_closed_opend_retention_may_apply'} if action=='price_series' else {}),
        }
    finally:
        if subscribed:
            with contextlib.suppress(Exception):
                # Only this temporary context's requested symbol/type, never unsubscribe_all.
                context.unsubscribe(subscribed_symbols, [enums['SubType'].RT_DATA])
        if close_context:
            context.close()


def main():
    history_stream = sys.argv[1:] == ['--history-stream']
    streaming = sys.argv[1:] == ['--latest-stream'] or history_stream
    payload = None if streaming else json.load(sys.stdin)
    startup = time.perf_counter()
    with contextlib.redirect_stdout(sys.stderr):
        import logging

        from futu import RET_OK, AuType, KLType, OpenQuoteContext, Session, SubType
        from futu.common.ft_logger import logger

        logger.file_level = logger.console_level = logging.CRITICAL + 1
        for handler in tuple(logger.file_logger.handlers):
            handler.close()
            logger.file_logger.removeHandler(handler)
        ready = time.perf_counter()
        if streaming:
            protocol = 'futu-history-read-v1' if history_stream else 'futu-read-v1'
            sys.__stdout__.write(json.dumps({'ready':True,'protocol':protocol},separators=(',',':'))+'\n')
            sys.__stdout__.flush()
            with contextlib.ExitStack() as cleanup:
                factory = OpenQuoteContext
                if history_stream:
                    # OpenD pagination keys are usable on the connection that issued them.
                    contexts = {}
                    def history_context(*, host, port):
                        target = (host, port)
                        if target not in contexts:
                            if contexts:
                                raise ValueError('sdk_history_target_changed')
                            contexts[target] = OpenQuoteContext(host=host, port=port)
                            cleanup.callback(contexts[target].close)
                        return contexts[target]
                    factory = history_context
                for _ in range(128):
                    line = sys.stdin.buffer.readline(16386)
                    if not line:
                        return
                    if len(line) > 16385 or not line.endswith(b'\n'):
                        raise ValueError('sdk_request_too_large_or_incomplete')
                    try:
                        request = json.loads(line)
                        allowed = {'history'} if history_stream else {'latest','futu.test','futu.quota','futu.live_trade'}
                        if not isinstance(request,dict) or request.get('action') not in allowed:
                            raise ValueError('sdk_stream_action_invalid')
                        request_started = time.perf_counter()
                        value = collect(factory, RET_OK, request,
                                        {'AuType':AuType,'KLType':KLType,'Session':Session,'SubType':SubType},
                                        close_context=not history_stream)
                        if request.get('action') in {'futu.test','futu.quota'}:
                            value['sdkStartupMs'] = round((ready-startup)*1000)
                            value['connectionElapsedMs'] = round((time.perf_counter()-request_started)*1000)
                        output = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(',',':'))
                    except Exception:  # noqa: BLE001 -- Provider errors may contain private target details.
                        output = '{"error":"sdk_read_unavailable"}'
                    # SDK logs remain on stderr, while only this protocol goes to
                    # stdout; flush each complete independent observation.
                    sys.__stdout__.write(output+'\n')
                    sys.__stdout__.flush()
            return
        value = collect(
            OpenQuoteContext, RET_OK, payload, {"AuType": AuType, "KLType": KLType, "Session": Session, "SubType": SubType}
        )
    if payload.get("action") in {"futu.test", "futu.quota"}:
        value["sdkStartupMs"] = round((ready - startup) * 1000)
        value["connectionElapsedMs"] = round((time.perf_counter() - ready) * 1000)
    print(json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")))


if __name__ == "__main__":
    main()
