"""Versioned public metadata edits over AssetCatalog's one transaction core."""

import asyncio
import hashlib
import json
import logging
import math
import re
from functools import cache
from urllib.parse import parse_qs, unquote, urlsplit
from uuid import uuid4

from fastapi import HTTPException
from psycopg.types.json import Jsonb

from .asset_lookup_contract import trim
from .confirmed_stock_listings import CONFIRMED_LISTINGS, LISTING_MATERIALS, listing_material, stock_identity

TYPES = ("stock", "market", "flag", "crypto", "metal", "broker", "group")
V1_TYPES = ("stock", "market", "flag", "crypto", "metal")


def page_number(value, fallback=1, maximum=1000000):
    try:
        raw = trim(value or "")
        number = (
            int(raw, 0)
            if re.fullmatch(r"0[xX][a-fA-F0-9]+|0[bB][01]+|0[oO][0-7]+", raw)
            else float(raw or "0")
        )
        return min(maximum, math.floor(number)) if math.isfinite(number) and number >= 1 else fallback
    except (ValueError, OverflowError):
        return fallback


def identifier(value):
    if isinstance(value, str) and value.startswith("card:") and len(value) <= 2048 and "\\" not in value and not any(ord(c) < 32 for c in value):
        return value
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9:._-]{1,120}", value):
        raise HTTPException(400, "素材标识无效")
    return value


def public_identity(row):
    kind = row["type"]
    market = (row["market"] or "OTHER").upper() if kind in ("stock", "broker") else ""
    if kind == "broker" and market in ("GROUP", "OTHER"):
        market = "OTHER"
    code = (row["market"] if kind == "market" else row["code"]).upper()
    return kind, market, code


def broker_name_key(value):
    """Compare broker names without 证劵/证券, spacing or an account suffix."""
    text = re.sub(r"[\s_\-·]+", "", (value or "").strip())
    text = broker_display_name(text)
    return re.sub(r"(?:账户|帐号|账号)$", "", text).casefold()


def broker_display_name(name):
    return re.sub(r"[证證][券劵卷]", "证券", name)


def broker_internal_code(code):
    return re.fullmatch(r"(?:G[0-9]{13}-[0-9]+|IMG-[0-9A-F]{12,64})", code, re.IGNORECASE) is not None


@cache
def broker_aliases():
    from .legacy_broker_read import PRESETS

    return {
        broker_name_key(alias): ("HTSC" if preset["id"] == "huatai" else preset["id"].upper(), preset["name"])
        for preset in PRESETS
        for alias in (preset["id"], preset["name"], *preset["aliases"])
    }


def broker_code(value):
    return bool(re.fullmatch(r"[A-Z][A-Z0-9._-]{0,34}", value, re.ASCII)) and not broker_internal_code(value)


async def broker_catalog_records(conn, records, legacy_entries, legacy_directory):
    """Collapse broker aliases before search, market counts and pagination."""
    originals = [row for row in legacy_entries if row["type"] == "broker"]
    named, opaque = set(), set()
    for row in originals:
        (opaque if broker_internal_code(row["code"]) else named).add(row["id"])
    # Legacy aliases use different filenames for the exact same bytes. Reuse
    # the file verification cache and avoid digesting unrelated asset classes.
    hashes, named_digests = {}, set()
    if any(source == "legacy-file" and row["id"] in opaque for row, source in records):
        versions = [row["light_version"] for row, source in records if source is False and row.get("light_version")]
        if versions:
            named_digests.update(row["original_sha256"] for row in await (await conn.execute(
                "SELECT original_sha256 FROM system_asset_versions WHERE id=ANY(%s)", (versions,),
            )).fetchall())
        budget = {"bytes": 0}
        for row in originals:
            projected = await legacy_directory.project(row, budget)
            hashes[row["id"]] = {variant["originalSha256"] for variant in projected["fileVariants"]
                                 if not variant["dark"] and variant.get("originalSha256")}
            if row["id"] in named:
                named_digests.update(hashes[row["id"]])

    ranked = sorted(records, key=lambda pair: (
        pair[1] == "legacy-file", not bool(pair[0].get("light_version")),
        broker_internal_code(pair[0]["code"]), pair[0]["name"] != broker_display_name(pair[0]["name"]),
    ))
    names, visible = set(), []
    for row, source in ranked:
        aid, code = row["id"], row["code"]
        name = broker_display_name(row["name"])
        preset = broker_aliases().get(broker_name_key(name))
        display_code, name = preset or (code if broker_code(code) else "", name)
        key = broker_name_key(name)
        if key and key in names:
            continue
        if source == "legacy-file" and aid in opaque and hashes.get(aid, set()) & named_digests:
            continue
        if key:
            names.add(key)
        visible.append(({**row, "name": name, "displayCode": display_code}, source))
    return visible


def stock_image_reference_counts(records):
    """Count declared image references, never decode an entire directory to page it.

    This is directory metadata, not an integrity receipt. Selected items and
    every image response still pass through the unchanged original checks.
    """
    from .asset_web_keys import related_root

    def referenced(row):
        return bool(row.get('light_version') or row.get('dark_version') or row.get('fileVariants'))

    roots = {}
    for row, source in sorted(records, key=lambda pair: (pair[1] == 'legacy-file', str(pair[0].get('created_at') or ''), pair[0]['id'])):
        roots.setdefault((row['market'], row['code'].upper()), referenced(row))
    counts = {}
    for row, _ in records:
        root = related_root(row['market'], row['code'])
        known = roots.get(('US', root), False) if root else referenced(row)
        if known:
            counts[row['market']] = counts.get(row['market'], 0) + 1
    return counts


def fingerprint(data):
    return hashlib.sha256(
        json.dumps(data, sort_keys=True, ensure_ascii=True, allow_nan=False, separators=(",", ":")).encode()
    ).hexdigest()


