"""Actual read-only SDK signatures with bounded controlled objects, never a real OpenD."""

import base64
from types import SimpleNamespace

import pytest
from alcor_api.market_futu_sdk import collect


class Frame:
    def to_dict(self, orient):
        assert orient == "records"
        return [{"code": "US.AAPL", "last_price": 340.1, "unknown_metric": float("nan")}]


class Context:
    def __init__(self, **kwargs):
        self.closed = False
        self.calls = []

    def get_market_snapshot(self, symbols):
        self.calls.append(("snapshot", symbols))
        return 0, Frame()

    def request_history_kline(self, symbol, **kwargs):
        self.calls.append(("history", symbol, kwargs))
        return 0, Frame(), b"next-page"

    def get_corporate_actions_dividends(self, symbol):
        self.calls.append(("announcement", symbol))
        return 0, {"dividend_list": []}

    def close(self):
        self.closed = True


ENUMS = {
    "KLType": SimpleNamespace(K_1M="source-minute", K_DAY="source-day"),
    "AuType": SimpleNamespace(NONE="source-none", QFQ="source-qfq"),
    "Session": SimpleNamespace(RTH="source-regular", ALL="source-all", OVERNIGHT="source-overnight"),
}


@pytest.mark.parametrize("symbol, timezone, session", [
    ("US.NVDA", "America/New_York", "all"), ("HK.02314", "Asia/Hong_Kong", "none"),
    ("SH.600519", "Asia/Shanghai", "none"), ("SZ.000858", "Asia/Shanghai", "none"),
])
def test_live_ticker_keeps_market_timezone_and_subscription_session(monkeypatch, symbol, timezone, session):
    import sys
    from datetime import UTC, datetime, timedelta
    from types import SimpleNamespace
    from zoneinfo import ZoneInfo

    at = datetime(2026, 12, 11, 15, 1, 2, 123000, tzinfo=UTC)
    stamps = iter((at - timedelta(milliseconds=1), at + timedelta(milliseconds=1)))

    class Clock(datetime):
        @classmethod
        def now(cls, tz):
            return next(stamps).astimezone(tz)

    class Handler:
        def on_recv_rsp(self, response):
            return 0, response

    class TickContext(Context):
        def set_handler(self, handler):
            self.handler = handler

        def subscribe(self, symbols, subtypes, **kwargs):
            assert symbols == [symbol] and subtypes == ["ticker"]
            assert kwargs == {"subscribe_push": True, "is_first_push": False, "session": session}
            local = at.astimezone(ZoneInfo(timezone)).replace(tzinfo=None).isoformat(sep=" ")
            row = {"code": symbol, "type": "AUTO_MATCH", "sequence": 42, "time": local, "price": "8.88"}
            frame = SimpleNamespace(to_dict=lambda _: [
                {**row, "sequence": 40, "push_data_type": "CACHE"},
                {**row, "sequence": 41, "code": "US.OTHER", "push_data_type": "REALTIME"},
                {**row, "push_data_type": "REALTIME"},
            ])
            self.handler.on_recv_rsp(frame)
            return 0, None

    monkeypatch.setitem(sys.modules, "futu", SimpleNamespace(TickerHandlerBase=Handler))
    monkeypatch.setattr("alcor_api.market_futu_sdk.datetime", Clock)
    context = TickContext()
    result = collect(lambda **_: context, 0,
                     {"action": "futu.live_trade", "host": "controlled", "port": 1234, "symbol": symbol},
                     {"Session": SimpleNamespace(ALL="all", NONE="none"), "SubType": SimpleNamespace(TICKER="ticker")})
    assert result == {"symbol": symbol, "delivery": "REALTIME", "sequence": 42,
                      "priceExact": "8.88", "sourceTime": at.isoformat(), "marketState": None}
    assert context.closed


