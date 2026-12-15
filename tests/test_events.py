import json

import pytest
from conftest import fixture
from mcp.server.mcpserver.exceptions import ToolError

from evand_mcp import events

pytestmark = pytest.mark.anyio


@pytest.mark.parametrize("props", ["null", "[]"])
async def test_invalid_page_props(site, props):
    site["/page"] = '<script id="__NEXT_DATA__">{"props":{"pageProps":' + props + "}}</script>"
    with pytest.raises(ToolError):
        await events._page(events.SITE + "/page")


@pytest.mark.parametrize("raw", ['{"data":[null]}', '{"data":[{}]}'])
async def test_corrupt_cities(site, raw):
    site["/cities"] = raw
    with pytest.raises(ToolError):
        await events.ev_cities()


@pytest.mark.parametrize("raw", ['{"data":[]}', '{"data":[null],"meta":{"pagination":{"total":1}}}'])
async def test_corrupt_results(site, raw):
    site["/v2/events"] = raw
    with pytest.raises(ToolError):
        await events.ev_search()


EVENT = "sample-size-and-power-analysis"
ORG = "دکتر-فرزان-مددی-زاده-53807873"


async def test_filtering_and_price_ranges(client, site):
    site["/cities"] = fixture("cities.json")
    data = json.loads(fixture("events.json"))
    data["meta"]["pagination"]["current_page"] = 2
    site["/v2/events"] = json.dumps(data)
    city = (await client.call_tool("ev_cities", {"query": "تهران"})).structured_content["cities"][0]
    assert city["city_id"] == 87 and city["name"] == "تهران"
    result = (
        await client.call_tool("ev_search", {"query": " پایتون ", "online": True, "limit": 1, "page": 2})
    ).structured_content
    q = site.calls[-1].url.params
    assert q["q"] == "پایتون" and q["online"] == "yes" and q["page"] == "2" and q["per_page"] == "1"
    assert result["total"] == 14 and len(result["events"]) == 1
    card = result["events"][0]
    assert card["online"] and card["organizer_slug"] == "cs50xtehran"
    assert (card["min_price_toman"], card["max_price_toman"]) == (3890000, 5890000)
    data["meta"]["pagination"]["current_page"] = 1
    data["data"] += [
        dict(data["data"][0], slug="onsite-paid", online="no", minimum_ticket_price=200000),
        dict(data["data"][0], slug="online-free", online="yes", minimum_ticket_price=0),
        dict(data["data"][0], slug="unknown-price", online=False, minimum_ticket_price=None),
        dict(data["data"][0], slug="unknown-format", online=None, minimum_ticket_price=0),
        dict(data["data"][0], slug="onsite-free", online="no", minimum_ticket_price=0, city_name="تهران"),
    ]
    site["/v2/events"] = json.dumps(data)
    free = await client.call_tool("ev_search", {"city_id": 87, "online": False, "max_price": 0, "limit": 1})
    q = site.calls[-1].url.params
    assert q["city_id"] == "87" and q["online"] == "no" and q["max_price"] == "0"
    assert [row["slug"] for row in free.structured_content["events"]] == ["onsite-free"]


async def test_city_without_format_requires_in_person_and_city_before_limit(client, site):
    site["/cities"] = fixture("cities.json")
    data = json.loads(fixture("events.json"))
    remote = data["data"][0]
    data["data"] = [
        remote,
        dict(remote, slug="online-in-city", city_name="تهران"),
        dict(remote, slug="missing-city", online="no"),
        dict(remote, slug="another-city", online="no", city_name="اصفهان"),
        dict(remote, slug="in-tehran", online="no", city_name="تهران"),
    ]
    site["/v2/events"] = json.dumps(data)
    result = await client.call_tool("ev_search", {"city_id": 87, "limit": 1})
    assert [row["slug"] for row in result.structured_content["events"]] == ["in-tehran"]
    assert site.calls[-1].url.params["online"] == "no"
    assert site.calls[-1].url.params["city_id"] == "87"


async def test_invalid_or_online_city_requests_do_not_search(client, site):
    site["/cities"] = fixture("cities.json")
    assert (await client.call_tool("ev_search", {"city_id": 87, "online": True})).is_error
    assert not site.calls
    assert (await client.call_tool("ev_search", {"city_id": 99999})).is_error
    assert [r.url.path for r in site.calls] == ["/cities"]


