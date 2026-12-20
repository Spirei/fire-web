import asyncio
import base64
from uuid import uuid4

from alcor_api.cli import create_user
from test_account_admin import body_for
from test_app_connection_protocol import connect


async def test_feedback(client, admin, settings):
    _, first = await connect(client)
    url = "/api/app/auth/feedback"
    staff = "/api/admin/feedback"
    config = await client.get("/api/app/auth/config")
    assert config.json()["data"]["feedback_version"] == 1
    assert (await client.get(url)).status_code == 401
    assert (await client.get(staff, headers=first)).status_code == 403
    image = b"\x89PNG\r\n\x1a\nfixture"
    payload = {
        "requestId": str(uuid4()),
        "kind": "issue",
        "text": "freeze",
        "device": {"version": "sample"},
        "media": [{"ext": "png", "data": base64.b64encode(image).decode()}],
    }
    a, b = await asyncio.gather(*(client.post(url, headers=first, json=payload) for _ in range(2)))
    assert a.status_code == 200, a.text
    item = a.json()["data"]
    assert b.json()["data"] == item
    assert (await client.post(url, headers=first, json={**payload, "text": "changed"})).status_code == 409
    assert (await client.post(url, headers=first, json={**payload, "requestId": 12345})).status_code == 400
    assert (
        await client.post(url, headers=first, json={**payload, "requestId": str(uuid4()), "text": " " * 4001 + "a"})
    ).status_code == 400
    assert (
        await client.post(url, headers=first, json={**payload, "media": payload["media"] * 6})
    ).status_code == 400
    assert (await client.get(url, headers=first)).json()["data"]["items"][0]["id"] == item["id"]
    other_id = await create_user(settings, "OtherPerson", "Synthetic9Pass", role="user")
    other = await client.post(
        "/api/app/auth/login",
        json={"client_id": "fire-ios", "username": "OtherPerson", "password": "Synthetic9Pass"},
    )
    second = {"authorization": "Bearer " + other.json()["data"]["access_token"]}
    assert (await client.get(url, headers=second)).json()["data"]["items"] == []
    path = url + "/" + str(item["id"])
    assert (await client.get(path, headers=second)).status_code == 404
    reply = {"ticket": item["id"], "kind": "reply", "requestId": str(uuid4()), "text": "follow up"}
    assert (await client.post(url, headers=second, json=reply)).status_code == 404
    assert (await client.get(staff + "/attachments/" + str(item["media"][0]["id"]))).content == image
    response = await client.post(staff, json={**reply, "resolve": True, "revision": 1})
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "resolved"
    assert (
        await client.post(staff, json={**reply, "requestId": str(uuid4()), "resolve": False, "revision": 1})
    ).status_code == 409
    thread = (await client.post(url, headers=first, json=reply)).json()["data"]
    assert thread["status"] == "open" and [x["support"] for x in thread["messages"]] == [False, True, False]
    assert (await client.get(path, headers=first)).json()["data"] == thread

    # Closing an account deletes its threads and media, without removing another owner's history.
    own = (await client.post(url, headers=second, json=payload)).json()["data"]
    proof = await body_for(client, other_id)
    removal = {key: proof[key] for key in ("request_id", "revision", "current_password")}
    closed = await client.request("DELETE", "/api/users/" + other_id, json=removal)
    assert closed.status_code == 200, closed.text
    assert (await client.get(staff + "/" + str(own["id"]))).status_code == 404
    assert (await client.get(staff + "/attachments/" + str(own["media"][0]["id"]))).status_code == 404
    assert (await client.get(path, headers=first)).json()["data"] == thread