@pytest.mark.parametrize("symbol, state, kind, clock, expected", [
    ("HK.02513", "CLOSED", "AUCTION", "2026-12-11 16:08:34.818", "2026-12-11T08:08:34.818000+00:00"),
    ("SZ.300308", "ASHARE_AFTER_HOURS_END", "UNKNOWN", "2026-12-11 15:29:30", "2026-12-11T07:29:30+00:00"),
])
def test_closed_market_returns_latest_provider_trade_without_waiting(monkeypatch, symbol, state, kind, clock, expected):
    import sys
    from datetime import UTC, datetime

    at = datetime(2026, 12, 11, 21, 0, 0, tzinfo=UTC)

    class Clock(datetime):
        @classmethod
        def now(cls, tz):
            return at.astimezone(tz)

    class ClosedContext(Context):
        def get_market_snapshot(self, symbols):
            self.calls.append(("snapshot", symbols))
            return 0, SimpleNamespace(to_dict=lambda _: [{"code": symbol, "update_time": clock,
                "prev_close_price": 400, "high_price": 420, "low_price": 399, "open_price": 401,
                "turnover_rate": 2.5, "turnover": 12345, "volume": 1500}])

        def get_market_state(self, symbols):
            assert symbols == [symbol]
            return 0, SimpleNamespace(to_dict=lambda _: [{"code": symbol, "market_state": state}])

        def subscribe(self, symbols, types, **options):
            assert symbols == [symbol] and types == ["ticker"] and options["subscribe_push"] is False
            return 0, None

        def get_rt_ticker(self, code, num):
            assert code == symbol and num == 64
            row = {"code": symbol, "type": kind, "time": clock, "sequence": 42, "price": "417.4",
                   "volume": 10, "turnover": "4174"}
            return 0, SimpleNamespace(to_dict=lambda _: [
                row, {**row, "sequence": 21, "price": "416.6"},
                {**row, "sequence": 99, "time": "2027-01-01 12:00:00"}, {**row, "code": "US.OTHER"},
            ])

    monkeypatch.setitem(sys.modules, "futu", SimpleNamespace(TickerHandlerBase=object))
    monkeypatch.setattr("alcor_api.market_futu_sdk.datetime", Clock)
    context = ClosedContext()
    data = collect(lambda **_: context, 0, {"action": "futu.live_trade", "host": "controlled", "port": 1234, "symbol": symbol},
                   {"Session": SimpleNamespace(ALL="all", NONE="none"), "SubType": SimpleNamespace(TICKER="ticker")})
    assert data == {"symbol": symbol, "delivery": "LAST_TRADE", "marketState": state, "marketClosed": True,
                    "priceExact": "417.4", "sourceTime": expected, "prevClose": 400, "change": 17.4,
                    "changePct": 4.35, "high": 420, "low": 399, "open": 401, "turnover": 2.5, "amount": 12345,
                    "volume": 1500, "snapshotObservedAt": expected, "changeBasis": "last_price_vs_source_prev_close"}
    assert context.closed and context.calls == [("snapshot", [symbol])]


@pytest.mark.parametrize("time,market_state,wanted", [
    ("09:29:00", None, "PRE"), ("09:30:00", None, "REGULAR"),
    ("16:00:00", "AFTER_HOURS_BEGIN", "REGULAR"), ("16:00:00.100", None, "AFTER"),
    ("20:00:00", None, "OVERNIGHT"), ("03:59:59", None, "OVERNIGHT"),
    ("04:00:00", None, "PRE"), ("13:10:00", "AFTER_HOURS_BEGIN", "AFTER"),
])
def test_us_trade_session_market_clock_and_early_close(time, market_state, wanted):
    from datetime import datetime
    from alcor_api.market_sessions import us_trade_session

    assert us_trade_session(datetime.fromisoformat(f"2026-12-11T{time}-05:00"), market_state)[0] == wanted