class AssetManagement:
    def __init__(self, catalog, legacy_directory=None, legacy_card_directory=None):
        self.catalog = catalog
        self.legacy_directory = legacy_directory
        self.legacy_card_directory = legacy_card_directory

    async def prior(self, conn, who, request_id, fp):
        row = await (
            await conn.execute(
                "SELECT * FROM asset_catalog_operations WHERE actor_id=%s AND request_id=%s",
                (who.id, request_id),
            )
        ).fetchone()
        if row and row["fingerprint"] != fp:
            raise HTTPException(409, "原请求编号已用于其他素材操作")
        return row["result"] if row else None

    async def version_for_url(self, conn, url, kind):
        if not url:
            return None
        if not isinstance(url, str) or len(url) > 1024:
            raise HTTPException(400, "图片地址无效")
        parsed = urlsplit(url)
        if parsed.scheme or parsed.netloc or not parsed.path.startswith("/uploads/asset/") or parsed.fragment:
            raise HTTPException(409, "请先在共享素材中登记公共图片原件")
        query = parse_qs(parsed.query)
        if set(query) - {"sha256"} or (
            "sha256" in query
            and (len(query["sha256"]) != 1 or not re.fullmatch(r"[a-f0-9]{64}", query["sha256"][0]))
        ):
            raise HTTPException(400, "图片摘要参数无效")
        row = await (
            await conn.execute(
                """SELECT v.id FROM system_asset_versions v LEFT JOIN system_asset_paths p ON p.current_version=v.id
            WHERE v.public_path=%s AND v.kind='asset' AND v.folder=%s
            AND ((%s::text IS NULL AND p.current_version=v.id) OR v.served_sha256=%s) ORDER BY v.created_at DESC LIMIT 1""",
                (parsed.path, kind, query.get("sha256", [None])[0], query.get("sha256", [None])[0]),
            )
        ).fetchone()
        if not row:
            raise HTTPException(409, "请先在共享素材中登记公共图片原件")
        image, _ = await self.catalog.image(conn, str(row["id"]), kind)
        if not image:
            raise HTTPException(409, "公共图片原件缺失或尚未核对")
        return str(row["id"])

    async def write(self, who, request_id, expected, raw, *, restore=False, rename=False, connection=None, broker_market_scope=("US", "HK", "CN")):
        if rename and connection is None:
            # Same identity -> catalog -> system image lock order as camera uploads.
            from .system_assets import SystemAssets
            async with self.catalog.context(who, True) as conn:
                if str(raw.get("id", "")).startswith("card:") or self.legacy_card_directory is not None:
                    await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended('card-catalog',0))")
                async with SystemAssets(self.catalog.db).context(who, True, connection=conn):
                    return await self.write(who, request_id, expected, raw, restore=restore, rename=True, connection=conn, broker_market_scope=broker_market_scope)
        if not isinstance(raw, dict) or set(raw) - {
            "id",
            "type",
            "market",
            "code",
            "name",
            "imageVersion",
            "darkImageVersion",
            "brokerMarkets",
            "url",
            "urlDark",
        }:
            raise HTTPException(400, "素材字段无效")
        if type(restore) is not bool:
            raise HTTPException(400, "恢复标记无效")
        fp = fingerprint(["asset-management", expected, raw, restore, rename])
        context = self.catalog.context(who, True) if connection is None else self.catalog.context(who, True, connection=connection)
        async with context as conn:
            if prior := await self.prior(conn, who, request_id, fp):
                return prior
            current = (
                await (await conn.execute("SELECT revision FROM asset_catalog_scope FOR UPDATE")).fetchone()
            )["revision"]
            if type(expected) is not int or expected != current or expected >= 9007199254740990:
                raise HTTPException(409, "公共素材目录已变化，请重新读取")
            legacy = None
            if rename and self.legacy_card_directory is not None:
                from .card_public_assets import CardPublicAssets
                cards = CardPublicAssets(self.catalog.db, self.legacy_card_directory)
                source = await cards.source(raw.get("id"))
                if source is not None:
                    return await self.rename_card(conn, who, request_id, expected, raw, fp, cards, source)
            if rename:
                aid = identifier(raw.get("id"))
                old = await (
                    await conn.execute("SELECT * FROM asset_catalog_entries WHERE id=%s", (aid,))
                ).fetchone()
                if not old and self.legacy_directory is not None:
                    legacy = next((row for row in await self.legacy_directory.entries() if row["id"] == aid and row["type"] in TYPES), None)
                if not old and legacy is None:
                    legacy = LISTING_MATERIALS.get(aid)
                if not old and legacy is None:
                    from .legacy_asset_directory import MARKET_NAMES
                    key = aid.removeprefix("market:")
                    if aid.startswith("market:") and key in MARKET_NAMES and key != "SPX":
                        legacy = {"type": "market", "market": key, "code": key, "fileVariants": []}
                if not old and legacy is None:
                    raise HTTPException(404, "素材不存在")
                row = old or legacy
                kind, market, code = row["type"], row["market"], row["code"]
                name = raw.get("name")
                if not isinstance(name, str) or not trim(name):
                    raise HTTPException(400, "缺少素材名称")
            else:
                kind = raw.get("type")
                if kind not in TYPES:
                    raise HTTPException(409, "此类素材由原领域管理，当前目录仅提供只读投影")
                if any(not isinstance(raw.get(key, ""), str) for key in ("market", "code", "name")):
                    raise HTTPException(400, "素材字段无效")
                market = trim(raw.get("market") or "OTHER").upper()
                code = trim(raw.get("code", "")).upper()
                if kind in ("stock", "market") and not market:
                    raise HTTPException(400, "缺少市场标识")
                if kind not in ("market", "group") and not code:
                    raise HTTPException(400, "缺少素材代码")
                aid = identifier(
                    raw.get("id")
                    or (
                        "market:" + market
                        if kind == "market"
                        else kind + ":" + code
                        if kind in ("flag", "crypto", "metal") or kind == "broker" and market in ("GROUP", "OTHER")
                        else "broker:" + market + ":" + code
                        if kind == "broker"
                        else "stock:" + market + ":" + code
                    )
                )
                old = await (
                    await conn.execute("SELECT * FROM asset_catalog_entries WHERE id=%s", (aid,))
                ).fetchone()
                name = raw.get("name") or code or market
            tombstone = await (
                await conn.execute(
                    "SELECT * FROM asset_catalog_tombstones WHERE asset_id=%s AND restored_at IS NULL", (aid,)
                )
            ).fetchone()
            if tombstone and not restore:
                raise HTTPException(409, "素材已删除；请显式确认恢复")
            before = dict(old) if old else None
            if old and any(old[k] != v for k, v in (("type", kind), ("market", market), ("code", code))):
                raise HTTPException(409, "素材身份不可改写，请使用新标识")
            light = str(old["light_version"]) if old and old["light_version"] else None
            dark = str(old["dark_version"]) if old and old["dark_version"] else None
            if legacy and legacy["fileVariants"]:
                # Register exact original bytes in the existing immutable store. The source
                # directory stays untouched; new image versions and the label commit together.
                from pathlib import Path
                from .system_assets import SystemAssets
                images = SystemAssets(self.catalog.db)
                for variant in legacy["fileVariants"]:
                    is_dark = variant.get("darkVariant", False)
                    if (is_dark and dark) or (not is_dark and light):
                        continue
                    source = await asyncio.to_thread(self.legacy_directory.read_original, variant["relativePath"])
                    image = await images.apply(conn, who.id, {"kind": "asset", "folder": kind, "market": market, "code": (code if re.fullmatch(r"[A-Z0-9][A-Z0-9._:-]{0,34}", code) else "IMG-" + hashlib.sha256(code.encode()).hexdigest()[:16]) + ("-dark" if is_dark else ""), "name": name}, Path(variant["relativePath"]).name, source, source_original=True)
                    if is_dark:
                        dark = image["version"]
                    else:
                        light = image["version"]
                await conn.execute("UPDATE system_asset_scope SET revision=revision+1 WHERE namespace='system_public'")
            if not rename:
                if "imageVersion" in raw:
                    light = raw["imageVersion"] or None
                elif raw.get("url"):
                    light = await self.version_for_url(conn, raw["url"], kind)
                if "darkImageVersion" in raw:
                    dark = raw["darkImageVersion"] or None
                elif "urlDark" in raw:
                    dark = await self.version_for_url(conn, raw["urlDark"], kind)
            if tombstone:
                await conn.execute(
                    "UPDATE asset_catalog_tombstones SET restored_at=clock_timestamp(),restored_by=%s,restored_request_id=%s WHERE asset_id=%s",
                    (who.id, request_id, aid),
                )
            broker_markets = raw.get("brokerMarkets")
            if broker_markets is not None and (kind != "broker" or not isinstance(broker_markets, list) or len(broker_markets) > len(broker_market_scope) or any(v not in broker_market_scope for v in broker_markets) or len(set(broker_markets)) != len(broker_markets)):
                raise HTTPException(400, "券商市场分类无效")
            entry = {
                "id": aid,
                "type": kind,
                "market": market,
                "code": code,
                "name": name,
                "imageVersion": light,
                "darkImageVersion": dark,
            }
            text = json.dumps(
                {"version": 1, "publicMetadataConfirmed": True, "entries": [entry]},
                ensure_ascii=True,
                separators=(",", ":"),
            )
            action = "restore" if tombstone else "rename" if rename else "upsert"
            result = await self.catalog.import_locked(
                conn,
                who,
                request_id,
                expected,
                hashlib.sha256(text.encode()).hexdigest(),
                text,
                "管理员素材登记",
                managed=action,
                operation_fingerprint=fp,
                broker_markets=broker_markets,
            )
            await self.event(conn, who, request_id, aid, action, before, result["asset"], result)
            from .asset_lookup_catalog import invalidate_original_cache
            invalidate_original_cache()
            return result

    async def event(self, conn, who, request_id, aid, kind, before, after, result):
        # Snapshots use the public projection rather than credentials/actor state.
        if before and "created_at" in before:
            before = {
                **{k: before[k] for k in ("id", "type", "market", "code", "name", "material_state")},
                "imageVersion": str(before["light_version"]) if before["light_version"] else None,
                "darkImageVersion": str(before["dark_version"]) if before["dark_version"] else None,
                "sourceId": str(before["source_id"]),
            }
        await conn.execute(
            "INSERT INTO asset_catalog_management_events(id,actor_id,request_id,asset_id,kind,before_snapshot,after_snapshot,result) VALUES(%s,%s,%s,%s,%s,%s,%s,%s)",
            (
                uuid4(),
                who.id,
                request_id,
                aid,
                kind,
                Jsonb(before) if before is not None else None,
                Jsonb(after) if after is not None else None,
                Jsonb(result),
            ),
        )
        await conn.execute(
            "INSERT INTO audit_events(actor_id,action,target_id,request_id) VALUES(%s,%s,%s,%s)",
            (who.id, "asset-catalog." + kind, aid, request_id),
        )

    async def rename_card(self, conn, who, request_id, expected, raw, fp, cards, source):
        from pathlib import Path
        from .system_assets import SystemAssets
        name = raw.get("name")
        if not isinstance(name, str) or not trim(name) or len(name) > 120:
            raise HTTPException(400, "请输入 1–120 字的素材名称")
        old = await (await conn.execute("SELECT * FROM card_catalog_public_index WHERE image_path=%s", (source['originalImageUrl'],))).fetchone()
        version = old['image_version'] if old else None
        if version is None:
            directory = self.legacy_directory if source['relativePath'].startswith('asset/') else self.legacy_card_directory
            data = await asyncio.to_thread(directory.read_original, source['relativePath'])
            image = await SystemAssets(self.catalog.db).apply(conn, who.id, {"kind":"asset", "folder":"card", "name":"卡面图片", "code":""}, Path(source['relativePath']).name, data, source_original=True)
            version = image['version']
            await conn.execute("UPDATE system_asset_scope SET revision=revision+1 WHERE namespace='system_public'")
        binding = await cards.bind(conn, who, expected, raw['id'], version, name=trim(name))
        asset = {**source, "name": trim(name), "code": trim(name).upper(), "readOnly": False}
        result = {"requestId": str(request_id), "state":"completed", "revision":binding['revision'], "asset":asset}
        await conn.execute("INSERT INTO asset_catalog_operations(actor_id,request_id,fingerprint,result) VALUES(%s,%s,%s,%s)", (who.id, request_id, fp, Jsonb(result)))
        await self.event(conn, who, request_id, raw['id'], 'rename', None, asset, result)
        return result

    async def delete(self, who, request_id, expected, aid, *, connection=None, restore=False):
        aid = identifier(aid)
        fp = fingerprint(["asset-restore" if restore else "asset-delete", expected, aid])
        context = self.catalog.context(who, True) if connection is None else self.catalog.context(who, True, connection=connection)
        async with context as conn:
            if prior := await self.prior(conn, who, request_id, fp):
                return prior
            await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended('card-catalog',0))")
            current = (await (await conn.execute("SELECT revision FROM asset_catalog_scope FOR UPDATE")).fetchone())["revision"]
            if type(expected) is not int or expected != current or expected >= 9007199254740990:
                raise HTTPException(409, "公共素材目录已变化，请重新读取")
            row = await (await conn.execute("SELECT * FROM asset_catalog_entries WHERE id=%s", (aid,))).fetchone()
            source = None
            if self.legacy_card_directory is not None:
                from .card_public_assets import CardPublicAssets
                source = await CardPublicAssets(self.catalog.db, self.legacy_card_directory).source(aid)
            legacy = next((r for r in await self.legacy_directory.entries() if r['id'] == aid), None) if self.legacy_directory is not None and row is None and source is None else None
            if row is None and source is None and legacy is None:
                legacy = LISTING_MATERIALS.get(aid)
            tombstone = await (await conn.execute("SELECT * FROM asset_catalog_tombstones WHERE asset_id=%s AND restored_at IS NULL", (aid,))).fetchone()
            material = row or source or legacy
            if material and material["type"] not in (*TYPES, "card"):
                raise HTTPException(400, "素材分类无效")
            if material and material['type'] == 'market':
                market_alias = 'market:' + (material['market'] or material['code']).upper()
            else:
                from .legacy_asset_directory import MARKET_NAMES
                market_alias = aid if aid.startswith('market:') and aid[7:] in MARKET_NAMES else None
            if restore:
                if not tombstone:
                    raise HTTPException(409, "素材未移除，请重新读取")
                await conn.execute("UPDATE asset_catalog_tombstones SET restored_at=clock_timestamp(),restored_by=%s,restored_request_id=%s WHERE asset_id=%s", (who.id, request_id, aid))
            else:
                await conn.execute("INSERT INTO asset_catalog_tombstones(asset_id,deleted_by,request_id) VALUES(%s,%s,%s) ON CONFLICT(asset_id) DO UPDATE SET deleted_at=clock_timestamp(),deleted_by=excluded.deleted_by,request_id=excluded.request_id,restored_at=NULL,restored_by=NULL,restored_request_id=NULL", (aid, who.id, request_id))
            if market_alias and market_alias != aid:
                if restore:
                    await conn.execute("UPDATE asset_catalog_tombstones SET restored_at=clock_timestamp(),restored_by=%s,restored_request_id=%s WHERE asset_id=%s", (who.id, request_id, market_alias))
                else:
                    await conn.execute("INSERT INTO asset_catalog_tombstones(asset_id,deleted_by,request_id) VALUES(%s,%s,%s) ON CONFLICT(asset_id) DO UPDATE SET deleted_at=clock_timestamp(),deleted_by=excluded.deleted_by,request_id=excluded.request_id,restored_at=NULL,restored_by=NULL,restored_request_id=NULL", (market_alias,who.id,request_id))
            if source is not None:
                await conn.execute("UPDATE card_catalog_public_index SET deleted_at=" + ("NULL" if restore else "clock_timestamp()") + " WHERE image_path=%s", (source['originalImageUrl'],))
            result = {"requestId": str(request_id), "state": "completed", "kind": "restore" if restore else "delete", "id": aid, "deleted": not restore, "alreadyAbsent": row is None and source is None and legacy is None, "revision": current + 1}
            await conn.execute("UPDATE asset_catalog_scope SET revision=revision+1")
            await conn.execute("INSERT INTO asset_catalog_operations(actor_id,request_id,fingerprint,result) VALUES(%s,%s,%s,%s)", (who.id, request_id, fp, Jsonb(result)))
            await self.event(conn, who, request_id, aid, result['kind'], dict(row) if row else None, None, result)
            from .asset_lookup_catalog import invalidate_original_cache
            invalidate_original_cache()
            return result

    async def web_icons(self, kind, selected):
        from .asset_lookup_contract import image_key
        from .asset_web_keys import icon_rows, related_icons, related_root, stock_codes

        # Icon maps carry artwork only. Read every requested identity, version
        # and related underlying in bounded statements instead of projecting
        # source metadata per row and discarding it.
        requested = []
        for item in selected:
            if kind == "stock":
                market = item["market"].strip().upper()
                if not market:
                    continue
                for code in stock_codes(market, item["code"]):
                    requested.append((market, code))
            else:
                code = str(item).strip().upper()
                if code:
                    requested.append(("", code))

        pairs = list(dict.fromkeys(requested))
        roots = dict.fromkeys(root for market, code in pairs if kind == "stock" and (root := related_root(market, code)))
        pairs = list(dict.fromkeys([*pairs, *(("US", root) for root in roots)]))

        async with self.catalog.context() as conn:
            removed = {r["asset_id"] for r in await (await conn.execute("SELECT asset_id FROM asset_catalog_tombstones WHERE restored_at IS NULL")).fetchall()}
            rows = []
            if pairs and kind == "stock":
                rows = await (
                    await conn.execute(
                        """SELECT e.id,e.type,e.market,e.code,e.light_version,
                        lv.kind AS light_kind,lv.folder AS light_folder,
                        lv.served_sha256 AS light_sha256,lv.served_size AS light_size
                        FROM asset_catalog_entries e
                        LEFT JOIN system_asset_versions lv ON lv.id=e.light_version
                        JOIN unnest(%s::text[],%s::text[]) req(market,code)
                          ON upper(e.market)=req.market AND upper(e.code)=req.code
                        WHERE e.type=%s
                        ORDER BY e.created_at,e.id""",
                        ([market for market, _ in pairs], [code for _, code in pairs], kind),
                    )
                ).fetchall()
            elif pairs:
                rows = await (
                    await conn.execute(
                        """SELECT e.id,e.type,e.market,e.code,e.light_version,
                        lv.kind AS light_kind,lv.folder AS light_folder,
                        lv.served_sha256 AS light_sha256,lv.served_size AS light_size
                        FROM asset_catalog_entries e
                        LEFT JOIN system_asset_versions lv ON lv.id=e.light_version
                        WHERE e.type=%s AND upper(e.code)=ANY(%s)
                        ORDER BY e.created_at,e.id""",
                        (kind, [code for _, code in pairs]),
                    )
                ).fetchall()
            index = {}
            budget_versions = {}
            seen_ids = set()
            for row in rows:
                if row["id"] not in seen_ids:
                    seen_ids.add(row["id"])
                    key = (row["market"].upper() if kind == "stock" else "", row["code"].upper())
                    index.setdefault(key, []).append(row)
                version_id = row.get("light_version")
                if version_id and row.get("light_sha256") is not None:
                    budget_versions[str(version_id)] = {
                        "id": version_id,
                        "kind": row["light_kind"],
                        "folder": row["light_folder"],
                        "served_sha256": row["light_sha256"],
                        "served_size": row["light_size"],
                    }
            budget = {"bytes": 0, "verified": set(), "versions": budget_versions}

            async def light_url(row):
                identifier = str(row["light_version"]) if row.get("light_version") else None
                if not identifier:
                    return ""
                image, _state = await self.catalog.image(conn, identifier, row["type"], budget)
                return (
                    "/api/asset-image/" + image_key(row["id"], "light") + "?v=" + image["served_sha256"][:12]
                    if image
                    else ""
                )

            async def legacy_candidate(asset_kind, market, code):
                if self.legacy_directory is None:
                    return None
                for candidate in await self.legacy_directory.matching(asset_kind, market, [code]):
                    if candidate["id"] not in removed:
                        return candidate
                return None

            async def legacy_project(candidate):
                return "" if candidate is None else (await self.legacy_directory.project(candidate, budget)).get("imageUrl") or ""

            async def legacy_url(market, code, asset_kind=kind):
                return await legacy_project(await legacy_candidate(asset_kind, market, code))

            async def inherited_url(root):
                candidates = index.get(("US", root)) or []
                if candidates:
                    return "" if candidates[0]["id"] in removed else await light_url(candidates[0])
                return await legacy_url("US", root, "stock")

            mapping = {}
            for root in roots:
                if url := await inherited_url(root):
                    mapping["US:" + root] = url
            for item in selected:
                if kind == "stock":
                    market = item["market"].strip().upper()
                    if not market:
                        continue
                    requested_code = item["code"].strip().upper()
                    # Populate product aliases from their underlying, even on an ETF-only read.
                    if related_root(market, requested_code) or (market == "US" and requested_code in roots):
                        continue
                    for code in stock_codes(market, item["code"]):
                        entries = index.get((market, code)) or []
                        row = next((candidate for candidate in entries if candidate["id"] not in removed), None)
                        if row is not None:
                            url = await light_url(row)
                            # A registered entry can outlive its verified image
                            # bytes; the licensed legacy original still stands in.
                            if not url:
                                url = await legacy_url(market, code)
                        elif not entries:
                            # Registered absence/deletion is authoritative;
                            # filenames cannot restore it.
                            legacy = await legacy_candidate(kind, market, code)
                            if legacy is None:
                                continue
                            row = legacy
                            url = await legacy_project(legacy)
                        else:
                            url = ""
                        if not url:
                            continue
                        mapping[row["market"].upper() + ":" + row["code"].upper()] = url
                        mapping[market + ":" + requested_code] = url
                        break
                else:
                    code = str(item).strip().upper()
                    if not code:
                        continue
                    entries = index.get(("", code)) or []
                    row = next((candidate for candidate in entries if candidate["id"] not in removed), None)
                    if row is not None:
                        url = await light_url(row) or await legacy_url("", code)
                    elif not entries:
                        url = await legacy_url("", code)
                    else:
                        url = ""
                    if url:
                        mapping[code] = url
            return {"assets": icon_rows(kind, related_icons(mapping) if kind == "stock" else mapping)}

    async def icon_projection(self, conn, row, budget):
        """Light artwork only for first-screen icon maps; source metadata is not read."""
        from .asset_lookup_contract import image_key

        identifier = str(row["light_version"]) if row.get("light_version") else None
        image, _state = await self.catalog.image(conn, identifier, row["type"], budget, verify_bytes=False)
        return {
            "id": row["id"],
            "type": row["type"],
            "market": row["market"],
            "code": row["code"],
            "name": row["name"],
            "url": image["public_path"] + "?sha256=" + image["served_sha256"] if image else "",
            "imageUrl": "/api/asset-image/" + image_key(row["id"], "light") + "?v=" + image["served_sha256"][:12] if image else "",
            "urlDark": "",
            "imageUrlDark": "",
        }

    async def stock_markets(self):
        """Availability is based on verified public images, never market quotes."""
        async with self.catalog.context() as conn:
            removed = {r["asset_id"] for r in await (await conn.execute("SELECT asset_id FROM asset_catalog_tombstones WHERE restored_at IS NULL")).fetchall()}
            rows = await (await conn.execute("SELECT e.* FROM asset_catalog_entries e WHERE type='stock' AND NOT EXISTS(SELECT 1 FROM asset_catalog_tombstones t WHERE t.asset_id=e.id AND t.restored_at IS NULL) ORDER BY market,code LIMIT 5001")).fetchall()
            if len(rows) > 5000:
                raise HTTPException(503, "股票素材超过核对预算")
            known = {public_identity(row) for row in rows}
            if removed:
                tombstoned = await (await conn.execute(
                    "SELECT type,market,code FROM asset_catalog_entries WHERE type='stock' AND id=ANY(%s)",
                    (list(removed),),
                )).fetchall()
                known.update(public_identity(row) for row in tombstoned)
            legacy = [row for row in await self.legacy_directory.entries() if row['type'] == 'stock' and row['id'] not in removed and public_identity(row) not in known] if self.legacy_directory else []
            available = set(); budget = {'bytes': 0, 'verified': set()}; cache = {}
            for row, readonly in [*[(r, False) for r in rows], *[(r, True) for r in legacy]]:
                market = row['market']
                if market in available:
                    continue
                projected = await self.legacy_directory.project(row, budget) if readonly else await self.catalog.project(conn, row, cache, budget)
                if projected.get('imageUrl'):
                    available.add(market)
            return sorted(available)

    async def warm_default_previews(self):
        """Preverify the original 500-row page without holding a database connection during I/O."""
        try:
            selected = await self.listing(page_size=500, preview_files_only=True)
            budget = {"bytes": 0}
            for directory, row in selected:
                for variant in row.get("fileVariants", [row]):
                    # One allowlisted original at a time. A card face can be up to
                    # 20 MiB. Yield between chunks before the 64 MiB budget.
                    if budget["bytes"] >= 32 * 1024 * 1024:
                        await asyncio.sleep(0.25)
                        budget = {"bytes": 0}
                    await directory.project(variant, budget)
        except Exception:
            logging.getLogger(__name__).warning("default_asset_preview_warmup_failed", exc_info=True)

    async def listing(
        self,
        *,
        kind=None,
        q="",
        market=None,
        page=1,
        page_size=10,
        clamp=False,
        sort=None,
        direction="asc",
        deleted=False,
        connection=None,
        directory=None,
        icons_only=False,
        preview_files_only=False,
    ):
        from .card_catalog import published_card_assets

        context = self.catalog.context() if connection is None else self.catalog.context(connection=connection)
        async with context as conn:
            removed = {r["asset_id"] for r in await (await conn.execute("SELECT asset_id FROM asset_catalog_tombstones WHERE restored_at IS NULL")).fetchall()}
            rows = await (
                await conn.execute(
                    """SELECT e.* FROM asset_catalog_entries e WHERE type=ANY(%s) AND (%s::text IS NULL OR type=%s)
                AND (%s::text IS NULL OR market=%s) AND EXISTS(SELECT 1 FROM asset_catalog_tombstones t WHERE t.asset_id=e.id AND t.restored_at IS NULL)=%s
                ORDER BY type,market,code LIMIT 5001""",
                    (list(TYPES), kind, kind, market, market, deleted),
                )
            ).fetchall()
            cards = (
                await published_card_assets(conn, limit=5001, include_deleted=deleted)
                if kind in (None, "card")
                else []
            )
            if len(rows) > 5000 or len(cards) > 5000:
                raise HTTPException(503, "素材列表超过读取预算，请缩小分类和筛选范围")
            records = [(row, False) for row in rows] + [
                (card, True) for card in cards if (card["id"] in removed) == deleted and (market is None or card["market"] == market)
            ]
            known_card_ids = {row["id"] for row in cards}
            # A physical file already represented by a registered asset
            # version must not appear again as a legacy filename row.
            known_paths = (
                {unquote(row["public_path"]) for row in await (await conn.execute("SELECT public_path FROM system_asset_paths")).fetchall()}
                if self.legacy_directory is not None
                else set()
            )
            if self.legacy_card_directory is not None and kind in (None, "card"):
                known_paths |= {unquote(row["image_path"]) for row in await (await conn.execute("SELECT image_path FROM card_catalog_public_index")).fetchall()}
                for card in await self.legacy_card_directory.entries():
                    if (card["id"] in removed) == deleted and card["id"] not in known_card_ids and unquote(card["originalImageUrl"]) not in known_paths and (market is None or card["market"] == market):
                        records.append((card, "legacy-card"))
            listing_rows = []
            if self.legacy_directory is not None or (directory is not None and kind == "stock"):
                # Any registered row, including a tombstone, suppresses the filename fallback.
                known_rows = await (await conn.execute(
                    "SELECT type,market,code,name FROM asset_catalog_entries WHERE (%s::text IS NULL OR type=%s)",
                    (kind, kind),
                )).fetchall()
            else:
                known_rows = []
            legacy_entries = await self.legacy_directory.entries() if self.legacy_directory is not None else []
            if self.legacy_directory is not None:
                known = {public_identity(r) for r in known_rows}
                known_brokers = {key for row in known_rows if row["type"] == "broker" and (key := broker_name_key(row["name"]))}
                for entry in legacy_entries:
                    if (kind is not None and entry["type"] != kind) or entry["type"] not in (*TYPES, "card"):
                        continue
                    if entry["type"] == "card" and (entry["id"] in known_card_ids or unquote(entry["legacyPath"]) in known_paths):
                        continue
                    if entry["type"] == "broker" and (name_key := broker_name_key(entry["name"])) and name_key in known_brokers:
                        continue
                    if entry["type"] != "card" and unquote(entry["legacyPath"]) in known_paths:
                        continue
                    key = public_identity(entry)
                    if (entry["id"] in removed) == deleted and key not in known and (kind is None or entry["type"] == kind) and (market is None or entry["market"] == market):
                        records.append((entry, "legacy-file"))
                        known.add(key)
            if kind in (None, "flag"):
                from .legacy_asset_directory import REGION_NAMES
                records = [
                    ({**row, "name": REGION_NAMES.get(row["code"].upper(), row["name"])}, source)
                    if row["type"] == "flag" and (row["name"] or "").strip().upper() in ("", row["code"].upper())
                    else (row, source)
                    for row, source in records
                ]
            if directory is not None and kind == "stock":
                existing = {
                    stock_identity(row["market"], row["code"])
                    for row in (*known_rows, *legacy_entries)
                    if row["type"] == "stock"
                }
                listing_rows = [
                    row for row in LISTING_MATERIALS.values()
                    if stock_identity(row["market"], row["code"]) not in existing
                ]
                records.extend((row, "placeholder") for row in listing_rows if (row["id"] in removed) == deleted)
                if not deleted:
                    public_materials = (
                        listing_material(item)
                        for item in directory.get("publicListings", ())
                        if stock_identity(item["market"], item["code"]) not in existing
                        and stock_identity(item["market"], item["code"]) not in CONFIRMED_LISTINGS
                    )
                    records.extend(
                        ({**row, "listingCandidate": True}, "placeholder")
                        for row in public_materials if row["id"] not in removed
                    )
            if deleted and kind in (None, 'market'):
                from .legacy_asset_directory import MARKET_NAMES
                represented = {r['market'] for r,_ in records if r['type']=='market'}
                for aid in sorted(removed):
                    key = aid.removeprefix('market:')
                    if aid.startswith('market:') and key in MARKET_NAMES and key not in represented:
                        records.append(({'id':aid,'type':'market','market':key,'code':key,'name':MARKET_NAMES[key],'imageUrl':'','readOnly':True},'placeholder'))
            if directory is not None and kind == "broker" and not deleted:
                records = await broker_catalog_records(conn, records, legacy_entries, self.legacy_directory)
            market_counts, removed_count = {}, 0
            if directory is not None:
                removed_count = (await (await conn.execute("SELECT count(*) AS n FROM asset_catalog_tombstones t JOIN asset_catalog_entries e ON e.id=t.asset_id WHERE t.restored_at IS NULL AND e.type=%s", (kind,))).fetchone())["n"]
                registered_ids = {r["id"] for r in await (await conn.execute("SELECT id FROM asset_catalog_entries WHERE type=%s", (kind,))).fetchall()}
                if self.legacy_directory is not None:
                    removed_count += sum(1 for r in legacy_entries if r["type"] == kind and r["id"] in removed and r["id"] not in registered_ids)
                removed_count += sum(row["id"] in removed for row in listing_rows)
                if kind == "card":
                    removed_count += (await (await conn.execute("SELECT count(*) AS n FROM card_catalog_public_index WHERE deleted_at IS NOT NULL")).fetchone())["n"]
                if kind == "stock" and not deleted:
                    market_counts = stock_image_reference_counts(records)
                if kind == "broker" and not deleted:
                    # Broker artwork is classified by the markets the broker
                    # serves; the filter must not list markets with no artwork.
                    for row, _source in records:
                        markets = row.get("material_state", {}).get("brokerMarkets") or row.get("brokerMarkets") or []
                        for code in {str(value).upper() for value in markets if value}:
                            market_counts[code] = market_counts.get(code, 0) + 1
                selected_market = directory.get("market", "ALL")
                if selected_market != "ALL":
                    records = [(r, source) for r, source in records if selected_market in r.get("material_state", {}).get("brokerMarkets", r.get("brokerMarkets", []))] if kind == "broker" else [(r, source) for r, source in records if r["market"] == selected_market]
            query = trim(q)
            public_listing_identities = {
                stock_identity(item["market"], item["code"]) for item in (directory or {}).get("publicListings", ())
            }

            def listing_name(row):
                if directory is None or row["type"] != "stock":
                    return ""
                listing = CONFIRMED_LISTINGS.get(stock_identity(row["market"], row["code"]))
                return listing["name"].upper() if listing else ""

            if sort is not None:
                from .asset_web_paging import sqlite_like_contains

                records = [
                    (row, card)
                    for row, card in records
                    if not query
                    or any(sqlite_like_contains(row.get(field, ""), query) for field in ("code", "name", "bank", "market"))
                ]
            else:
                records = [
                    (row, card)
                    for row, card in records
                    if not query
                    or query.upper() in row["code"].upper()
                    or query.upper() in row["name"].upper()
                    or query.upper() in row.get("displayCode", "").upper()
                    or query.upper() in listing_name(row)
                    or (public_listing_identities and row["type"] == "stock"
                        and stock_identity(row["market"], row["code"]) in public_listing_identities)
                ]
            review_count = None
            if directory is not None and kind == "stock" and not deleted:
                from .asset_web_keys import stock_needs_underlying_review

                needs_review = [pair for pair in records if stock_needs_underlying_review(pair[0])]
                review_count = len(needs_review)
                if directory.get("reviewOnly"):
                    records = needs_review
            records.sort(key=lambda pair: (pair[0]["type"], pair[0]["market"], pair[0]["code"]))
            if sort is not None:
                records.sort(key=lambda pair: pair[0]["code"])
                if sort in ("name", "code"):
                    records.sort(key=lambda pair: pair[0][sort], reverse=direction == "desc")
            if kind == 'flag' and sort in (None, 'rank'):
                from .legacy_asset_directory import REGION_NAMES
                order = {code:index for index,code in enumerate(REGION_NAMES)}
                records.sort(key=lambda pair: order.get(pair[0]['code'].upper(), len(order)))
            if directory is not None and kind == "broker":
                positions = {aid: i for i, aid in enumerate(directory.get("brokerOrder", []))}
                records.sort(key=lambda pair: (positions.get(pair[0]["id"], len(positions)), pair[0]["name"].casefold()))
            if directory is not None and kind == "market":
                positions = {}
                for code in directory.get("marketOrder", []):
                    positions.setdefault(code, len(positions))
                records.sort(key=lambda pair: positions.get(pair[0]["market"], len(positions)))
            elif directory is not None and kind != "broker":
                records.sort(key=lambda pair: pair[0]["code"])
            if directory is not None and kind == "stock" and query:
                needle = query.upper()
                records.sort(key=lambda pair: needle not in (pair[0]["code"].upper(), pair[0]["name"].upper(), listing_name(pair[0])))
            total = len(records)
            if clamp:
                page = min(page, max(1, math.ceil(total / page_size)))
            selected = records[(page - 1) * page_size : page * page_size]
            if preview_files_only:
                directories = {"legacy-file": self.legacy_directory, "legacy-card": self.legacy_card_directory}
                return [(directories[source], row) for row, source in selected if source in directories]
            cache = {}
            budget = {"bytes": 0, "verified": set(), "skip_file_check": True}
            # Load every light/dark version for this page in one statement.
            # Re-reading and hashing each icon here made a 100-row page issue
            # hundreds of queries and file reads while holding the event loop.
            identifiers = set()
            for row, source in selected:
                if source is False:
                    for field in ("light_version", "dark_version"):
                        if row.get(field):
                            identifiers.add(str(row[field]))
                elif source is True and row.get("imageVersion"):
                    identifiers.add(str(row["imageVersion"]))
            if identifiers:
                budget["versions"] = {
                    str(version["id"]): version
                    for version in await (
                        await conn.execute(
                            "SELECT * FROM system_asset_versions WHERE id=ANY(%s)", (list(identifiers),)
                        )
                    ).fetchall()
                }
            catalog_ids = [row["id"] for row, source in selected if source is False]
            if catalog_ids and not icons_only:
                from .asset_source_evidence import preload_creation_origins
                from .asset_source_metadata import preload as preload_metadata
                budget["origins"] = await preload_creation_origins(conn, catalog_ids)
                budget["metadata"] = await preload_metadata(conn, catalog_ids)
            # Only filesystem projections run concurrently. Keep SQL and the
            # final response in page order, and share the existing byte limit.
            projected_files = {}
            files = [row for row, source in selected if source == "legacy-file"]
            for offset in range(0, len(files), 4):
                batch = files[offset:offset + 4]
                results = await asyncio.gather(
                    *(self.legacy_directory.project(row, budget) for row in batch),
                    return_exceptions=True,
                )
                for row, result in zip(batch, results, strict=True):
                    if isinstance(result, BaseException):
                        raise result
                    projected_files[row["id"]] = result
            assets = []
            for row, card in selected:
                if card == "placeholder":
                    assets.append(row)
                    continue
                if card == "legacy-card":
                    assets.append(await self.legacy_card_directory.project(row, budget))
                    continue
                if card == "legacy-file":
                    assets.append(
                        await self.catalog.material_display(
                            conn, projected_files[row["id"]], cache, budget,
                            verify_bytes=False,
                        )
                    )
                    continue
                if not card:
                    assets.append(
                        await self.icon_projection(conn, row, budget)
                        if icons_only
                        else {
                            **await self.catalog.project(
                                conn, row, cache, budget, verify_bytes=False
                            ),
                            "deleted": deleted,
                        }
                    )
                    continue
                assets.append(
                    await self.catalog.project_card(conn, row, budget, verify_bytes=False)
                )
            revision = (await (await conn.execute("SELECT revision FROM asset_catalog_scope")).fetchone())[
                "revision"
            ]
            if directory is not None and kind == "broker":
                for asset, (row, _source) in zip(assets, selected, strict=True):
                    asset["name"] = row["name"]
                    preset = broker_aliases().get(broker_name_key(row["name"]))
                    asset["displayCode"] = row.get("displayCode", preset[0] if preset else row["code"] if broker_code(row["code"]) else "")
            return {
                "assets": assets,
                **({"marketCounts": market_counts, "removedCount": removed_count} if directory is not None else {}),
                **({"marketCountsBasis": "image-references"} if directory is not None and kind == "stock" else {}),
                **({"reviewCount": review_count} if review_count is not None else {}),
                "excludedMarkets": sorted(aid[7:] for aid in removed if aid.startswith("market:")),
                "total": total,
                "page": page,
                "pageSize": page_size,
                "revision": revision,
                "coverage": "platform-public-metadata",
                "historicalCoverageKnown": False,
            }
