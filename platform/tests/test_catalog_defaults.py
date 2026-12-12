from uuid import uuid4
from pathlib import Path

from alcor_api.catalog_defaults import seed_brokers
from test_fire_current_web import seed_asset
from test_fire_web import fire_login
from test_legacy_asset_directory import write


async def test_catalog_cn_brokers_region_names_and_market_flags(client, admin, app, tmp_path):
    await fire_login(client)
    root = tmp_path / "uploads"
    app.state.legacy_asset_directory.root = root
    write(root, "asset/flag/gb.svg")
    write(root, "asset/flag/sg.svg")
    write(root, "asset/market/SG.svg")
    await seed_asset(app, "AD", "flag", "OTHER")
    artwork = Path(__file__).resolve().parents[2] / "public/broker-presets"
    seed_brokers(root, artwork)
    seed_brokers(root, artwork)

    async def listing(kind, **params):
        response = await client.get("/api/assets/catalog", params={"type": kind, **params})
        assert response.status_code == 200, response.text
        return response.json()

    assert (await listing("flag", q="安道尔"))["assets"][0]["code"] == "AD"
    markets = (await listing("market"))["assets"]
    assert len(markets) == 2
    images = {row["code"]: row["imageUrl"] for row in markets}
    assert "flag/gb.svg" in images["UK"]
    assert "market/SG.svg" in images["SG"]
    assert (await listing("broker", market="CN"))["total"] == 41
    broker = (await listing("broker", q="中信证券"))["assets"][0]
    assert broker["displayCode"] == "CITICS"
    assert broker["imageUrl"] and broker["brokerMarkets"] == ["CN"]

    for action in ("remove", "restore"):
        state = await listing("market")
        response = await client.post("/api/assets/catalog", json={
            "action": action, "ids": ["market:UK"], "revision": state["revision"], "requestId": str(uuid4()),
        })
        assert response.status_code == 200, response.text
        assert (await listing("market", q="UK"))["total"] == int(action == "restore")
        assert (await listing("flag", q="GB"))["total"] == 1