@pytest.mark.parametrize("snapshot_clock", ["16:00:00", "19:59:59"])
def test_after_trade_keeps_its_price_and_matches_batch_change(monkeypatch, snapshot_clock):
    import sys
    from datetime import UTC, datetime
    from alcor_api.market_contract import Query, futu_rows

    row = {"code": "US.NVDA", "update_time": "2026-12-11 " + snapshot_clock, "last_price": 110,
           "prev_close_price": 100, "open_price": 104, "high_price": 115, "low_price": 100,
           "volume": 9999, "turnover": 8888, "turnover_rate": 4, "equity_valid": True,
           "pe_ratio": 14, "pe_ttm_ratio": 15, "total_market_val": 10000000,
           "after_price": 109, "after_change_val": -1, "after_volume": 250, "after_turnover": 26750,
           "after_high_price": 112, "after_low_price": 106}
    tick = {"code": row["code"], "time": "2026-12-11 19:59:59.666",
            "sequence": 42, "type": "AUTO_MATCH", "price": 108, "volume": 1}

    class Closed(Context):
        def get_market_state(self, symbols):
            return 0, SimpleNamespace(to_dict=lambda _: [{"code": row["code"], "market_state": "CLOSED"}])

        def subscribe(self, *args, **kwargs):
            return 0, None

        def get_rt_ticker(self, code, num):
            return 0, SimpleNamespace(to_dict=lambda _: [tick])

        def get_market_snapshot(self, symbols):
            return 0, SimpleNamespace(to_dict=lambda _: [row])

    now = datetime(2026, 12, 12, 1, tzinfo=UTC)

    class Clock(datetime):
        @classmethod
        def now(cls, tz):
            return now.astimezone(tz)

    monkeypatch.setitem(sys.modules, "futu", SimpleNamespace(TickerHandlerBase=object))
    monkeypatch.setattr("alcor_api.market_futu_sdk.datetime", Clock)
    live = collect(Closed, 0, {"action": "futu.live_trade", "host": "controlled", "port": 1234, "symbol": row["code"]},
                   {**ENUMS, "SubType": SimpleNamespace(TICKER="ticker")})
    assert live["priceExact"] == "108" and live["sourceTime"].endswith("00:59:59.666000+00:00")
    assert (live["high"], live["low"], live["volume"], live["amount"]) == (112, 106, 250, 26750)
    assert (live["peRatio"], live["peTtm"], live["marketCap"]) == (14, 15, 10000000)
    assert "open" not in live and "turnover" not in live and live["regularSnapshotMetrics"]["turnover"] == 4
    assert live["providerSessionChange"] == -2 and live["providerSessionChangePct"] == pytest.approx(-2 / 110 * 100)
    query = Query("latest", "US", "NVDA", session="AFTER")
    payload = {"records": [row], "tradeTicks": [tick], "realTimeRecords": [
        {"time": tick["time"], "code": row["code"], "cur_price": 108, "last_close": 110, "is_blank": False}]}
    if snapshot_clock == "16:00:00":
        assert live["regularSession"]["price"] == 110 and live["regularSession"]["previousClose"] == 100
    for ticks in (True, False):
        if not ticks:
            payload.pop("tradeTicks")
        facts, issues = futu_rows(payload, query, observed_at=now)
        assert not issues
        fact, = facts
        assert float(fact["prevClose"]) == live["prevClose"] == 100
        assert float(fact["changePct"]) == float(fact["price"]) - 100
        if ticks:
            assert float(fact["price"]) == 108 and fact["tradeSequence"] == 42
            assert float(fact["providerSessionChange"]) == -2
    assert (live["change"], live["changePct"]) == (8, 8)


def test_trade_snapshot_never_borrows_prior_cycle_or_unverified_session_data():
    from decimal import Decimal
    from alcor_api.market_contract import futu_tick_details, source_time

    def at(when):
        return source_time("2026-12-" + when, "America/New_York")

    row = {"last_price": 110, "prev_close_price": 100, "volume": 444, "after_volume": 200,
           "overnight_price": 112, "overnight_change_val": 2, "overnight_volume": 12,
           "pre_price": 112, "pre_change_val": 2, "pre_volume": 0}
    def read(session, time, updated):
        return futu_tick_details(row, "US", session, at(time), Decimal(110), at(updated))

    assert not read("AFTER", "11 17:15", "10 16:00")
    assert not read("OVERNIGHT", "11 21:30", "11 03:10")
    for session, time, updated, volume in [
        ("PRE", "11 09:20", "10 16:00", "0"), ("OVERNIGHT", "11 02:00", "10 22:00", "12"),
        ("OVERNIGHT", "11 03:00", "10 16:00", "12"),
    ]:
        result = read(session, time, updated)
        assert result["prevClose"] == "110" and result["changePct"] == "0" and result["volume"] == volume
    row.pop("pre_change_val")
    assert "prevClose" not in read("PRE", "11 06:00", "10 16:00")
    row.pop("prev_close_price")
    after = read("AFTER", "11 17:15", "11 16:00")
    assert "changePct" not in after and "volume" not in after and after["providerSessionChange"] == "0"


