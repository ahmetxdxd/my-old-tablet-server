"""Web data for widgets, fetched only when a widget on screen asks: news feeds, exchange rates, crypto.

Every answer is cached, so ten widgets (or a reloading panel) cost one request. Public APIs without keys:
  * rates:  https://open.er-api.com  (daily reference rates)
  * crypto: https://api.coingecko.com
"""

import json
import re
import threading
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

from common import ValidationError

FEED_TTL = 15 * 60
RATES_TTL = 60 * 60
CRYPTO_TTL = 5 * 60
MAX_FEED_BYTES = 2 * 1024 * 1024
URL_RE = re.compile(r"^https?://[^\s\"'<>`\\]{3,500}$")
CURRENCY_RE = re.compile(r"^[A-Z]{3}$")
COIN_RE = re.compile(r"^[a-z0-9-]{1,40}$")
TAG_RE = re.compile(r"<[^>]+>")

_cache = {}
_lock = threading.Lock()


def _cached(key, ttl, loader):
    with _lock:
        hit = _cache.get(key)
        if hit and time.time() - hit[0] < ttl:
            return hit[1]
    try:
        data = loader()
    except (OSError, ValueError, KeyError, TypeError, ET.ParseError) as exc:
        if hit:
            return dict(hit[1], stale=True)
        return {"error": f"Could not load ({type(exc).__name__})."}
    with _lock:
        _cache[key] = (time.time(), data)
        if len(_cache) > 64:
            del _cache[min(_cache, key=lambda k: _cache[k][0])]
    return data


def _get(url, timeout=12, limit=MAX_FEED_BYTES):
    req = urllib.request.Request(url, headers={"User-Agent": "my-tablet-server"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read(limit + 1)[:limit]


def _local(tag):
    return tag.rsplit("}", 1)[-1]


def _text(node, *names):
    for child in node:
        if _local(child.tag) in names:
            if _local(child.tag) == "link" and child.get("href"):
                return child.get("href")
            return (child.text or "").strip()
    return ""


def parse_feed(raw):
    """RSS 2.0, RSS 1.0 (RDF) and Atom. Returns {"title", "items": [{"title", "link", "time"}]}."""
    root = ET.fromstring(raw)
    channel = next((c for c in root if _local(c.tag) == "channel"), root)
    title = _text(channel, "title")
    items = []
    for node in root.iter():
        if _local(node.tag) not in ("item", "entry"):
            continue
        headline = TAG_RE.sub("", _text(node, "title"))[:200]
        if not headline:
            continue
        items.append({"title": headline, "link": _text(node, "link")[:500],
                      "time": _text(node, "pubDate", "published", "updated", "date")[:40]})
    return {"title": TAG_RE.sub("", title)[:80], "items": items[:50]}


def feed(url):
    if not URL_RE.match(str(url or "")):
        raise ValidationError("a feed address starts with http:// or https://")
    return _cached(("feed", url), FEED_TTL, lambda: parse_feed(_get(url)))


def feeds(urls, count=10):
    """Several feeds merged, newest-looking first (feeds keep their own order)."""
    lists = [dict(feed(u), url=u) for u in urls[:8]]
    merged = []
    for depth in range(count):
        for data in lists:
            items = data.get("items") or []
            if depth < len(items):
                merged.append(dict(items[depth], source=data.get("title") or data["url"]))
    errors = [f"{d['url']}: {d['error']}" for d in lists if d.get("error")]
    return {"items": merged[:count], "errors": errors}


def rates(base, symbols):
    base = str(base or "EUR").upper()
    if not CURRENCY_RE.match(base):
        raise ValidationError("currency codes have three letters, like EUR")
    wanted = [s for s in (str(x).upper() for x in symbols) if CURRENCY_RE.match(s)][:12]

    def load():
        data = json.loads(_get(f"https://open.er-api.com/v6/latest/{base}").decode())
        if data.get("result") != "success":
            raise ValueError(data.get("error-type", "failed"))
        return {"base": base, "rates": data["rates"], "updated": data.get("time_last_update_unix")}
    data = _cached(("rates", base), RATES_TTL, load)
    if data.get("error"):
        return data
    # price of one unit of each currency in the base currency
    return {"base": base, "updated": data.get("updated"), "stale": data.get("stale", False),
            "prices": [{"code": s, "price": round(1 / data["rates"][s], 4) if data["rates"].get(s) else None}
                       for s in wanted]}


def crypto(ids, base):
    coins = [c for c in (str(x).lower() for x in ids) if COIN_RE.match(c)][:10]
    base = str(base or "EUR").lower()
    if not coins:
        return {"coins": []}
    if not re.match(r"^[a-z]{3}$", base):
        raise ValidationError("currency codes have three letters, like EUR")
    query = urllib.parse.urlencode({"ids": ",".join(coins), "vs_currencies": base, "include_24hr_change": "true"})

    def load():
        data = json.loads(_get("https://api.coingecko.com/api/v3/simple/price?" + query).decode())
        return {"coins": [{"id": c, "price": (data.get(c) or {}).get(base),
                           "change": (data.get(c) or {}).get(base + "_24h_change")} for c in coins]}
    return _cached(("crypto", query), CRYPTO_TTL, load)
