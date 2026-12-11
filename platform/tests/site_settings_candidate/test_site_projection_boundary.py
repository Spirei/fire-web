"""Pure public-projection boundary: no PostgreSQL fixture or external transport."""

import pytest
from fastapi import HTTPException

from alcor_api.site_settings import DEFAULTS, public_projection


ICON = "1996aa00-0123-4321-9f00-0123456789ab"
PRIVATE = "SyntheticPrivate9"


class AssetQuery:
    def __init__(self, expected_ids, *, quarantined=False, kind="ico"):
        self.expected_ids = expected_ids
        self.quarantined = quarantined
        self.kind = kind
        self.calls = 0

    async def execute(self, query, params):
        sql = " ".join(query.split())
        assert "SELECT a.id,a.kind,a.public_path,a.served_sha256," in sql
        assert "EXISTS(SELECT 1 FROM restore_quarantine WHERE category='external_delivery_disabled')" in sql
        assert "FROM (VALUES (1)) AS seed(n) LEFT JOIN system_asset_versions a ON a.id=ANY(%s::uuid[])" in sql
        assert params == (self.expected_ids,)
        assert PRIVATE not in sql and PRIVATE not in str(params)
        self.calls += 1
        return self

    async def fetchall(self):
        # The LEFT JOIN returns its seed row even with no matching assets.
        row = {"id": None, "quarantined": self.quarantined}
        if ICON in self.expected_ids:
            row.update(id=ICON, kind=self.kind, public_path="/uploads/ico/site.png", served_sha256="a" * 64)
        return [row]


@pytest.mark.parametrize("with_icon,quarantined", [(False, False), (True, False), (True, True)])
async def test_unknown_restored_private_keys_never_expand_public_contract(with_icon, quarantined):
    settings = {
        "title": "Synthetic",
        "smtpPassword": PRIVATE,
        "futurePrivateProvider": {"token": PRIVATE},
    }
    if with_icon:
        settings["ico"] = ICON
    row = {"settings": settings.copy(), "allow_register": True}
    connection = AssetQuery([ICON] if with_icon else [], quarantined=quarantined)
    result = await public_projection(connection, row, True)
    assert connection.calls == 1
    assert set(result) == (set(DEFAULTS) - {"pwaIcon"}) | {"allowRegister", "emailRegistration"}
    assert result["title"] == "Synthetic"
    assert result["ico"] == ("/uploads/ico/site.png?sha256=" + "a" * 64 if with_icon else "")
    assert result["emailRegistration"] is (not quarantined)
    assert PRIVATE not in str(result)
    assert row["settings"] == settings


async def test_asset_of_other_kind_cannot_populate_public_icon():
    row = {"settings": {"ico": ICON}, "allow_register": True}
    connection = AssetQuery([ICON], kind="background")
    with pytest.raises(HTTPException) as failure:
        await public_projection(connection, row, False)
    assert failure.value.status_code == 503
    assert connection.calls == 1
