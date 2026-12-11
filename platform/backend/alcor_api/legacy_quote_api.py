"""Old POST reads over PG only. Public licensed-source approval remains explicit."""

import asyncio
import gzip
import json
import re
from datetime import UTC, datetime
from urllib.parse import urlsplit
from uuid import UUID

from fastapi import HTTPException, Request, Response
from fastapi.responses import JSONResponse

from .db import locked_read_snapshot
from .fire_web import bound_member
from .fx_provider_parser import unique
from .legacy_identity import OLD_COOKIE, WEB_COOKIE, assert_native_origin, native_identity, web_identity
from .market_contract import CURRENCIES, Query, code as normalize_market_code, number
from .market_quote_reads import BatchQuotes, items_from
from .market_sessions import requested_session
from .market_source_speed import PROVIDERS
from .market_subscription_writes import Subscriptions, subscription_items
from .native_app_auth import CLIENT, identity_from_grant
from .profile_http import bounded_body
from .request_timing import measure
from .security import COOKIE, digest, identity, lock_read_identity


def gzip_allowed(header):
    for value in header.lower().split(","):
        name,*params=value.strip().split(";")
        if name!="gzip":continue
        quality=next((item.strip()[2:] for item in params if item.strip().startswith("q=")),None)
        try:
            if quality is None or 0<float(quality)<=1:return True
        except ValueError:continue
    return False


async def web_live_quote(authority, transport, who, symbol, selected):
    query = Query("latest", "US", symbol)
    try:
        selected = UUID(selected) if selected is not None else None
    except ValueError:
        raise HTTPException(400, "行情来源版本无效") from None

    async with authority.db.connection() as conn, locked_read_snapshot(conn):
        await lock_read_identity(conn, who)
        if selected is not None:
            _, policy = await authority.config(conn, who.id, selected)
            approvals = [(selected, policy)]
        else:
            approvals = await authority.approved_sources(conn, who.id)
        available = {
            policy.fingerprint: (revision, policy) for revision, policy in approvals
            if policy.source == "futu" and policy.source_version == "futu-sdk-records-v1"
            and not policy.fixture and "US" in policy.markets and "latest" in policy.purposes
        }
        if len(available) > 1:
            raise HTTPException(409, "存在多个富途行情来源，请指定已授权来源")
        if not available:
            raise HTTPException(403, "当前账号没有获准读取富途美股行情")
        revision, policy = next(iter(available.values()))
        authority.validate_query(policy, query)

    data = {"market": "US", "code": symbol, "currency": "USD", "state": "unavailable", "quote": None}
    started = datetime.now(UTC)
    try:
        async with asyncio.timeout(0.78):
            tick = await transport.web_live_trade(policy, query)
        if tick.get("delivery") != "REALTIME" or type(tick.get("sequence")) is not int:
            return data
        stamp = datetime.fromisoformat(tick["sourceTime"])
        price = number(tick["priceExact"], positive=True)
        if stamp.tzinfo is None or not started <= stamp <= datetime.now(UTC):
            return data
    except (TimeoutError, OSError, ValueError, TypeError, KeyError):
        return data

    async with authority.db.connection() as conn, locked_read_snapshot(conn):
        await lock_read_identity(conn, who)
        _, current = await authority.config(conn, who.id, revision)
        if current.fingerprint != policy.fingerprint:
            raise HTTPException(403, "行情来源许可已变化")
    return {**data, "state": "observed", "quote": {
        "price": float(price), "priceExact": format(price, "f"), "source": "futu",
        "time": stamp.astimezone(UTC).isoformat(), "session": "UNKNOWN",
        "displayStale": False, "cached": False, "sourceTimestampAuthority": "provider_clock_market_timezone",
        "delivery": "REALTIME", "sequence": str(tick["sequence"]),
    }}


