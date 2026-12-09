"""Retired Web log readers leave no HTTP or discovery surface."""

RETIRED = (
    "/api/activities", "/api/activities/daily-summary",
    "/api/portfolio/daily-summary", "/api/activities/imported",
)


async def test_removed_readers_are_absent_for_authenticated_users(client, admin, app):
    for path in RETIRED:
        assert (await client.get(path)).status_code == 404
        assert path not in app.openapi()["paths"]
