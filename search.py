"""
Searching Vinted's public catalogue, without your account.

Everything here runs on an anonymous session of its own: no login cookie, no
bearer token, nothing out of state.json. A search Vinted refuses can therefore
never cost you the login the reposter lives on. What the two do share is your IP
address, so requests are spaced out and a refusal is not argued with.

Found in the web app in December 2026. Vinted ignores a parameter it does not
know and then answers 200 with unfiltered results, so check the results, not the
status code, when you change anything about the filters.
"""
import functools
import json
import re
import threading
import time
from urllib.parse import parse_qs, urlsplit

import config
import vinted_api as api

GAP_SECONDS = 1.5            # between any two requests made here
COOL_DOWN = 600              # after a refusal, nobody asks again before this
ORDERS = ("newest_first", "relevance", "price_low_to_high", "price_high_to_low")

# (id, name) in Vinted's own order. Colours: public GET /api/v2/colors, Dec 2026.
CONDITIONS = [(6, "Nieuw met prijskaartje"), (1, "Nieuw zonder prijskaartje"), (2, "Heel goed"),
              (3, "Goed"), (4, "Veelgebruikt"), (7, "Niet helemaal functioneel")]
COLOURS = [(1, "Zwart"), (3, "Grijs"), (12, "Wit"), (20, "Crème"), (4, "Beige"), (21, "Pasteloranje"),
           (11, "Oranje"), (22, "Koraal"), (7, "Rood"), (23, "Wijnrood"), (5, "Roze"), (24, "Lichtroze"),
           (6, "Paars"), (25, "Lila"), (26, "Lichtblauw"), (9, "Blauw"), (27, "Marineblauw"),
           (17, "Turquoise"), (30, "Mintgroen"), (10, "Groen"), (28, "Donkergroen"), (16, "Khaki"),
           (2, "Bruin"), (29, "Mosterdgeel"), (8, "Geel"), (13, "Zilver"), (14, "Goud"),
           (15, "Meerkleurig"), (32, "Transparant")]

# In a vinted.nl link, but they do not narrow the results down.
LINK_NOISE = {"search_text", "price_from", "price_to", "currency", "order", "page", "time",
              "search_id", "search_start_at", "referrer", "catalog_from", "disable_search_saving"}


class Blocked(api.VintedError):
    """Vinted refuses the anonymous session, also after starting a new one."""


_lock = threading.Lock()     # the web threads and the watcher share one session
_session = None
_last_request = 0.0
_refused_at = 0.0


def _send(session, url, params=None):
    global _last_request
    time.sleep(max(0.0, _last_request + GAP_SECONDS - time.time()))
    try:
        return session.get(url, params=params, timeout=30)
    except api.requests.exceptions.RequestException as e:
        raise api.VintedError(f"could not reach Vinted: {e}") from e
    finally:
        _last_request = time.time()


def _get(url, params=None):
    """GET as an anonymous visitor. The visitor cookies come from the home page."""
    global _session, _refused_at
    with _lock:
        wait = _refused_at + COOL_DOWN - time.time()
        if wait > 0:                 # an assistant that keeps trying only makes it worse
            raise Blocked(f"Vinted refused a search a moment ago; try again in {wait / 60:.0f} minutes")
        for _ in range(2):           # they expire after two hours: once more with new ones
            if _session is None:
                fresh = api.new_session()
                fresh.headers.update({"Accept-Language": "nl-NL,nl;q=0.9,en;q=0.8",
                                      "Locale": "nl-NL"})
                r = _send(fresh, f"https://{config.LOCALE}/")
                if r.status_code >= 400:
                    _refused_at = time.time()
                    raise Blocked(f"{r.status_code} on the Vinted home page")
                _session = fresh
            r = _send(_session, url, params)
            if r.status_code not in (401, 403):
                break
            _session = None
        if r.status_code in (401, 403, 429):
            _refused_at = time.time()
    path = urlsplit(url).path
    if r.status_code in (401, 403, 429):
        raise Blocked(f"{r.status_code} on {path}: Vinted refuses the search")
    if r.status_code >= 400:
        raise api.VintedError(f"{r.status_code} on {path}: {r.text[:200]}")
    return r