@pytest.mark.parametrize("tool", ["ev_search", "ev_organizer", "ev_similar"])
async def test_private_and_unpublished_cards_excluded(client, site, tool):
    site[f"/organizations/{ORG}"] = fixture("org.html")
    route, source, args = {
        "ev_search": ("/v2/events", "events.json", {"limit": 1}),
        "ev_organizer": (f"/organizations/{ORG}/events", "org_events.json", {"slug": ORG}),
        "ev_similar": (f"/recommendation/events/{EVENT}/similar", "similar.json", {"slug": EVENT, "limit": 1}),
    }[tool]
    data = json.loads(fixture(source))
    card = data["data"][0]
    data["data"] = [
        dict(card, slug="private", isPrivate=True),
        dict(card, slug="hidden", is_private="yes"),
        dict(card, slug="draft", published="no"),
        dict(card, slug="unpublished", published=False),
        card,
    ]
    site[route] = json.dumps(data)
    result = await client.call_tool(tool, args)
    assert [row["slug"] for row in result.structured_content["events"]] == [card["slug"]]


@pytest.mark.parametrize("tool", ["ev_search", "ev_organizer"])
async def test_reject_substituted_page(client, site, tool):
    site["/v2/events"] = fixture("events.json")
    site[f"/organizations/{ORG}"] = fixture("org.html")
    site[f"/organizations/{ORG}/events"] = fixture("org_events.json")
    args = {"page": 2} if tool == "ev_search" else {"slug": ORG, "page": 2}
    assert (await client.call_tool(tool, args)).is_error


@pytest.mark.parametrize("tool", ["ev_event", "ev_organizer"])
async def test_reject_unrelated_detail_slug(client, site, tool):
    site["/events/unrelated"] = fixture("event.html")
    site["/organizations/unrelated"] = fixture("org.html")
    site["/organizations/unrelated/events"] = fixture("org_events.json")
    assert (await client.call_tool(tool, {"slug": "unrelated"})).is_error
    assert len(site.calls) == 1


@pytest.mark.parametrize("source", ["flat", "nested", "conflict"])
async def test_reject_other_organizer_in_feed(client, site, source):
    site[f"/organizations/{ORG}"] = fixture("org.html")
    data = json.loads(fixture("org_events.json"))
    other = json.loads(fixture("events.json"))["data"][0]
    if source == "flat":
        data["data"][0]["organization_slug"] = "cs50xtehran"
    else:
        data["data"][0] = other
        if source == "conflict":
            other["organization_slug"] = ORG
    site[f"/organizations/{ORG}/events"] = json.dumps(data)
    assert (await client.call_tool("ev_organizer", {"slug": ORG})).is_error


async def test_event_organizer_and_recommendations(client, site):
    site[f"/events/{EVENT}"] = fixture("event.html")
    site[f"/organizations/{ORG}"] = fixture("org.html")
    site[f"/organizations/{ORG}/events"] = fixture("org_events.json")
    site[f"/recommendation/events/{EVENT}/similar"] = fixture("similar.json")
    d = (await client.call_tool("ev_event", {"slug": EVENT})).structured_content
    assert d["online"] and d["organizer_slug"] == ORG
    assert d["tickets"][0]["price_toman"] == 200000 and d["tickets"][0]["available"]
    assert d["sessions"][0]["start"] == d["start"]
    o = (await client.call_tool("ev_organizer", {"slug": ORG})).structured_content
    assert o["followers"] == 929 and o["total"] == 82
    assert o["events"][0]["min_price_toman"] == 0 and o["events"][0]["online"]
    similar = (await client.call_tool("ev_similar", {"slug": EVENT})).structured_content
    assert similar["events"][0]["slug"] and similar["events"][0]["online"]


@pytest.mark.parametrize("slug", ["..", "../admin", "%2F", "https://other.invalid", "foo?bar"])
async def test_reject_bad_slug(client, site, slug):
    assert (await client.call_tool("ev_event", {"slug": slug})).is_error
    assert not site.calls


async def test_private_events_are_not_returned(client, site):
    site[f"/events/{EVENT}"] = fixture("event.html").replace('"isPrivate": false', '"isPrivate": true')
    assert (await client.call_tool("ev_event", {"slug": EVENT})).is_error


async def test_empty_and_malformed_searches(client, site):
    site["/v2/events"] = '{"data":[],"meta":{"pagination":{"total":0}}}'
    assert (await client.call_tool("ev_search", {"query": "zzzz"})).structured_content["events"] == []
    site["/v2/events"] = '{"error":true}'
    assert (await client.call_tool("ev_search", {"query": "oops"})).is_error