async def test_admin_queue_and_private_notes(client, admin):
    _, token = await connect(client)
    url = "/api/app/auth/feedback"
    staff = "/api/admin/feedback"
    queue = staff + "/queue"
    assert (await client.get(queue)).json()["pending"] == 0
    assert (await client.get(queue, headers=token)).status_code == 403
    assert (await client.get(queue, headers={"X-Alcor-Expected-Account": "other"})).status_code == 403
    submitted = await client.post(
        url, headers=token, json={"kind": "idea", "requestId": str(uuid4()), "text": "Upload 50% faster"}
    )
    item = submitted.json()["data"]
    ticket = item["id"]
    public = url + "/" + str(ticket)
    private = staff + "/" + str(ticket)
    state = (await client.get(queue)).json()
    assert state["pending"] == 1 and state["latest"] == state["incoming"]
    assert (await client.get(private)).json()["priority"] == "normal"
    triage = {
        "requestId": str(uuid4()),
        "kind": "triage",
        "ticket": ticket,
        "priority": "high",
        "staffRevision": 1,
        "note": "internal-only",
    }
    assert (await client.post(url, headers=token, json=triage)).status_code == 400
    assert (await client.post(staff, json={**triage, "priority": "fake"})).status_code == 400
    assert (await client.post(staff, json={**triage, "text": "public reply"})).status_code == 400
    a, b = await asyncio.gather(*(client.post(staff, json=triage) for _ in range(2)))
    assert a.status_code == b.status_code == 200, a.text
    assert a.json() == b.json()
    assert a.json()["staffRevision"] == 2 and a.json()["revision"] == 1
    assert a.json()["note"] == "internal-only" and a.json()["priority"] == "high"
    assert (await client.post(staff, json={**triage, "note": "another"})).status_code == 409
    assert (await client.post(staff, json={**triage, "requestId": str(uuid4())})).status_code == 409
    assert (await client.get(public, headers=token)).json()["data"] == item
    assert (await client.get(queue)).json() == state
    for key in ("note", "staffRevision", "priority", "username"):
        assert (
            key not in item and key not in (await client.get(url, headers=token)).json()["data"]["items"][0]
        )
    for q in ("?q=50%25", "?q=UPLOAD", f"?q=%23{ticket}", "?kind=idea&status=open&priority=high"):
        rows = (await client.get(staff + q)).json()["items"]
        assert len(rows) == 1 and rows[0]["id"] == ticket and "note" not in rows[0]
        assert (await client.get(url + q, headers=token)).status_code == 400
    for q in ("?q=internal-only", "?priority=low", "?kind=issue", "?status=answered", "?q=%230", "?q=%23" + "9" * 25):
        assert not (await client.get(staff + q)).json()["items"]
    for q in ("?q=1&q=2", "?status=bogus", "?priority=invalid", "?q=" + "a" * 81):
        assert (await client.get(staff + q)).status_code == 400
    response = {
        "requestId": str(uuid4()),
        "kind": "reply",
        "ticket": ticket,
        "revision": 1,
        "resolve": False,
        "text": "Testing now",
    }
    assert (await client.post(staff, json=response)).status_code == 200
    assert (await client.get(queue)).json()["pending"] == 0
    assert (await client.get(staff + "?q=testing&status=answered")).json()["items"][0]["id"] == ticket
    follow = await client.post(
        url,
        headers=token,
        json={"requestId": str(uuid4()), "ticket": ticket, "text": "more", "kind": "reply"},
    )
    assert follow.status_code == 200 and "internal-only" not in follow.text
    next_state = (await client.get(queue)).json()
    assert next_state["pending"] == 1 and next_state["incoming"] > state["incoming"]
    change = {**triage, "staffRevision": 2, "requestId": str(uuid4()), "note": "", "priority": "low"}
    other = {**change, "requestId": str(uuid4()), "priority": "normal"}
    results = await asyncio.gather(*(client.post(staff, json=value) for value in (change, other)))
    assert sorted(r.status_code for r in results) == [200, 409]
    assert (await client.get(private)).json()["note"] == ""


