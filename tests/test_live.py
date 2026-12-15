import pytest

pytestmark = [pytest.mark.live, pytest.mark.anyio]


async def test_live_events_and_organizer(client):
    r = (await client.call_tool("ev_search", {"online": True, "limit": 4})).structured_content
    assert r["events"] and all(e["online"] for e in r["events"])
    event = r["events"][0]
    d = (await client.call_tool("ev_event", {"slug": event["slug"]})).structured_content
    assert d["name"] == event["name"] and d["start"] and d["online"]
    org = (await client.call_tool("ev_organizer", {"slug": d["organizer_slug"]})).structured_content
    assert org["events"] and org["name"] == d["organizer"]
    related = (await client.call_tool("ev_similar", {"slug": d["slug"]})).structured_content
    assert isinstance(related["events"], list)


async def test_live_city_and_free(client):
    city = (await client.call_tool("ev_cities", {"query": "تهران"})).structured_content["cities"][0]
    data = (
        await client.call_tool("ev_search", {"city_id": city["city_id"], "max_price": 0, "online": False})
    ).structured_content
    assert data["events"] and all(
        e["city"] == "تهران" and e["min_price_toman"] == 0 and e["online"] is False for e in data["events"]
    )
