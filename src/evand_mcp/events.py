"""Evand event, venue and organizer discovery without account actions."""

from __future__ import annotations

import json
import re
from typing import Annotated
from urllib.parse import quote

from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from .http import SITE, fetch
from .registry import tool

API = "https://api.evand.com"
Page = Annotated[int, Field(ge=1, le=500, description="One-based page.")]
Limit = Annotated[int, Field(ge=1, le=20, description="Maximum number of results.")]
Query = Annotated[str | None, Field(max_length=100, description="Persian keywords or name.")]
Slug = Annotated[
    str, Field(min_length=1, max_length=250, description="Use the slug returned by a previous tool, without the URL.")
]
_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")


def _text(value):
    return " ".join(str(value or "").translate(_DIGITS).split())


def _slug(value):
    if not re.fullmatch(r"[\w.\u200c-]+", value) or not value.strip("."):
        raise ToolError("Pass only the event or organizer slug.")
    return quote(value, safe="")


async def _page(url, params=None):
    raw = await fetch(url, params)
    m = re.search(r'<script\b[^>]*\bid="__NEXT_DATA__"[^>]*>(.*?)</script>', raw, re.S)
    if not m:
        raise ToolError("The page did not include its public data. Try again later.")
    try:
        props = json.loads(m[1])["props"]["pageProps"]
    except (ValueError, TypeError, KeyError) as exc:
        raise ToolError("The page returned unexpected data.") from exc
    if not isinstance(props, dict):
        raise ToolError("The page did not return a public data object.")
    return props


async def _api(path, params):
    try:
        data = json.loads(await fetch(API + path, params))
    except ValueError as exc:
        raise ToolError("Evand returned invalid JSON.") from exc
    if not isinstance(data, dict) or not isinstance(data.get("data"), list):
        raise ToolError("Unexpected Evand list response.")
    for row in data["data"]:
        if not isinstance(row, dict) or not isinstance(row.get("name"), str):
            raise ToolError("Evand returned an incomplete record.")
        if path == "/cities":
            if not isinstance(row.get("id"), int):
                raise ToolError("Evand returned an incomplete city.")
        elif not isinstance(row.get("slug"), str):
            raise ToolError("Evand returned an incomplete event.")
    return data


def _total(data, page):
    try:
        pagination = data["meta"]["pagination"]
        total = pagination["total"]
    except (KeyError, TypeError) as exc:
        raise ToolError("Evand did not return the result count.") from exc
    if not isinstance(total, int) or total < 0:
        raise ToolError("Evand returned an invalid result count.")
    if str(pagination.get("current_page", 1)) != str(page):
        raise ToolError("Evand did not return the requested page.")
    return total


def _flag(value):
    if value in ("yes", "true", True):
        return True
    if value in ("no", "false", False):
        return False
    return None


def _cards(rows, limit, online=None, max_price=None, city=None):
    """Public feeds often omit visibility flags. Respect them whenever supplied."""
    events = []
    for row in rows:
        if any(key in row and _flag(row[key]) is not False for key in ("isPrivate", "is_private", "private")):
            continue
        if any(key in row and _flag(row[key]) is not True for key in ("published", "isPublished", "is_published")):
            continue
        if online is not None and _flag(row.get("online")) is not online:
            continue
        if city is not None and _text(row.get("city_name")) != city:
            continue
        price = row.get("minimum_ticket_price")
        if max_price is not None and (type(price) not in (int, float) or not 0 <= price <= max_price):
            continue
        events.append(_card(row))
        if len(events) == limit:
            break
    return events


def _card(event):
    org = (event.get("organization") or {}).get("data") or {}
    return {
        "slug": event["slug"],
        "name": _text(event["name"]),
        "city": event.get("city_name"),
        "online": _flag(event.get("online")),
        "start": event.get("start_date"),
        "end": event.get("end_date"),
        "min_price_toman": event.get("minimum_ticket_price"),
        "max_price_toman": event.get("maximum_ticket_price"),
        "sold_out": event.get("soldout"),
        "ended": event.get("ended"),
        "organizer": _text(org.get("name") or event.get("organization_name")),
        "organizer_slug": org.get("slug") or event.get("organization_slug"),
        "url": f"{SITE}/events/{quote(event['slug'], safe='')}",
    }


async def _cities():
    return (await _api("/cities", {"include": "province", "sort": "eventCount"}))["data"]


@tool("Cities with events")
async def ev_cities(query: Query = None, limit: Limit = 10) -> dict:
    """Find city IDs for event searches, ranked by the site's event counts."""
    return {
        "cities": [
            {
                "city_id": c["id"],
                "name": c["name"],
                "province": ((c.get("province") or {}).get("data") or {}).get("name"),
                "events": c.get("events_count"),
            }
            for c in await _cities()
            if _text(query) in c["name"]
        ][:limit]
    }