def _get_json(url, params=None):
    try:
        return _get(url, params).json()
    except ValueError as e:
        raise api.VintedError(f"non-JSON answer on {urlsplit(url).path}") from e


# ---- a search, as the page sends it and a watch stores it ----------------

def _price(value):
    if value in (None, ""):
        return None
    try:
        number = round(float(value), 2)
    except (TypeError, ValueError):
        raise ValueError(f"'{value}' is not a price.")
    if not 0 <= number < 1e6:                     # also refuses nan
        raise ValueError(f"'{value}' is not a price.")
    return number


def _words(value):
    parts = value if isinstance(value, list) else str(value or "").split(",")
    return [str(p).strip() for p in parts if str(p).strip()]


def clean(raw):
    """A checked copy of a search. Raises ValueError with something readable."""
    raw = raw if isinstance(raw, dict) else {}
    filters = {}
    for kind, picks in (raw.get("filters") or {}).items():
        if not re.fullmatch(r"[a-z_]{1,40}", kind):
            raise ValueError(f"'{kind}' is not a filter.")
        try:
            chosen = {int(p["id"]): str(p.get("title") or f"{kind} #{p['id']}")[:200] for p in picks}
        except (TypeError, KeyError, ValueError, AttributeError):
            raise ValueError(f"The {kind} filter is malformed.")
        if chosen:
            filters[kind] = [{"id": i, "title": t} for i, t in chosen.items()]
    countries = [c.upper() for c in _words(raw.get("countries"))]
    for c in countries:
        if not re.fullmatch(r"[A-Z]{2}", c):
            raise ValueError(f"'{c}' is not a country code; use two letters, like NL or BE.")
    spec = {
        "text": str(raw.get("text") or "").strip()[:200],
        "price_from": _price(raw.get("price_from")),
        "price_to": _price(raw.get("price_to")),
        "filters": filters,
        "strict": bool(raw.get("strict")),
        "exclude": _words(raw.get("exclude")),
        "countries": countries,
    }
    if not spec["text"] and not filters:
        raise ValueError("Enter something to search for, or pick a filter.")
    return spec


def title(spec):
    """A short name for a search: its words, its filters, its price range."""
    parts = [spec["text"]] if spec["text"] else []
    parts += [p["title"].split(" › ")[-1] for picks in spec["filters"].values() for p in picks]
    low, high = spec["price_from"], spec["price_to"]
    if low is not None or high is not None:
        parts.append(f"€{low or 0:g}–{high:g}" if high is not None else f"from €{low:g}")
    return " · ".join(parts)


def parse_link(link):
    """
    The search behind a link copied from vinted.nl's address bar, plus the names
    of any filters in it that could not be taken over.
    """
    parts = urlsplit(str(link or "").strip())
    if not re.fullmatch(r"(www\.)?vinted\.[a-z.]{2,6}", parts.hostname or ""):
        raise ValueError("That is not a Vinted link.")
    ids, ignored = {}, []
    query = parse_qs(parts.query)
    for key, values in query.items():
        key = key.removesuffix("[]")
        kind = "catalog" if key in ("catalog", "catalog_ids") else key.removesuffix("_ids")
        found = [int(x) for v in values for x in v.split(",") if x.strip().isdigit()]
        if key in LINK_NOISE:
            continue
        if (kind == "catalog" or key.endswith("_ids")) and found:
            ids.setdefault(kind, []).extend(found)
        else:
            ignored.append(key)
    for kind in ("catalog", "brand"):              # /catalog/3667-telefoonhoesjes
        in_path = re.match(rf"/{kind}/(\d+)", parts.path)
        if in_path and kind not in ids:
            ids[kind] = [int(in_path.group(1))]
    spec = clean({
        "text": query.get("search_text", [""])[0],
        "price_from": query.get("price_from", [""])[0],
        "price_to": query.get("price_to", [""])[0],
        "filters": {kind: [{"id": i, "title": name(kind, i)} for i in found]
                    for kind, found in ids.items()},
    })
    return spec, ignored