@pytest.mark.parametrize("session, clock", [("PRE", "08:20:00"), ("OVERNIGHT", "02:15:00")])
def test_matching_extended_volume_on_batch_minutes(session, clock):
    from datetime import UTC, datetime
    from alcor_api.market_contract import Query, futu_rows

    prefix = session.lower() + "_"
    snapshot = {"code": "US.TEST", "update_time": "2026-12-10 16:00:00", "last_price": 100, "volume": 9999,
                prefix + "price": 101, prefix + "change_val": 1, prefix + "volume": 158, prefix + "turnover": 15958}
    minute = {"code": "US.TEST", "time": "2026-12-11 " + clock, "cur_price": 101,
              "is_blank": False, "last_close": 100}
    query = Query("latest", "US", "TEST", session=session)
    for baseline in (100, 97):
        facts, issues = futu_rows({"records": [snapshot], "realTimeRecords": [{**minute, "last_close": baseline}]},
                                  query, observed_at=datetime(2026, 12, 11, 14, tzinfo=UTC))
        assert not issues and facts[0]["prevClose"] == str(baseline)
        if baseline == 100:
            assert facts[0]["volume"] == "158" and facts[0]["amount"] == "15958"
        else:
            assert "volume" not in facts[0] and "amount" not in facts[0]


def test_one_shared_snapshot_batch_and_close_unknown_metric_not_zero():
    context = Context()
    result = collect(
        lambda **_: context,
        0,
        {"action": "latest", "host": "controlled", "port": 1234, "symbols": ["US.AAPL", "HK.00700"]},
        ENUMS,
    )
    assert context.calls == [("snapshot", ["US.AAPL", "HK.00700"])] and context.closed
    assert result["records"][0]["unknown_metric"] is None and result["nextCursor"] is None
    assert result["representation"] == "sdk_json_representation_not_wire_bytes"


@pytest.mark.parametrize('named', [True, False])
def test_unsupported_otc_is_isolated_from_other_batch_securities(named):
    class Rows:
        def __init__(self, rows): self.rows = rows
        def to_dict(self, _): return self.rows

    class Mixed(Context):
        def get_market_snapshot(self, symbols):
            self.calls.append(('snapshot', list(symbols)))
            if 'US.SFTBY' in symbols:
                return -1, 'Unsupported US.SFTBY' if named else 'Unsupported market'
            return 0, Rows([{'code': symbol, 'last_price': 25.1} for symbol in symbols])

    context = Mixed()
    result = collect(lambda **_: context, 0, {
        'action': 'latest', 'host': 'controlled', 'port': 1234,
        'symbols': ['US.AAPL', 'US.SFTBY', 'US.MSFT'],
    }, ENUMS)
    assert {row['code'] for row in result['records']} == {'US.AAPL', 'US.MSFT'}
    assert result['skipped'] == ['US.SFTBY'] and context.closed
    assert len(context.calls) <= 7


def test_extended_batch_keeps_each_security_own_clock_and_closes_only_own_subscriptions():
    class Rows:
        def __init__(self, rows): self.rows = rows
        def to_dict(self, _): return self.rows

    class Extended(Context):
        def get_market_snapshot(self, symbols):
            return 0, Rows([{'code': symbol, 'last_price': 25.1} for symbol in symbols])
        def subscribe(self, symbols, types, **kwargs):
            self.calls.append(('subscribe', list(symbols), types, kwargs))
            return 0, None
        def get_rt_data(self, symbol):
            at = '2026-11-13 04:01:00' if symbol == 'US.AAPL' else '2026-11-13 04:02:00'
            return 0, Rows([{'code': symbol, 'time': at, 'is_blank': False, 'cur_price': 25.2}])
        def unsubscribe(self, symbols, types):
            self.calls.append(('unsubscribe', list(symbols), types))

    context = Extended()
    enums = {**ENUMS, 'SubType': SimpleNamespace(RT_DATA='source-rt')}
    result = collect(lambda **_: context, 0, {
        'action': 'latest', 'host': 'controlled', 'port': 1234,
        'symbols': ['US.AAPL', 'US.MSFT'],
        'query': {'frame': 'latest', 'adjust': 'none', 'session': 'PRE'},
    }, enums)
    assert [(row['code'], row['time']) for row in result['realTimeRecords']] == [
        ('US.AAPL', '2026-11-13 04:01:00'), ('US.MSFT', '2026-11-13 04:02:00')]
    assert context.calls[0][0:3] == ('subscribe', ['US.AAPL', 'US.MSFT'], ['source-rt'])
    assert context.calls[-1] == ('unsubscribe', ['US.AAPL', 'US.MSFT'], ['source-rt'])
    assert context.closed


