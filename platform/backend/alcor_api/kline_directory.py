"""Private instrument discovery using only the plan owner's configured OpenD."""

import asyncio
import json
import os
import pwd
import sys
from datetime import date
from pathlib import Path

from .dividend_sources import security
from .market_contract import code

VENUES = {"US": "US", "HK": "HK", "SH": "CN", "SZ": "CN", "BJ": "CN"}


def normalize(market, raw):
    if market not in ("US", "HK", "CN"):
        raise ValueError("unsupported_market")
    symbol = code(market, raw)
    security("futu", market, symbol)
    return symbol


async def fetch(transport, policy, venue):
    return parse(venue, await _request(transport, policy, VENUES[venue], {"venue": venue}))


async def trading_days(transport, policy, market, start, end):
    values = await _request(
        transport, policy, market, {"market": market, "start": start.isoformat(), "end": end.isoformat()}
    )
    if not isinstance(values, list) or not 1 <= len(values) <= 366:
        raise ValueError("calendar_invalid")
    days = set()
    for value in values:
        d = date.fromisoformat(value["time"])
        if (
            not start <= d <= end
            or d in days
            or value["trade_date_type"] not in ("WHOLE", "MORNING", "AFTERNOON")
        ):
            raise ValueError("calendar_day_invalid")
        days.add(d)
    return sorted(days)


async def _request(transport, policy, market, params):
    if (
        policy.source != "futu"
        or policy.fixture
        or market not in policy.markets
        or "bars.day" not in policy.purposes
    ):
        raise ValueError("directory_not_approved")
    target = transport.source_target(policy)
    if target.fixture or target.source != "futu":
        raise ValueError("directory_target_invalid")
    host = await transport.futu_address(target, "")
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-I",
        str(Path(__file__).with_name("kline_directory_sdk.py")),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        env={"PATH": "/usr/bin:/bin", "PYTHONIOENCODING": "utf-8", "HOME": pwd.getpwuid(os.getuid()).pw_dir},
    )
    try:
        async with asyncio.timeout(35):
            process.stdin.write(json.dumps({"host": host, "port": target.port, **params}).encode())
            await process.stdin.drain()
            process.stdin.close()
            data = bytearray()
            while chunk := await process.stdout.read(65536):
                data.extend(chunk)
                if len(data) > 8 * 1024 * 1024:
                    raise ValueError("directory_over_budget")
            if await process.wait() != 0 or transport.source_target(policy).fingerprint != target.fingerprint:
                raise ValueError("directory_unavailable")
            return json.loads(data)
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()


def parse(venue, raw):
    market = VENUES[venue]
    if not isinstance(raw, list) or not 1 <= len(raw) <= 50000:
        raise ValueError("directory_count_invalid")
    rows = {}
    for ticker, name, ident, *dates in raw:
        try:
            listing = date.fromisoformat(dates[0]) if dates else None
        except (TypeError, ValueError):
            listing = None
        if listing and (listing.year < 1800 or listing == date(1970, 1, 1) or listing > date.today()):
            listing = None
        if not isinstance(ticker, str) or not ticker.startswith(venue + "."):
            continue
        try:
            symbol = normalize(market, ticker.split(".", 1)[1])
        except ValueError:
            continue
        # A normalized symbol must still select exactly the instrument OpenD returned.
        if security("futu", market, symbol) != ticker:
            continue
        if not isinstance(name, str) or not isinstance(ident, str) or not ident.isdecimal():
            continue
        if symbol in rows and rows[symbol]["provider_id"] != ident:
            raise ValueError("ambiguous_symbol")
        rows[symbol] = {
            "market": market,
            "code": symbol,
            "name": name[:100],
            "provider_id": ident,
            "listing_day": listing.isoformat() if listing else None,
        }
    if not rows:
        raise ValueError("no_usable_instruments")
    return list(rows.values())