def mount_legacy_quote_reads(app,settings,authority,transport):
    service=BatchQuotes(authority)
    app.state.batch_quote_reads=service

    async def member(request,version,canonical):
        header=request.headers.get("authorization")
        if version==2 or header is not None and header.startswith("Bearer fat_"):
            who,grant=await native_identity(request,authority.db,"portfolio.read")
            if grant["client_id"]!=CLIENT:raise HTTPException(401,"连接已失效")
            return who,grant
        if header is not None and version!=1:raise HTTPException(401,"行情读取凭据无效")
        if canonical:return await identity(request),None
        if version==1 or request.cookies.get(WEB_COOKIE) or request.cookies.get(OLD_COOKIE):
            return (await web_identity(request,authority.db,allow_v1_bearer=version==1))[0],None
        if request.cookies.get(COOKIE):return await identity(request),None
        raise HTTPException(401,"本人行情需要登录和当前来源许可；公开来源尚未授权")

    async def execute(request,version=None,canonical=False):
        headers={"Cache-Control":"no-store, private","Vary":"Authorization, Cookie, Accept-Encoding"}
        if version:headers["X-Alcor-API-Version"]=str(version)
        try:
            assert_native_origin(request,settings)
            if request.query_params:raise HTTPException(400,"不支持查询参数")
            caller=request.client.host if request.client else "unknown"
            if not await app.state.read_rate_limits(authority.db,((digest("quotes:"+caller),120),("quotes-global",600)),window_seconds=60):raise HTTPException(429,"请求过于频繁，请稍后再试",headers={"Retry-After":"60"})
            who=native_grant=None
            auth_cookie=any(name in request.cookies for name in (COOKIE,WEB_COOKIE,OLD_COOKIE)) or any(
                re.search(r'(?:^|;)[ \t]*'+re.escape(name)+r'[ \t]*(?:=|;|$)',request.headers.get('cookie',''))
                for name in (COOKIE,WEB_COOKIE,OLD_COOKIE))
            if canonical or version==2 or "authorization" in request.headers or auth_cookie:who,native_grant=await member(request,version,canonical)
            def reject_constant(_):raise ValueError()
            try:body=json.loads(await bounded_body(request,65536),object_pairs_hook=unique,parse_constant=reject_constant)
            except (ValueError,UnicodeError,RecursionError) as invalid:
                if canonical or str(invalid)=="duplicate_key":raise HTTPException(400,"行情请求JSON无效") from None
                body=None
            items=items_from(body)
            selected_session=body.get("session") if isinstance(body,dict) else None
            selected_instrument=body.get('instrument') if canonical and isinstance(body,dict) else None
            if selected_instrument not in (None,'equity','index','asset'):raise HTTPException(400,'证券类型无效')
            if selected_session not in (None,"REGULAR","PRE","AFTER","OVERNIGHT"):raise HTTPException(400,"最新报价时段无效")
            if selected_session is None and not canonical:selected_session=requested_session()
            preference = getattr(settings, "_legacy_quote_source", None)
            provider_order = None
            if not canonical and isinstance(body, dict) and "marketSourceOrder" in body:
                order = body["marketSourceOrder"]
                if (not isinstance(order, list) or len(order) != len(PROVIDERS)
                        or any(not isinstance(provider, str) for provider in order)
                        or set(order) != set(PROVIDERS) or "x-alcor-market-source" in request.headers):
                    raise HTTPException(400, "行情来源顺序无效")
                provider_order = tuple(order)
            if (not canonical and isinstance(body, dict) and body.get("preferFastSources") is True
                    and provider_order is None and "x-alcor-market-source" not in request.headers):
                preference = "fastest"
            collection_preference = "fastest" if provider_order else preference
            tracking={"tracked":False,"automaticCollection":False,"reason":"canonical_explicit_demand_only" if canonical else "empty_request"}
            if not items:
                result={"quotes":{},"quoteStates":{}}
            else:
                public = not canonical and version != 2 and "authorization" not in request.headers and not auth_cookie
                if public:
                    if provider_order is not None:
                        raise HTTPException(401, "手动行情顺序需要已登录的行情连接")
                    reader = getattr(app.state, "public_market_quotes", None)
                    if reader is None:
                        raise HTTPException(503, "公共报价再分发许可未配置或已失效")
                    result = await reader.read(items, include_market_cap=not isinstance(body,dict) or body.get("includeMarketCap") is not False)
                    tracking = {"tracked":False,"automaticCollection":False,"reason":"public_read_only"}
                    headers["X-Alcor-Quote-Tracked"] = "false"
                else:
                    register_demand = not canonical
                    if register_demand:
                        tracking={"tracked":False,"reason":"write_scope_or_explicit_source_required","automaticCollection":False}
                        operation_started=False
                        try:
                            writer=who
                            if native_grant is not None:
                                if "portfolio.write" not in native_grant["scope"].split():
                                    raise HTTPException(403,"连接缺少此操作的授权范围")
                                # Mutate checks this separate scope against the current
                                # grant in its transaction. Projection keeps the read scope.
                                writer=identity_from_grant(native_grant,who.native_access_token,"portfolio.write")
                            identifier=request.headers.get("x-alcor-request-id")
                            generated=identifier is None
                            selected=request.headers.get("x-alcor-market-source")
                            selected=UUID(selected) if selected else None
                            normalized=subscription_items({"items":[{"market":item["market"],"code":item["code"]} for item in items]})
                            if generated:
                                from .market_observation_receipts import generated_observation_id
                                with measure('quote_intent_id'):
                                    identifier=await generated_observation_id(authority,writer,normalized,selected=selected,
                                        session=selected_session,source_preference=collection_preference)
                            else:
                                identifier=UUID(identifier)
                            headers["X-Alcor-Request-Id"]=str(identifier)
                            operation_started=True
                            with measure('quote_registration'):
                                tracked,_=await Subscriptions(authority).mutate(writer,identifier,normalized,selected=selected,observe=True,legacy_generated=generated,source_preference=collection_preference,session=selected_session)
                            tracking={"tracked":True,"requestId":str(identifier),"receiptId":str(identifier),"legacyClientIdempotency":tracked.get("legacyClientIdempotency",not generated),
                                      "collection":tracked['collection'],"automaticCollection":False,"scope":"explicit_post_quote_request"}
                            headers["X-Alcor-Request-Id"]=str(identifier)
                            headers["X-Alcor-Legacy-Client-Idempotency"]="false" if generated else "true"
                            headers["X-Alcor-Operation-Receipt"]="/api/market/operations/"+str(identifier)
                        except (HTTPException,ValueError) as missing:
                            tracking["reason"]="demand_not_registered"
                            tracking["status"]=missing.status_code if isinstance(missing,HTTPException) else 400
                        except Exception:  # noqa: BLE001 -- Optional bookkeeping must not invent a confirmed failure or replay after an uncertain commit.
                            if operation_started:
                                headers["X-Alcor-Operation-Receipt"]="/api/market/operations/"+str(identifier)
                                headers["X-Alcor-Legacy-Client-Idempotency"]="false" if generated else "true"
                                tracking={"tracked":None,"state":"unknown","automaticReplay":False,
                                          "requestId":str(identifier),"receiptId":str(identifier)}
                            else:
                                tracking={"tracked":False,"reason":"demand_precondition_unavailable","automaticCollection":False}
                        headers["X-Alcor-Quote-Tracked"]="unknown" if tracking["tracked"] is None else "true" if tracking["tracked"] else "false"
                    with measure('quote_projection'):
                        result=await service.read(who,items,request.headers.get("x-alcor-market-source"),session=selected_session if canonical else None,preferred_session=None if canonical else selected_session,instrument=selected_instrument,legacy_instruments=not canonical,include_historical_extended=not canonical and isinstance(body,dict) and body.get("includeHistoricalExtended") is True,include_market_cap=not isinstance(body,dict) or body.get("includeMarketCap") is not False,strict_sources=not canonical,source_preference=None if canonical else "auto" if provider_order else preference,provider_order=provider_order)
            data=result if canonical else {"quotes":result["quotes"]}
            if provider_order is not None:
                data["marketSourceOrder"] = list(provider_order)
            if not canonical and items and request.headers.get("x-alcor-register-demand") == "true":
                data["tracking"]=tracking
            payload={"code":0,"message":"ok","data":data} if version else data
            states=[value["state"] for value in result["quoteStates"].values()]
            headers["X-Alcor-Quote-State"]="empty" if not states else "observed" if all(value=="observed" for value in states) else "partial"
            raw=json.dumps(payload,separators=(",",":"),ensure_ascii=False,allow_nan=False).encode()
            if version and len(raw)>=1024 and gzip_allowed(request.headers.get("accept-encoding","")):
                packed=await asyncio.to_thread(gzip.compress,raw,mtime=0)
                if len(packed)<len(raw):raw=packed;headers["Content-Encoding"]="gzip"
            return Response(raw,media_type="application/json",headers=headers)
        except HTTPException as exc:
            if exc.headers:headers.update(exc.headers)
            if exc.status_code in (401,403):headers["X-Alcor-Retire-Context"]="true"
            if version:payload={"code":50001 if exc.status_code>=500 else exc.status_code*100+1,"message":str(exc.detail)}
            elif canonical:payload={"error":{"code":exc.status_code,"message":str(exc.detail)}}
            else:payload={"error":str(exc.detail)}
            return Response(json.dumps(payload,ensure_ascii=False),media_type="application/json",status_code=exc.status_code,headers=headers)

    async def board_lot(request, version):
        from fastapi.responses import JSONResponse

        headers = {"Cache-Control": "private, no-store", "Vary": "Authorization, Cookie",
                   "X-Alcor-API-Version": str(version)}
        try:
            assert_native_origin(request, settings)
            who, _ = await member(request, version, False)
            if not await app.state.read_rate_limit(authority.db, digest("hk-board-lot:" + who.id), 120, window_seconds=60):
                raise HTTPException(429, "每手股数读取过于频繁")
            codes = request.query_params.getlist("code")
            if (set(request.query_params) != {"code"} or len(codes) != 1
                    or not re.fullmatch(r"[0-9]{1,5}", codes[0]) or int(codes[0]) == 0):
                raise HTTPException(400, "请提供一个有效的港股代码")
            code = codes[0].zfill(5)
            result = await service.read(who, [{"id": code, "market": "HK", "code": code}],
                                        request.headers.get("x-alcor-market-source"), instrument="equity",
                                        include_market_cap=False, strict_sources=True)
            quote = result["quotes"].get(code) or {}
            size = quote.get("lotSize")
            if (type(size) not in (int, float) or not 1 <= size <= 2147483647 or int(size) != size
                    or quote.get("displayStale") is not False or not quote.get("time") or not quote.get("source")):
                raise HTTPException(503, "当前许可来源尚无可核对的每手股数")
            data = {"market": "HK", "code": code, "lotSize": int(size),
                    "observedAt": quote["time"], "source": quote["source"]}
            return JSONResponse({"code": 0, "message": "ok", "data": data}, headers=headers)
        except HTTPException as exc:
            if exc.status_code in (401, 403):
                headers["X-Alcor-Retire-Context"] = "true"
            return JSONResponse({"code": 50001 if exc.status_code >= 500 else exc.status_code * 100 + 1,
                                 "message": str(exc.detail)}, status_code=exc.status_code, headers=headers)

    @app.get("/api/v1/hk-board-lot")
    async def native_v1_board_lot(request: Request):
        return await board_lot(request, 1)

    @app.get("/api/v2/hk-board-lot")
    async def native_v2_board_lot(request: Request):
        return await board_lot(request, 2)

    @app.get("/api/quotes", operation_id="web_observed_quote", tags=["market"],
             summary="Read one observed quote using the current Web session")
    async def web_observed_quote(request: Request, market: str, code: str, live: str | None = None):
        origin = request.headers.get("origin")
        navigation = (request.headers.get("sec-fetch-mode"), request.headers.get("sec-fetch-dest"))
        # This read-only JSON can be opened from a link. Embedded and scripted
        # cross-origin requests do not inherit the user's session.
        if (request.url.netloc != urlsplit(settings.public_origin).netloc
                or origin not in (None, settings.public_origin)
                or request.headers.get("sec-fetch-site") == "cross-site"
                and navigation != ("navigate", "document")):
            raise HTTPException(403, "请求来源不受信任")
        who = await bound_member(request)
        expected = {"market", "code"} if live is None else {"market", "code", "live"}
        if set(request.query_params) != expected or len(request.query_params.multi_items()) != len(expected):
            raise HTTPException(400, "请提供一个市场和一个股票代码")
        market = market.strip().upper()
        try:
            symbol = normalize_market_code(market, code)
        except ValueError:
            raise HTTPException(400, "市场或股票代码无效") from None
        if live is not None and (live != "1" or market != "US"):
            raise HTTPException(400, "实时逐笔读取仅支持美股和 live=1")
        limits = ((digest("web-quote:" + who.id), 60), ("web-quote-global", 300))
        if live == "1":
            limits += ((digest("web-live-quote:" + who.id), 8), ("web-live-quote-global", 16))
        if not await app.state.read_rate_limits(authority.db, limits, window_seconds=60):
            raise HTTPException(429, "请求过于频繁，请稍后再试", headers={"Retry-After": "60"})
        if live == "1":
            data = await web_live_quote(authority, transport, who, symbol, request.headers.get("x-alcor-market-source"))
            return JSONResponse({"code": 0, "message": "ok", "data": data}, headers={
                "Cache-Control": "private, no-store", "Vary": "Cookie", "X-Content-Type-Options": "nosniff",
            })
        now = authority.clock() if authority.clock else None
        item = {"id": symbol, "market": market, "code": symbol}
        result = await service.read(
            who, [item], request.headers.get("x-alcor-market-source"),
            preferred_session=requested_session(now),
            source_preference=getattr(settings, "_legacy_quote_source", None) or "auto",
            include_market_cap=False, strict_sources=True, legacy_instruments=True,
        )
        quote = result["quotes"].get(symbol)
        state = result["quoteStates"][symbol]
        fields = ("price", "source", "time", "session", "displayStale", "cached", "sourceTimestampAuthority")
        data = {
            "market": market, "code": symbol, "currency": CURRENCIES[market], "state": state["state"],
            "quote": {**{field: quote.get(field) for field in fields}, "priceExact": state["priceExact"]} if quote else None,
        }
        return JSONResponse({"code": 0, "message": "ok", "data": data}, headers={
            "Cache-Control": "private, no-store", "Vary": "Cookie", "X-Content-Type-Options": "nosniff",
        })

    @app.post("/api/quotes")
    async def web_quotes(request:Request):return await execute(request)

    @app.post("/api/v1/quotes")
    async def native_v1_quotes(request:Request):return await execute(request,1)

    @app.post("/api/v2/quotes")
    async def native_v2_quotes(request:Request):return await execute(request,2)

    @app.post("/api/market/quotes/read")
    async def canonical_quotes(request:Request):return await execute(request,canonical=True)