def test_history_explicit_period_adjust_session_and_original_page_key():
    context = Context()
    result = collect(
        lambda **_: context,
        0,
        {
            "action": "history",
            "host": "controlled",
            "port": 1234,
            "symbols": ["US.AAPL"],
            "query": {
                "frame": "minute",
                "adjust": "none",
                "session": "ALL",
                "start": "2026-10-01",
                "through": "2026-10-31",
            },
            "cursor": base64.b64encode(b"previous-page").decode(),
        },
        ENUMS,
    )
    args = context.calls[0][2]
    assert args == {
        "start": "2026-10-01",
        "end": "2026-10-31",
        "ktype": "source-minute",
        "autype": "source-none",
        "session": "source-all",
        "max_count": 100,
        "page_req_key": b"previous-page",
    }
    assert context.closed and base64.b64decode(result["nextCursor"]) == b"next-page"


def test_announcement_delegates_to_the_frozen_collector_same_context_lifecycle():
    context = Context()
    assert collect(
        lambda **_: context,
        0,
        {"action": "dividends.announcement", "host": "controlled", "port": 1234, "symbol": "US.AAPL"},
        ENUMS,
    ) == {"dividend_list": []}
    assert context.calls == [("announcement", "US.AAPL")] and context.closed


@pytest.mark.parametrize("action", ["trade", "account", "login", "subscribe", "notifications"])
def test_no_account_trade_login_subscribe_or_notification_method(action):
    created = []
    with pytest.raises(ValueError, match="action_invalid"):
        collect(lambda **kwargs: created.append(kwargs), 0, {"action": action}, ENUMS)
    assert created == []


def test_worker_script_imports_and_archives_per_symbol_trade_tails():
    import runpy
    from pathlib import Path
    from alcor_api import market_futu_sdk

    class Rows:
        def __init__(self, rows): self.rows = rows
        def to_dict(self, _): return self.rows

    class Extended(Context):
        def get_market_snapshot(self, symbols):
            return 0, Rows([{"code": symbol, "last_price": 25.1} for symbol in symbols])

        def subscribe(self, symbols, types, **kwargs):
            self.calls.append(("subscribe", list(symbols), types))
            return 0, None

        def get_rt_ticker(self, symbol, num):
            assert num == 500
            return 0, Rows([{"code": symbol, "time": "2026-12-04 19:59:56.405",
                             "sequence": 12, "price": 25.2, "type": "AUTO_MATCH"}])

        def get_rt_data(self, _symbol):
            return -1, None

        def unsubscribe(self, symbols, types):
            self.calls.append(("unsubscribe", list(symbols), types))

    # Match the SDK child loader. A relative import can work in a package-
    # imported unit test and fail when Docker invokes the script by pathname.
    sdk = runpy.run_path(str(Path(market_futu_sdk.__file__)))
    context = Extended()
    symbols = ["US.AAPL", "US.MSFT"]
    result = sdk["collect"](lambda **_: context, 0, {
        "action": "latest", "host": "controlled", "port": 1234, "symbols": symbols,
        "query": {"frame": "latest", "adjust": "none", "session": "AFTER"},
    }, {**ENUMS, "SubType": SimpleNamespace(RT_DATA="source-rt", TICKER="source-tick")})
    assert [row["code"] for row in result["tradeTicks"]] == symbols
    assert ("unsubscribe", symbols, ["source-tick"]) in context.calls
    assert context.closed
