"""Self-check for search.py and watcher.py, without touching Vinted: python test_watcher.py"""
import os
import tempfile
import xml.etree.ElementTree as ET

folder = tempfile.mkdtemp()
os.environ.update(WATCHES_PATH=f"{folder}/watches.json")

import notify                       # noqa: E402  (config reads the environment on import)
import search                       # noqa: E402
import watcher                      # noqa: E402

search.categories = lambda: [{"id": 3667, "title": "Elektronica › Mobiele telefoonhoesjes"}]
search._get_json = lambda url, params=None: {"brand": {"title": "Apple"}}


def listing(number, title="iPhone Air case", promoted=False):
    return {"id": number, "title": title, "label": f"{title}, merk: Apple", "detail": "Heel goed",
            "url": f"https://www.vinted.nl/items/{number}", "price": 5.0, "total": 5.95, "photo": "https://x/y.webp",
            "thumb": None, "seller": "a", "seller_id": number, "promoted": promoted}


def ids(items):
    return [i["id"] for i in items]


# --- a pasted link: old and new spelling, the category in the path, and what is not supported
spec, ignored = search.parse_link(
    "https://www.vinted.nl/catalog/3667-x?search_text=iphone%20air&brand_ids[]=54661&status_ids[]=6&status_ids[]=1"
    "&price_to=20&currency=EUR&order=newest_first&search_by_image_id=9")
assert spec["text"] == "iphone air" and spec["price_to"] == 20 and spec["price_from"] is None
assert {k: ids(v) for k, v in spec["filters"].items()} == {"brand": [54661], "status": [6, 1], "catalog": [3667]}
assert spec["filters"]["status"][0]["title"] == "Nieuw met prijskaartje" and ignored == ["search_by_image_id"]
assert search.title(spec) == ("iphone air · Apple · Nieuw met prijskaartje · Nieuw zonder prijskaartje"
                             " · Mobiele telefoonhoesjes · €0–20")
for bad in ("https://evil.example/catalog?search_text=x", "https://vinted.nl.evil.example/catalog", "x", None):
    try:
        search.parse_link(bad)
        raise SystemExit(f"accepted {bad}")
    except ValueError:
        pass
for bad in ({}, {"text": "x", "price_to": "nan"}, {"text": "x", "countries": "Holland"},
            {"text": "x", "filters": {"brand": [{"id": "a"}]}}, {"text": "x", "filters": {"a]b": [{"id": 1}]}}):
    try:
        search.clean(bad)
        raise SystemExit(f"accepted {bad}")
    except ValueError:
        pass

# --- the words filter
strict = search.clean({"text": "iPhone Air case", "strict": True, "exclude": "defect, 17 pro"})
assert search.matches(strict, listing(1))
assert not search.matches(strict, listing(1, "Air Pods 1"))
assert not search.matches(strict, listing(1, "iPhone Air case DEFECT"))

# --- what counts as new
w = {"seen": None, "more": True}
assert watcher.fresh_items(w, [listing(5)]) == []
w["seen"] = [30, 20, 10]
assert ids(watcher.fresh_items(w, [listing(n) for n in (50, 40, 30, 10, 9, 8)])) == [40, 50]   # 20 sold, 9 and 8 slid in
assert ids(watcher.fresh_items(w, [listing(n) for n in (70, 60)])) == [60, 70]
w["more"] = False
assert ids(watcher.fresh_items(w, [listing(n) for n in (50, 30, 9)])) == [9, 50]

# --- Telegram: text only when it refuses the picture, and the bot token stays out of the log
calls = []


class Answer:
    def __init__(self, status): self.status_code, self.text = status, "wrong type of the web page content"
    def json(self): return {"description": self.text}


def post(url, json, timeout):
    calls.append((url.split("/")[-1], json))
    if "offline" in json.get("text", ""):
        raise notify.requests.ConnectionError(f"Max retries exceeded with url: {url}")
    return Answer(400 if "photo" in json else 200)


notify.config.TELEGRAM_BOT_TOKEN, notify.config.TELEGRAM_CHAT_ID = "BOT-TOKEN", "1"
notify.requests.post = post
notify.watch_found("R&B", {**listing(1, "a <b> c"), "country": "NL"})
assert [c[0] for c in calls] == ["sendPhoto", "sendMessage"]
assert calls[1][1]["text"] == ('🔎 <b>R&amp;B</b>\n<a href="https://www.vinted.nl/items/1">a &lt;b&gt; c</a>\n'
                               "€5.00 (€5.95 incl. fee)\nHeel goed · NL")
assert "BOT-TOKEN" not in notify.send("offline") and "***" in notify.send("offline")

# --- a watch from start to finish
sent, page = [], {"items": [], "pages": 2}
search.search = lambda spec: page
notify.configured = lambda: True
notify._emit = lambda text, photo=None: sent.append(text)
watcher.time.sleep = lambda s: None
country = {3: "NL", 4: "FR"}


def lookup(seller):
    if seller not in country:
        raise search.Blocked("403")
    return country[seller]


search.seller_country = lookup
wid = watcher.add({"text": "case", "countries": "nl"})


def run():
    watcher._paused_until = 0.0
    with watcher._lock:
        data = watcher._load()
        data["watches"][0]["checked_at"] = None
        watcher.store._atomic_write(watcher.config.WATCHES_PATH, data)
    watcher._round()
    return ids(watcher.overview()["finds"])


page["items"] = [listing(2), listing(1)]
assert run() == [] and not sent                                   # the baseline is silent
page["items"] = [listing(5), listing(4), listing(3, "<b>&\x01"), listing(1, promoted=True), listing(2)]
assert run() == [3] and watcher._paused_until and "403" in watcher.overview()["watches"][0]["error"]
assert "&lt;b&gt;&amp;" in sent[0] and "refuses" in sent[-1]      # 5 could not be checked...
country[5] = "NL"
assert run() == [5, 3]                                            # ...so it was kept for later
assert run() == [5, 3] and len(sent) == 3
feed = ET.fromstring(watcher.rss("http://nas/"))
assert [i.findtext("link") for i in feed.iter("item")] == [f"https://www.vinted.nl/items/{n}" for n in (5, 3)]

watcher.change(wid, {"enabled": False})
page["items"] = [listing(6)]
assert run() == [5, 3]                                            # paused
assert watcher.change("nope", {"enabled": True}) is False
assert watcher.remove(wid) and watcher.overview()["finds"] == []

# --- a quiet watch keeps what it finds for an assistant: not sent, not on the tab, not in the feed
sent.clear()
qid = watcher.add({"text": "case"}, quiet=True)
page["items"] = [listing(7)]
assert run() == []                                                # the baseline
page["items"] = [listing(9), listing(8), listing(7)]
assert run() == [] and not sent and ids(watcher.finds(qid)) == [9, 8] and ids(watcher.finds()) == [9, 8]
assert watcher.finds(qid, since=watcher.time.time() + 60) == [] and watcher.overview()["watches"][0]["quiet"]
assert not list(ET.fromstring(watcher.rss("http://nas/")).iter("item"))
watcher.change(qid, {"quiet": False})                             # no new baseline: 10 is still news, and now sent
page["items"] = [listing(10), listing(9), listing(8), listing(7)]
assert run() == [10, 9, 8] and len(sent) == 1
watcher.FINDS_MAX = 1                                             # kept per watch, not in total
assert [f["id"] for f in watcher._trim([{"watch_id": "a", "id": 1}, {"watch_id": "b", "id": 2},
                                         {"watch_id": "a", "id": 3}])] == [1, 2]
print("PASS")
