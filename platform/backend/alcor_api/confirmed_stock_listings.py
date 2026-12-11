"""Verified listing identities, available before local artwork or quotes are imported."""

import json
import re
from importlib.resources import files

from .asset_lookup_contract import lookup_codes, normalize


def stock_identity(market, code):
    market = market.upper()
    return market, normalize(market, code)


def listing_material(listing):
    market, code = listing["market"], listing["code"]
    return {
        "id": f"stock:{market}:{code}",
        "type": "stock",
        "market": market,
        "code": code,
        "name": listing["name"],
        "fileVariants": [],
    }


CONFIRMED_LISTINGS = {
    stock_identity(item["market"], item["code"]): item
    for item in json.loads(files("alcor_api").joinpath("data/confirmed-stock-listings.json").read_text())
}
LISTING_MATERIALS = {item["id"]: item for item in map(listing_material, CONFIRMED_LISTINGS.values())}


async def stock_display_name(conn, market, symbol):
    market, symbol = stock_identity(market, symbol)
    codes = lookup_codes({"type": "stock", "market": market, "code": symbol})
    rows = await (await conn.execute(
        """SELECT e.name FROM asset_catalog_entries e
           WHERE e.type='stock' AND upper(e.market)=%s AND upper(e.code)=ANY(%s)
             AND NOT EXISTS (
                 SELECT 1 FROM asset_catalog_tombstones t
                 WHERE t.asset_id=e.id AND t.restored_at IS NULL
             )
           ORDER BY (upper(e.code)=%s) DESC, e.created_at, e.id LIMIT 16""",
        (market, codes, symbol),
    )).fetchall()
    names = [row["name"].strip() for row in rows if row["name"].strip()]
    listing = CONFIRMED_LISTINGS.get((market, symbol))
    if listing:
        names.append(listing["name"])
    return next((name for name in names if re.search(r"[㐀-䶿一-鿿]", name)), names[0] if names else None)