# ---- searching -----------------------------------------------------------

def _amount(value):
    return float(value["amount"]) if value else None


def _summary(item):
    box, photo, user = item.get("item_box") or {}, item.get("photo") or {}, item.get("user") or {}
    thumbs = {t.get("type"): t.get("url") for t in photo.get("thumbnails") or []}
    return {
        "id": item["id"],
        "title": item.get("title") or "",
        "url": f"https://{config.LOCALE}{item.get('url') or '/items/%s' % item['id']}",
        "price": _amount(item.get("price")),
        "total": _amount(item.get("total_item_price")),      # with buyer protection
        "detail": box.get("second_line") or "",              # size and condition
        "label": box.get("accessibility_label") or "",       # title, brand, model, size...
        "thumb": thumbs.get("thumb310x430") or photo.get("url"),
        "photo": photo.get("url"),
        "seller": user.get("login") or "",
        "seller_id": user.get("id"),
        "promoted": bool(item.get("promoted")),
    }


def search(spec, page=1, per_page=96, order="newest_first"):
    params = {"page": page, "per_page": per_page, "order": order, "currency": "EUR"}
    if spec["text"]:
        params["search_text"] = spec["text"]
    for key in ("price_from", "price_to"):
        if spec[key] is not None:
            params[key] = spec[key]
    for kind, picks in spec["filters"].items():
        params[f"attribute_ids[{kind}]"] = ",".join(str(p["id"]) for p in picks)
    host = config.LOCALE.replace("www.", "api.", 1)
    body = _get_json(f"https://{host}/svc-catalogue/items", params)
    pages = body.get("pagination") or {}
    return {"items": [_summary(i) for i in body.get("items") or []],
            "total": pages.get("total_entries"), "pages": pages.get("total_pages") or 1}


def matches(spec, item):
    """Vinted's search is fuzzy ("iphone air case" also finds AirPods); this is not."""
    text = f"{item['title']} {item['label']}".lower()
    if any(word.lower() in text for word in spec["exclude"]):
        return False
    return not spec["strict"] or all(word in text for word in spec["text"].lower().split())


@functools.lru_cache(maxsize=4096)
def seller_country(user_id):
    """Two-letter country of a seller. Not in the search results, so one request each."""
    try:
        body = _get_json(f"https://{config.LOCALE}/api/v2/users/{user_id}")
    except api.VintedError as e:
        if not str(e).startswith("404"):
            raise
        return ""                                # account gone: never going to be known
    return (body.get("user") or {}).get("country_iso_code") or ""


def _page_data(page):
    """What a Vinted page was built from. Next.js streams it as string fragments."""
    return "".join(json.loads(s) for s in
                   re.findall(r'self\.__next_f\.push\(\[1,("(?:[^"\\]|\\.)*")\]\)', page))


