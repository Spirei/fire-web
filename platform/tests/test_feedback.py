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