async def test_admin_queue_filtered_paging_and_cleanup(client, admin, db):
    base = "/api/admin/feedback"
    async with db.connection() as conn, conn.transaction():
        await conn.execute(
            """
            INSERT INTO feedback_tickets(owner_id,kind,status,summary,priority)
            SELECT %s, 'issue', 'open', 'question ' || n, CASE WHEN mod(n,2)=0 THEN 'normal' ELSE 'high' END
            FROM generate_series(1,65) AS n""",
            (admin,),
        )
    query = "?kind=issue&priority=high&status=open&q=AdminOne"
    page = (await client.get(base + query)).json()
    assert len(page["items"]) == 30
    assert page["queue"]["pending"] == 65
    assert page["queue"] == (await client.get(base + "/queue")).json()
    more = (await client.get(base + query + "&before=" + str(page["next"]))).json()
    assert len(more["items"]) == 3 and more["next"] is None
    combined = page["items"] + more["items"]
    assert len({r["id"] for r in combined}) == 33
    assert all(r["priority"] == "high" and r["username"] == "AdminOne" for r in combined)
    ticket = combined[0]["id"]
    payload = {
        "kind": "triage",
        "requestId": str(uuid4()),
        "ticket": ticket,
        "priority": "normal",
        "note": "private note",
        "staffRevision": 1,
    }
    assert (await client.post(base, json=payload)).status_code == 200
    async with db.connection() as conn, conn.transaction():
        await conn.execute("DELETE FROM feedback_tickets WHERE id=%s", (ticket,))
        assert not await (
            await conn.execute("SELECT 1 FROM feedback_staff_receipts WHERE ticket=%s", (ticket,))
        ).fetchone()
    assert (await client.post(base, json=payload)).status_code == 404


async def test_unread_only_clears_the_support_reply_seen_by_owner(client, admin, settings):
    _, auth = await connect(client)
    url = "/api/app/auth/feedback"
    staff = "/api/admin/feedback"
    config = (await client.get("/api/app/auth/config")).json()["data"]
    assert config["feedback_read_version"] == 1

    async def count():
        return (await client.get(url + "/unread", headers=auth)).json()["data"]["unread"]

    async def create():
        r = await client.post(
            url, headers=auth, json={"requestId": str(uuid4()), "kind": "issue", "text": "sample"}
        )
        return r.json()["data"]["id"]

    async def answer(ticket, rev):
        payload = {
            "kind": "reply",
            "requestId": str(uuid4()),
            "ticket": ticket,
            "revision": rev,
            "text": "response",
            "resolve": rev == 2,
        }
        first = await client.post(staff, json=payload)
        assert first.status_code == 200, first.text
        assert (await client.post(staff, json=payload)).json() == first.json()
        return first.json()["messages"][-1]["id"]

    assert await count() == 0
    one, two = await create(), await create()
    path = url + "/" + str(one)
    assert await count() == 0
    old = await answer(one, 1)
    assert await count() == 1
    assert (await client.get(path, headers=auth)).json()["data"]["unread"] is True
    assert (await client.get(url, headers=auth)).json()["data"]["items"][0]["unread"] is True
    latest = await answer(one, 2)
    await answer(two, 1)
    assert await count() == 2
    await create_user(settings, "ReadTest", "Synthetic9Pass", role="user")
    other = await client.post(
        "/api/app/auth/login",
        json={"client_id": "fire-ios", "username": "ReadTest", "password": "Synthetic9Pass"},
    )
    foreign = {"authorization": "Bearer " + other.json()["data"]["access_token"]}
    assert (await client.get(url + "/unread", headers=foreign)).json()["data"] == {"unread": 0}
    assert (await client.put(path + "/read", headers=foreign, json={"message": latest})).status_code == 404
    stale = await client.put(path + "/read", headers=auth, json={"message": old})
    assert stale.status_code == 200, stale.text
    assert stale.json()["data"] == {"acknowledged": False, "unread": 2}
    assert (await client.put(path + "/read", headers=auth, json={"message": True})).status_code == 400
    before = (await client.get(staff + "/queue")).json()
    for prefix in ("/api/v2/auth/feedback", url):
        read = await client.put(f"{prefix}/{one}/read", headers=auth, json={"message": latest})
        assert read.json()["data"] == {"acknowledged": True, "unread": 1}
    assert await count() == 1
    assert (await client.get(path, headers=auth)).json()["data"]["unread"] is False
    assert (await client.get(staff + "/queue")).json() == before
    assert (await client.get(staff + "/" + str(one))).json()["revision"] == 3
    assert (
        await client.post(
            url,
            headers=auth,
            json={"requestId": str(uuid4()), "ticket": one, "kind": "reply", "text": "more"},
        )
    ).status_code == 200
    assert await count() == 1
    await answer(one, 4)
    assert await count() == 2
