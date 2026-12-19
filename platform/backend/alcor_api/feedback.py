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
            f"SELECT {SUMMARY},device FROM feedback_tickets WHERE id=%s"
            + (" AND owner_id=%s" if owner else "")
            + (" FOR UPDATE" if writing else " FOR SHARE"),
            (ticket, owner) if owner else (ticket,),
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


async def command(conn, who, admin, data):
    try:
        request_id = UUID(str(data.get("requestId")))
    except ValueError:
        raise HTTPException(400, "反馈参数无效") from None
    ticket, text, kind = data.get("ticket"), data.get("text"), data.get("kind")
    require(isinstance(text, str) and 0 < len(text.strip()) <= 2000 and "\x00" not in text)
    require(
        (ticket is None and not admin and kind in ("issue", "idea")) or (positive(ticket) and kind == "reply")
    )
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
    if admin:
        require(type(data.get("resolve")) is bool and positive(data.get("revision")))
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
    if previous:
        if previous["fingerprint"] != fingerprint:
            raise HTTPException(409, "反馈请求编号已使用")
        return await thread(conn, owner, previous["ticket"])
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
    await conn.execute(
        """INSERT INTO feedback_messages(ticket,actor,support,request_id,fingerprint,content)
                        VALUES(%s,%s,%s,%s,%s,%s)""",
        (ticket, who.id, admin, request_id, fingerprint, text.strip()),
    )
    return await thread(conn, owner, ticket)


def mount(app, db):
    async def run(request, response, *, ticket=None, file=None):
        admin = request.url.path.startswith(ADMIN)
        write = request.method == "POST"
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
        if not await admit(db, digest(f"feedback:{write}:{who.id}"), 12 if write else 120, window_seconds=60):
            raise HTTPException(429, "请求过于频繁，请稍后再试")
        require(
            not request.url.query
            or (
                not write
                and ticket is None
                and file is None
                and list(request.query_params) == ["before"]
                and len(request.query_params.getlist("before")) == 1
            )
        )
        data = None
        if write:
            common = ("requestId", "ticket", "text", "kind")
            data = await body(
                request,
                common + (("resolve", "revision") if admin else ("device", "media")),
                limit=16384 if admin else 17 * 1024**2,
            )
        owner = None if admin else who.id
        async with db.connection() as conn, conn.transaction():
            check = lock_mutation_identity if write else lock_read_identity
            await check(conn, who, require_admin=admin)
            if write:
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
            else:
                before = request.query_params.get("before", str(2**63 - 1))
                require(
                    len(before) <= 19 and before.isascii() and before.isdecimal() and positive(int(before))
                )
                rows = await (
                    await conn.execute(
                        f"SELECT {SUMMARY},activity FROM feedback_tickets WHERE activity < %s"
                        + (" AND owner_id=%s" if owner else "")
                        + " ORDER BY activity DESC LIMIT 31",
                        (int(before), owner) if owner else (int(before),),
                    )
                ).fetchall()
                result = {"items": rows[:30], "next": rows[29]["activity"] if len(rows) > 30 else None}
        return result if admin else envelope(result, request, response)

    @app.get(NATIVE)
    @app.get(ADMIN)
    async def feedback_list(request: Request, response: Response):
        return await run(request, response)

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
