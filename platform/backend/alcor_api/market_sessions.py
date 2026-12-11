"""US demand intent, independent from the observed provider price and clock."""
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from .market_contract import futu_extended_clock


def requested_session(now=None):
    local = (now or datetime.now(UTC)).astimezone(ZoneInfo('America/New_York'))
    minute, day = local.hour * 60 + local.minute, local.weekday()
    # No overnight demand on Friday evening/Saturday or before Sunday evening.
    # Holidays remain provider-authoritative: this is intent, never a quote fact.
    if day == 5 or day == 6 and minute < 1200 or day == 4 and minute >= 1200:
        return 'REGULAR'
    if minute < 240:
        return 'OVERNIGHT' if day in (0,1,2,3,4) else 'REGULAR'
    if minute < 570:return 'PRE'
    if minute < 960:return 'REGULAR'
    if minute < 1200:return 'AFTER'
    return 'OVERNIGHT'


def us_trade_session(stamp, market_state=None):
    """The current provider state only applies to a newly observed print."""
    local = stamp.astimezone(ZoneInfo("America/New_York"))
    close = local.replace(hour=16, minute=0, second=0, microsecond=0)
    if local == close:
        return "REGULAR", "source_trade_clock_window"
    reported = {
        "PRE_MARKET_BEGIN": "PRE", "MORNING": "REGULAR", "AFTERNOON": "REGULAR",
        "AFTER_HOURS_BEGIN": "AFTER", "OVERNIGHT": "OVERNIGHT", "NIGHT_OPEN": "OVERNIGHT",
    }.get(market_state)
    if reported is not None:
        return reported, "provider_market_state"
    for session in ("PRE", "AFTER", "OVERNIGHT"):
        if futu_extended_clock(stamp, session):
            return session, "source_trade_clock_window"
    return "REGULAR", "source_trade_clock_window"