@tool("Find public events")
async def ev_search(
    query: Query = None,
    city_id: Annotated[
        int | None, Field(ge=1, le=99999, description="City ID from ev_cities, e.g. 87 for Tehran.")
    ] = None,
    online: Annotated[bool | None, Field(description="True for remote attendance, false for in-person events.")] = None,
    max_price: Annotated[
        int | None, Field(ge=0, le=10**10, description="Maximum ticket price in Toman. Zero for a free option.")
    ] = None,
    trending: bool = False,
    page: Page = 1,
    limit: Limit = 6,
) -> dict:
    """Find events by topic, city, attendance format and ticket budget.

    A city restricts results to in-person events. The minimum may describe one ticket tier. Use ev_event for schedules.
    """
    city = None
    if city_id is not None:
        if online:
            raise ToolError("Choose a city for in-person events or omit it for online events.")
        online = False
        # Event cards expose city_name only, even when include=city is set.
        city = next((_text(c["name"]) for c in await _cities() if c["id"] == city_id), None)
        if not city:
            raise ToolError("Unknown city ID. Choose an ID from ev_cities.")
    data = await _api(
        "/v2/events",
        {
            "q": _text(query) or None,
            "city_id": city_id,
            "online": None if online is None else ("yes" if online else "no"),
            "max_price": max_price,
            "sort": "trending" if trending else None,
            "include": "city,organization,prices",
            "page": page,
            "per_page": limit,
        },
    )
    return {
        "total": _total(data, page),
        "page": page,
        "events": _cards(data["data"], limit, online, max_price, city),
    }


@tool("Event details and ticket tiers")
async def ev_event(slug: Slug) -> dict:
    """Read the public schedule, organizer, venue, ticket prices and tier availability."""
    url = f"{SITE}/events/{_slug(slug)}"
    e = ((await _page(url)).get("event") or {}).get("data") or {}
    if not e.get("name") or e.get("slug") != slug or e.get("isPrivate") is not False or e.get("published") != "yes":
        raise ToolError("Evand did not return a public, published event.")
    org = e.get("organization") or {}
    return {
        "slug": e["slug"],
        "name": _text(e["name"]),
        "category": e.get("category"),
        "type": e.get("type"),
        "start": e.get("originalStartDate"),
        "end": e.get("originalEndDate"),
        "online": e.get("online"),
        "city": e.get("city"),
        "venue": _text(e.get("fullLocation"))[:200] if not e.get("online") else None,
        "organizer": _text(org.get("name")),
        "organizer_slug": org.get("slug"),
        "cancelled": e.get("isCancelled"),
        "ended": e.get("isEnded"),
        "purchasable": e.get("isPurchasable"),
        "sessions": [
            {"id": s.get("id"), "label": _text(s.get("label")), "start": s.get("startDate"), "end": s.get("endDate")}
            for s in (e.get("showtimes") or [])[:20]
        ],
        "tickets": [
            {
                "title": _text(t["title"]),
                "price_toman": t.get("rawPrice"),
                "available": t.get("available"),
                "session_id": t.get("showtimeId"),
            }
            for t in (e.get("tickets") or [])[:20]
        ],
        "url": url,
    }


@tool("Organizer and recent events")
async def ev_organizer(slug: Slug, page: Page = 1) -> dict:
    """Read an organizer profile and up to ten events, including past events.

    Pass organizer_slug from ev_event or ev_search.
    """
    path = "/organizations/" + _slug(slug)
    profile = ((await _page(SITE + path)).get("organization") or {}).get("data") or {}
    if not profile.get("name") or profile.get("slug") != slug:
        raise ToolError("Evand did not return this organizer.")
    data = await _api(path + "/events", {"page": page})
    for row in data["data"]:
        org = (row.get("organization") or {}).get("data") or {}
        if any(value and value != slug for value in (row.get("organization_slug"), org.get("slug"))):
            raise ToolError("Evand returned events for a different organizer.")
    return {
        "name": _text(profile["name"]),
        "slug": profile.get("slug"),
        "followers": profile.get("followersCount"),
        "total": _total(data, page),
        "page": page,
        "events": _cards(data["data"], 10),
        "url": SITE + path,
    }


@tool("Similar events")
async def ev_similar(slug: Slug, limit: Limit = 4) -> dict:
    """See events recommended on the selected Evand event page."""
    data = await _api("/recommendation/events/" + _slug(slug) + "/similar", {"per_page": limit})
    return {"events": _cards(data["data"], limit)}
