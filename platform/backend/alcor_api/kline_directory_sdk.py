"""One bounded, read-only OpenD directory call in the isolated SDK process."""

import contextlib
import json
import logging
import sys


def main():
    request = json.load(sys.stdin)
    with contextlib.redirect_stdout(sys.stderr):
        from futu import RET_OK, Market, OpenQuoteContext, SecurityType, TradeDateMarket
        from futu.common.ft_logger import logger

        logger.file_level = logger.console_level = logging.CRITICAL + 1
        for handler in tuple(logger.file_logger.handlers):
            handler.close()
            logger.file_logger.removeHandler(handler)
        venue = request.get("venue")
        context = OpenQuoteContext(host=request["host"], port=request["port"])
        try:
            if venue in ("US", "HK", "SH", "SZ", "BJ"):
                status, frame = context.get_stock_basicinfo(getattr(Market, venue), SecurityType.STOCK)
                if status != RET_OK or len(frame) > 50000:
                    raise ValueError("directory_read")
                # listing_date is deprecated. Never treat it as proof of full coverage.
                rows = [
                    [row.code, row.name, str(row.stock_id), str(getattr(row, "listing_date", ""))]
                    for row in frame.itertuples()
                    if not row.delisting and row.stock_type == SecurityType.STOCK
                ]
            elif request.get("market") in ("US", "HK", "CN"):
                status, rows = context.request_trading_days(
                    market=getattr(TradeDateMarket, request["market"]),
                    start=request["start"],
                    end=request["end"],
                )
                if status != RET_OK:
                    raise ValueError("calendar_read")
            else:
                raise ValueError("venue")
        finally:
            context.close()
    print(json.dumps(rows, ensure_ascii=False))


if __name__ == "__main__":
    main()
