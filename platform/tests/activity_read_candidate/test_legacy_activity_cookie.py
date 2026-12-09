"""Legacy Web session fixtures for compatibility reads."""

import httpx
from alcor_api.cli import create_user
from alcor_api.security import digest


def open_client(app, **headers):
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
        base_url="http://testserver",
        headers={"origin": "http://testserver", **headers},
    )


async def legacy_client(app, db, settings, *, role, name, cookie):
    user_id = await create_user(settings, name, "Synthetic9Pass", role=role)
    token = name.encode().hex().ljust(64, "a")[:64]
    async with db.connection() as conn, conn.transaction():
        await conn.execute(
            """INSERT INTO sessions(token_hash,user_id,client_id,session_version,expires_at)
               SELECT %s,%s,'legacy-web',session_version,clock_timestamp()+interval '1 day'
               FROM users WHERE id=%s""",
            (digest(token), user_id, user_id),
        )
        await conn.execute(
            "INSERT INTO audit_events(actor_id,action,target_id) VALUES(%s,%s,%s)",
            (user_id, "synthetic." + role, name + "-only"),
        )
    client = open_client(app)
    client.cookies.set(cookie, token)
    return client, token


async def test_retired_activity_read_does_not_disclose_audit_history(app, db, settings):
    client, _ = await legacy_client(app, db, settings, role="user", name="RetiredAudit", cookie="fire_session")
    async with client:
        assert (await client.get("/api/activities")).status_code == 404
    async with db.connection() as conn:
        saved = await (await conn.execute("SELECT 1 FROM audit_events WHERE target_id='RetiredAudit-only'")).fetchone()
        assert saved