def listing(item_id):
    """One listing in full, off its public page: search results have no description."""
    try:
        page = _get(f"https://{config.LOCALE}/items/{int(item_id)}").text
    except api.VintedError as e:
        if not str(e).startswith("404"):
            raise
        raise api.VintedError(f"listing {item_id} does not exist (any more)") from e
    blocks = re.findall(r'<script[^>]*type="application/ld\+json"[^>]*>(.*?)</script>', page, re.S)
    product = next((b for b in map(json.loads, blocks) if b.get("@type") == "Product"), None)
    if not product:
        raise api.VintedError(f"listing {item_id} cannot be read; it may be sold or removed")
    data = _page_data(page)
    facts = {json.loads(f'"{name}"'): json.loads(f'"{value}"') for name, value in re.findall(
        r'"code":"\w+","data":\{[^{}]*?"title":"((?:[^"\\]|\\.)*)","value":"((?:[^"\\]|\\.)*)"', data)}
    seller = re.search(r'"seller_?[iI]d":"?(\d+)', data)
    try:
        country = seller_country(int(seller.group(1))) if seller else ""
    except api.VintedError:
        country = ""                             # nice to have, the listing itself is in
    offer = product.get("offers") or {}
    main = product.get("image")                  # only the first photo; the page data has them all
    start = data.find('"photos":[{')
    photos = [p.get("url") for p in json.JSONDecoder().raw_decode(data, start + len('"photos":'))[0]] \
        if start >= 0 else []
    if main not in photos:                       # somebody else's photos, or the page changed
        photos = [main] if main else []
    return {"id": int(item_id), "title": product.get("name"), "description": product.get("description"),
            "price": offer.get("price"), "category": product.get("category"), "facts": facts,
            "for_sale": offer.get("availability") == "InStock" and '"is_reserved":true' not in data,
            "seller_country": country, "photo": main, "photos": photos,
            "url": offer.get("url")}


# ---- names for the numbers ------------------------------------------------

def _daily(load):
    """Keep a list that rarely changes for a day. A failed load is not kept."""
    kept = {}

    @functools.wraps(load)
    def wrapper():
        if not kept or time.time() - kept["at"] > 86400:
            kept.update(value=load(), at=time.time())
        return kept["value"]
    return wrapper


@_daily
def categories():
    """[{id, title}] of the whole tree, title being the full path."""
    data = _page_data(_get(f"https://{config.LOCALE}/catalog").text)
    start = data.find('"catalogTree":[')
    if start < 0:
        raise api.VintedError("the category list is no longer in Vinted's catalogue page")
    tree, _ = json.JSONDecoder().raw_decode(data, start + len('"catalogTree":'))
    out = []

    def walk(nodes, path):
        for n in nodes:
            here = path + [n["title"]]
            out.append({"id": n["id"], "title": " › ".join(here)})
            walk(n.get("catalogs") or [], here)
    walk(tree, [])
    return out


@_daily
def _sizes():
    """{id: (size, what it is for)}; XXL exists for men, for women and for children."""
    groups = _get_json(f"https://{config.LOCALE}/api/v2/size_groups").get("size_groups") or []
    return {s["id"]: (s["title"], g.get("description") or "") for g in groups for s in g.get("sizes") or []}


def suggest(kind, text):
    """Categories, brands or sizes to pick from while typing."""
    text = text.strip().lower()
    if kind == "size":
        return [{"id": i, "title": f"{size} ({group})"} for i, (size, group) in _sizes().items()
                if text in re.split(r"\s*[/|]\s*", size.lower())][:25]
    if len(text) < 2:
        return []
    if kind == "brand":
        body = _get_json(f"https://{config.LOCALE}/api/v2/brands", {"keyword": text})
        return [{"id": b["id"], "title": b["title"]} for b in body.get("brands") or []][:15]
    hits = [c for c in categories() if text in c["title"].lower()]
    # a category named like that comes before everything that merely sits under one
    hits.sort(key=lambda c: (text not in c["title"].split(" › ")[-1].lower(), len(c["title"])))
    return hits[:25]


def name(kind, number):
    """The name behind a filter's number; None if Vinted does not say."""
    if kind in ("status", "color"):
        return dict(CONDITIONS if kind == "status" else COLOURS).get(number)
    try:
        if kind == "catalog":
            return next((c["title"] for c in categories() if c["id"] == number), None)
        if kind == "brand":
            return _get_json(f"https://{config.LOCALE}/api/v2/brands/{number}")["brand"]["title"]
        if kind == "size":
            return _sizes()[number][0]
    except (api.VintedError, KeyError):
        pass                                     # the number still filters fine
    return None
