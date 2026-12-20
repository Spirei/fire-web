"""Private support threads. Native grants never confer support privileges."""

import base64
import hashlib
import json
from uuid import UUID

from fastapi import HTTPException, Request, Response
from psycopg.types.json import Jsonb

from .legacy_identity import assert_native_origin, body, envelope, native_identity, web_identity
from .legacy_optional_credentials import credentials_present
from .native_app_auth import CLIENT
from .security import digest, lock_mutation_identity, lock_read_identity

NATIVE = "/api/v2/auth/feedback"
ADMIN = "/api/admin/feedback"
FIELDS = {"name", "model", "system", "os", "version", "build", "power", "battery", "memory", "disk"}
SUMMARY = "id,kind,status,summary,revision,extract(epoch from updated)::float8 AS updated"


OWNER_MARKER = ",unread_reply IS NOT NULL AS unread"
PRIORITIES = ("low", "normal", "high")
ADMIN_SUMMARY = ",priority,(SELECT username FROM users WHERE id=owner_id) AS username"
ADMIN_DETAIL = ADMIN_SUMMARY + ',internal_note AS note, staff_revision AS "staffRevision"'


def require(valid):
    if not valid:
        raise HTTPException(400, "反馈参数无效")


def attachment(item):
    require(isinstance(item, dict) and set(item) == {"ext", "data"})
    ext = item["ext"]
    require(isinstance(ext, str) and isinstance(item["data"], str))
    try:
        raw = base64.b64decode(item["data"], validate=True)
    except ValueError:
        raise HTTPException(400, "反馈附件无效") from None
    require(
        len(raw) >= 12
        and (
            (ext in ("jpg", "jpeg") and raw.startswith(b"\xff\xd8\xff"))
            or (ext == "png" and raw.startswith(b"\x89PNG\r\n\x1a\n"))
            or (ext == "gif" and raw[:6] in (b"GIF87a", b"GIF89a"))
            or (ext == "webp" and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP")
            or (ext in ("heic", "heif", "mov", "mp4", "m4v") and raw[4:8] == b"ftyp")
        )
    )
    return ext, raw


def positive(number):
    return type(number) is int and 0 < number < 2**63


async def thread(conn, owner, ticket, *, writing=False):
    if not positive(ticket):
        raise HTTPException(404, "未找到反馈")
    row = await (
        await conn.execute(
            f"SELECT {SUMMARY},device{ADMIN_DETAIL if owner is None else OWNER_MARKER} FROM feedback_tickets WHERE id=%s"
            + (" AND owner_id=%s" if owner is not None else "")
            + (" FOR UPDATE" if writing else " FOR SHARE"),
            (ticket, owner) if owner is not None else (ticket,),
        )
    ).fetchone()
    if not row:
        raise HTTPException(404, "未找到反馈")
    row["messages"] = await (
        await conn.execute(
            """SELECT id,support,content AS text,extract(epoch from created)::float8 AS created
        FROM feedback_messages WHERE ticket=%s ORDER BY id""",
            (ticket,),
        )
    ).fetchall()
    row["media"] = await (
        await conn.execute("SELECT id,extension FROM feedback_media WHERE ticket=%s ORDER BY id", (ticket,))
    ).fetchall()
    return row


async def unread_state(conn, owner):
    return await (
        await conn.execute(
            "SELECT count(*) AS unread FROM feedback_tickets WHERE owner_id=%s AND unread_reply IS NOT NULL",
            (owner,),
        )
    ).fetchone()


async def acknowledge(conn, owner, ticket, data):
    require(positive(ticket) and set(data) == {"message"} and positive(data["message"]))
    row = await (
        await conn.execute(
            "SELECT unread_reply FROM feedback_tickets WHERE id=%s AND owner_id=%s FOR UPDATE",
            (ticket, owner),
        )
    ).fetchone()
    if not row:
        raise HTTPException(404, "未找到反馈")
    # An older view, delayed retry or another device must not clear a later reply.
    if row["unread_reply"] == data["message"]:
        await conn.execute(
            "UPDATE feedback_tickets SET unread_reply=NULL WHERE id=%s AND owner_id=%s", (ticket, owner)
        )
    return {**await unread_state(conn, owner), "acknowledged": row["unread_reply"] in (None, data["message"])}


async def queue_state(conn):
    # Indexed counts and cursors only. No messages or user data are needed for the badge.
    return await (
        await conn.execute("""
        SELECT count(*) AS pending, max(activity) AS incoming,
          (SELECT max(activity) FROM feedback_tickets) AS latest
        FROM feedback_tickets WHERE status='open'
    """)
    ).fetchone()


async def listing(conn, owner, params):
    before = params.get("before", str(2**63 - 1))
    require(len(before) <= 19 and before.isascii() and before.isdecimal() and positive(int(before)))
    filters, args = ["activity < %s"], [int(before)]
    if owner is not None:
        filters.append("owner_id=%s")
        args.append(owner)
    else:
        for key, options in (
            ("status", ("open", "answered", "resolved")),
            ("kind", ("issue", "idea")),
            ("priority", PRIORITIES),
        ):
            if key in params:
                require(params[key] in options)
                filters.append(key + "=%s")
                args.append(params[key])
        if "q" in params:
            q = params["q"].strip()
            require(0 < len(q) <= 80 and "\x00" not in q)
            if q.startswith("#") and q[1:].isascii() and q[1:].isdecimal():
                number = int(q[1:]) if len(q) <= 20 else 0
                if positive(number):
                    filters.append("id=%s")
                    args.append(number)
                else:
                    filters.append("FALSE")
            else:
                filters.append("""(id::text=%s OR EXISTS
                    (SELECT 1 FROM users WHERE id=owner_id AND strpos(lower(username),lower(%s))>0)
                    OR EXISTS (SELECT 1 FROM feedback_messages WHERE ticket=feedback_tickets.id
                            AND strpos(lower(content),lower(%s))>0))""")
                args.extend([q, q, q])
    rows = await (
        await conn.execute(
            f"SELECT {SUMMARY},activity{ADMIN_SUMMARY if owner is None else OWNER_MARKER} FROM feedback_tickets WHERE "
            + " AND ".join(filters)
            + " ORDER BY activity DESC LIMIT 31",
            args,
        )
    ).fetchall()
    return {"items": rows[:30], "next": rows[29]["activity"] if len(rows) > 30 else None}


async def command(conn, who, admin, data):
    raw_request_id = data.get("requestId")
    require(isinstance(raw_request_id, str))
    try:
        request_id = UUID(raw_request_id)
    except ValueError:
        raise HTTPException(400, "反馈参数无效") from None
    ticket, text, kind = data.get("ticket"), data.get("text"), data.get("kind")
    triage = admin and kind == "triage"
    if triage:
        require(set(data) == {"requestId", "ticket", "kind", "staffRevision", "priority", "note"})
        require(positive(ticket) and positive(data["staffRevision"]) and data["priority"] in PRIORITIES)
        note = data["note"]
        require(isinstance(note, str) and len(note) <= 2000 and "\x00" not in note)
    else:
        require(isinstance(text, str) and len(text) <= 4000 and 0 < len(text.strip()) <= 2000 and "\x00" not in text)
        require(
            (ticket is None and not admin and kind in ("issue", "idea"))
            or (positive(ticket) and kind == "reply")
        )
        if admin:
            require(set(data) == {"requestId", "ticket", "kind", "revision", "text", "resolve"})
            require(type(data["resolve"]) is bool and positive(data["revision"]))
    device, media = data.get("device"), data.get("media", [])
    require(isinstance(media, list) and len(media) <= 5)
    if ticket is not None:
        require(device is None and not media)
    if device is not None:
        require(
            isinstance(device, dict)
            and set(device) <= FIELDS
            and all(isinstance(v, str) and len(v) <= 100 and "\x00" not in v for v in device.values())
        )
    files = [attachment(item) for item in media]
    require(sum(len(raw) for _, raw in files) <= 12 * 1024**2)
    fingerprint = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
    await conn.execute(
        "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (f"feedback:{who.id}:{admin}:{request_id}",)
    )
    previous = await (
        await conn.execute(
            "SELECT ticket,fingerprint FROM feedback_messages WHERE actor=%s AND support=%s AND request_id=%s",
            (who.id, admin, request_id),
        )
    ).fetchone()
    owner = None if admin else who.id
    if admin and not previous:
        previous = await (
            await conn.execute(
                "SELECT ticket,fingerprint FROM feedback_staff_receipts WHERE actor=%s AND request_id=%s",
                (who.id, request_id),
            )
        ).fetchone()
    if previous:
        if previous["fingerprint"] != fingerprint:
            raise HTTPException(409, "反馈请求编号已使用")
        return await thread(conn, owner, previous["ticket"])
    if triage:
        saved = await (
            await conn.execute(
                """UPDATE feedback_tickets SET priority=%s,internal_note=%s,staff_revision=staff_revision+1
               WHERE id=%s AND staff_revision=%s RETURNING id""",
                (data["priority"], note, ticket, data["staffRevision"]),
            )
        ).fetchone()
        if not saved:
            await thread(conn, owner, ticket)
            raise HTTPException(409, "其他管理员已更新处理信息，请刷新核对后再保存")
        await conn.execute(
            "INSERT INTO feedback_staff_receipts(actor,request_id,ticket,fingerprint) VALUES(%s,%s,%s,%s)",
            (who.id, request_id, ticket, fingerprint),
        )
        return await thread(conn, owner, ticket)
    if ticket is None:
        # The native mutation guard serializes this account, including quota checks.
        budget = await (
            await conn.execute(
                """
            SELECT count(DISTINCT t.id) AS tickets, coalesce(sum(octet_length(m.payload)),0) AS bytes
            FROM feedback_tickets t LEFT JOIN feedback_media m ON m.ticket=t.id
            WHERE t.owner_id=%s AND t.created > clock_timestamp() - interval '24 hours'
        """,
                (who.id,),
            )
        ).fetchone()
        if budget["tickets"] >= 50 or budget["bytes"] + sum(len(raw) for _, raw in files) > 100 * 1024**2:
            raise HTTPException(429, "已达到每日反馈或附件上限")
        row = await (
            await conn.execute(
                """INSERT INTO feedback_tickets(owner_id,kind,status,summary,device)
            VALUES(%s,%s,'open',%s,%s) RETURNING id""",
                (who.id, kind, text.strip()[:100], Jsonb(device) if device else None),
            )
        ).fetchone()
        ticket = row["id"]
        for ext, raw in files:
            await conn.execute(
                "INSERT INTO feedback_media(ticket,extension,payload) VALUES(%s,%s,%s)", (ticket, ext, raw)
            )
    else:
        row = await thread(conn, owner, ticket, writing=True)
        if admin and data["revision"] != row["revision"]:
            raise HTTPException(409, "反馈已有更新，请刷新后再回复")
        if row["revision"] >= 200:
            raise HTTPException(409, "此反馈已达消息上限，请新建反馈")
        status = ("resolved" if data["resolve"] else "answered") if admin else "open"
        await conn.execute(
            """UPDATE feedback_tickets SET status=%s, revision=revision+1,
                           activity=nextval('feedback_activity'), updated=clock_timestamp() WHERE id=%s""",
            (status, ticket),
        )
    message = await (
        await conn.execute(
            """INSERT INTO feedback_messages(ticket,actor,support,request_id,fingerprint,content)
                        VALUES(%s,%s,%s,%s,%s,%s) RETURNING id""",
            (ticket, who.id, admin, request_id, fingerprint, text.strip()),
        )
    ).fetchone()
    if admin:
        await conn.execute("UPDATE feedback_tickets SET unread_reply=%s WHERE id=%s", (message["id"], ticket))
    return await thread(conn, owner, ticket)


def mount(app, db):
    async def run(request, response, *, ticket=None, file=None, badge=False, unread=False):
        admin = request.url.path.startswith(ADMIN)
        mark = request.method == "PUT"
        write = request.method == "POST" or mark
        response.headers["Cache-Control"] = "private, no-store"
        if admin:
            if "authorization" in request.headers:
                raise HTTPException(403, "请使用管理员网页登录会话")
            who, _, _ = await web_identity(request, db, allow_platform=True)
            if who.role != "admin":
                raise HTTPException(403, "需要管理员权限")
        else:
            credentials_present(request)
            assert_native_origin(request, db.settings)
            who, grant = await native_identity(request, db, "portfolio.write" if write else "portfolio.read")
            if grant["client_id"] != CLIENT:
                raise HTTPException(403, "客户端连接已变化")
        admit = app.state.rate_limit if write else app.state.read_rate_limit
        if not await admit(
            db,
            digest(f"feedback:{request.method}:{who.id}"),
            12 if request.method == "POST" else 120,
            window_seconds=60,
        ):
            raise HTTPException(429, "请求过于频繁，请稍后再试")
        if request.url.query:
            require(not write and ticket is None and file is None and not badge and not unread)
            keys = {"before", "status", "kind", "priority", "q"} if admin else {"before"}
            params = request.query_params
            require(set(params) <= keys and len(params.multi_items()) == len(params))
        data = None
        if mark:
            require(not admin and ticket is not None)
            data = await body(request, ("message",), limit=256)
        elif write:
            common = ("requestId", "ticket", "text", "kind")
            data = await body(
                request,
                common
                + (
                    ("resolve", "revision", "staffRevision", "priority", "note")
                    if admin
                    else ("device", "media")
                ),
                limit=16384 if admin else 17 * 1024**2,
            )
        owner = None if admin else who.id
        async with db.connection() as conn, conn.transaction():
            check = lock_mutation_identity if write else lock_read_identity
            await check(conn, who, require_admin=admin)
            if mark:
                result = await acknowledge(conn, owner, ticket, data)
            elif unread:
                require(not admin)
                result = await unread_state(conn, owner)
            elif write:
                result = await command(conn, who, admin, data)
            elif file is not None:
                require(admin and positive(file))
                item = await (
                    await conn.execute("SELECT extension,payload FROM feedback_media WHERE id=%s", (file,))
                ).fetchone()
                if not item:
                    raise HTTPException(404, "附件不存在")
                return Response(
                    content=bytes(item["payload"]),
                    media_type="application/octet-stream",
                    headers={
                        "Cache-Control": "private, no-store",
                        "X-Content-Type-Options": "nosniff",
                        "Content-Disposition": f'attachment; filename="feedback-{file}.{item["extension"]}"',
                    },
                )
            elif ticket is not None:
                result = await thread(conn, owner, ticket)
            elif badge:
                require(admin)
                result = await queue_state(conn)
            else:
                queue = await queue_state(conn) if admin else None
                result = await listing(conn, owner, request.query_params)
                if admin:
                    result["queue"] = queue
        return result if admin else envelope(result, request, response)

    @app.get(NATIVE)
    @app.get(ADMIN)
    async def feedback_list(request: Request, response: Response):
        return await run(request, response)

    @app.get(ADMIN + "/queue")
    async def feedback_queue(request: Request, response: Response):
        return await run(request, response, badge=True)

    @app.get(NATIVE + "/unread")
    async def feedback_unread(request: Request, response: Response):
        return await run(request, response, unread=True)

    @app.put(NATIVE + "/{ticket}/read")
    async def feedback_read(ticket: int, request: Request, response: Response):
        return await run(request, response, ticket=ticket)

    @app.get(NATIVE + "/{ticket}")
    @app.get(ADMIN + "/{ticket}")
    async def feedback_detail(ticket: int, request: Request, response: Response):
        return await run(request, response, ticket=ticket)

    @app.post(NATIVE)
    @app.post(ADMIN)
    async def feedback_submit(request: Request, response: Response):
        return await run(request, response)

    @app.get(ADMIN + "/attachments/{file}")
    async def feedback_download(file: int, request: Request, response: Response):
        return await run(request, response, file=file)
