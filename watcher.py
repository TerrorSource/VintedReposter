"""
Watches: saved searches that are repeated every few minutes. What is new goes to
the Watches tab, to Telegram if a bot is configured, and into an RSS feed. A
quiet watch only keeps what it finds, for an assistant to read over MCP.

Read-only towards Vinted and without your account (see search.py), so it also
runs in dry run.
"""
import html
import json
import os
import threading
import time
import xml.etree.ElementTree as ET
from email.utils import formatdate

import config
import notify
import search
import store
import vinted_api as api
from store import log

TICK = 15
PAUSE_WHEN_REFUSED = 3600    # the reposter needs this IP address too: back off for real
SEEN_MAX = 2000              # item ids remembered per watch
FINDS_MAX = 500              # kept per watch
MESSAGES_MAX = 10            # per watch per check; the rest is in the Watches tab

_lock = threading.RLock()
_paused_until = 0.0


# ---- storage -------------------------------------------------------------

def _load():
    if not os.path.exists(config.WATCHES_PATH):
        return {"watches": [], "finds": []}
    try:
        with open(config.WATCHES_PATH) as f:
            return json.load(f)
    except json.JSONDecodeError as e:
        os.replace(config.WATCHES_PATH, config.WATCHES_PATH + ".broken")
        log(f"WARN: {config.WATCHES_PATH} unreadable ({e}); kept as .broken, starting a new one.")
        return {"watches": [], "finds": []}


def _find(data, watch_id):
    return next((w for w in data["watches"] if w["id"] == watch_id), None)


def add(raw, quiet=False):
    """A quiet watch only keeps what it finds, for an assistant to read: no Telegram, RSS or Watches tab."""
    spec = search.clean(raw)
    with _lock:
        data = _load()
        watch = {"id": f"w{int(time.time() * 1000)}", "spec": spec, "enabled": True, "quiet": bool(quiet),
                 "seen": None, "more": False, "checked_at": None, "error": None}
        data["watches"].append(watch)
        store._atomic_write(config.WATCHES_PATH, data)
    log(f"Watch '{search.title(spec)}' added.")
    return watch["id"]


def change(watch_id, changes):
    """
    A different search or on/off starts again from what is listed now. Quiet or
    not only changes where finds go, so that carries on where it was.
    """
    spec = search.clean(changes["spec"]) if "spec" in changes else None
    with _lock:
        data = _load()
        watch = _find(data, watch_id)
        if not watch:
            return False
        if spec:
            watch["spec"] = spec
        if "enabled" in changes:
            watch["enabled"] = bool(changes["enabled"])
        if "quiet" in changes:
            watch["quiet"] = bool(changes["quiet"])
        if spec or "enabled" in changes:
            watch.update(seen=None, checked_at=None, error=None)
        store._atomic_write(config.WATCHES_PATH, data)
    return True


def remove(watch_id):
    with _lock:
        data = _load()
        if not _find(data, watch_id):
            return False
        data["watches"] = [w for w in data["watches"] if w["id"] != watch_id]
        data["finds"] = [f for f in data["finds"] if f["watch_id"] != watch_id]
        store._atomic_write(config.WATCHES_PATH, data)
    return True


def _quiet(data):
    return {w["id"] for w in data["watches"] if w.get("quiet")}


def _trim(finds):
    """Newest first, at most FINDS_MAX of each watch: a busy one does not push the others out."""
    count = {}
    for f in finds:
        count[f["watch_id"]] = count.get(f["watch_id"], 0) + 1
        f["_keep"] = count[f["watch_id"]] <= FINDS_MAX
    return [{k: v for k, v in f.items() if k != "_keep"} for f in finds if f["_keep"]]


def overview():
    """For the Watches tab, so without what quiet watches found."""
    with _lock:
        data = _load()
    quiet = _quiet(data)
    watches = [{**{k: w[k] for k in ("id", "spec", "enabled", "checked_at", "error")},
                "quiet": bool(w.get("quiet")), "title": search.title(w["spec"])} for w in data["watches"]]
    return {"watches": watches, "finds": [f for f in data["finds"] if f["watch_id"] not in quiet],
            "interval": config.WATCH_INTERVAL,
            "paused_until": _paused_until if _paused_until > time.time() else None,
            "telegram": notify.configured()}


def finds(watch_id=None, since=0):
    """Everything kept, quiet watches included, newest first."""
    with _lock:
        data = _load()
    return [f for f in data["finds"] if (not watch_id or f["watch_id"] == watch_id) and f["found_at"] >= since]


# ---- checking ------------------------------------------------------------

def fresh_items(watch, items):
    """
    What was listed since the last check, oldest first.

    The list is newest first, so a new listing stands above one we know. An
    unseen one below all of those is old: it slid onto the page because something
    above it sold. Only if there was no second page last time had we seen
    everything there was, and then every unseen one counts -- a price that
    dropped into range, for example.
    """
    if watch["seen"] is None:
        return []                    # first look: this is what "new" is measured against
    seen = set(watch["seen"])
    lowest = max((n for n, it in enumerate(items) if it["id"] in seen), default=len(items))
    return [it for n, it in enumerate(items)
            if it["id"] not in seen and (n < lowest or not watch["more"])][::-1]


def check(watch):
    spec, name = watch["spec"], search.title(watch["spec"])
    page = search.search(spec)
    # Promoted listings are not in date order: only one newer than all we know counts.
    newest = max(watch["seen"] or [0])
    items = [it for it in page["items"] if not it["promoted"] or it["id"] > newest]
    fresh = fresh_items(watch, items)
    found, handled, trouble = [], 0, None
    for it in fresh:
        try:
            wanted = search.matches(spec, it)
            if wanted and spec["countries"]:
                it["country"] = search.seller_country(it["seller_id"])
                wanted = it["country"] in spec["countries"]
        except api.VintedError as e:
            trouble = e              # this one and the rest stay unseen: next check's work
            break
        handled += 1
        if wanted:
            found.append({**it, "watch_id": watch["id"], "watch": name, "found_at": int(time.time())})

    postponed = {it["id"] for it in fresh[handled:]}
    seen = [it["id"] for it in items if it["id"] not in postponed] + (watch["seen"] or [])
    with _lock:
        data = _load()
        stored = _find(data, watch["id"])
        if not stored or stored["spec"] != spec or not stored["enabled"]:
            return                   # deleted, edited or paused while we were searching
        stored.update(seen=list(dict.fromkeys(seen))[:SEEN_MAX], more=page["pages"] > 1,
                      checked_at=int(time.time()), error=None)
        data["finds"] = _trim(found[::-1] + data["finds"])
        store._atomic_write(config.WATCHES_PATH, data)

    if found:
        log(f"Watch '{name}': {len(found)} new.")
    if notify.configured() and not watch.get("quiet"):
        for it in found[-MESSAGES_MAX:]:
            notify.watch_found(name, it)
            time.sleep(1)            # Telegram's own limit per chat
        if len(found) > MESSAGES_MAX:
            notify.watch_more(name, len(found) - MESSAGES_MAX)
    if trouble:
        raise trouble


def _round():
    global _paused_until
    if time.time() < _paused_until:
        return
    with _lock:
        watches = _load()["watches"]
    for watch in watches:
        if not watch["enabled"] or \
                time.time() - (watch["checked_at"] or 0) < config.WATCH_INTERVAL * 60:
            continue
        try:
            check(watch)
            _paused_until = 0.0
        except api.VintedError as e:
            log(f"Watch '{search.title(watch['spec'])}' failed: {e}")
            with _lock:
                data = _load()
                stored = _find(data, watch["id"])
                if stored:
                    stored.update(error=str(e)[:300], checked_at=int(time.time()))
                    store._atomic_write(config.WATCHES_PATH, data)
            if isinstance(e, search.Blocked):
                if not _paused_until:            # say it once, not every hour
                    notify.watcher_refused(str(e))
                _paused_until = time.time() + PAUSE_WHEN_REFUSED
                log("Vinted refuses the searches; all watches pause for an hour.")
                return


def _loop():
    while True:
        try:
            _round()
        except Exception as e:
            log(f"Watcher error: {e}")
        time.sleep(TICK)


def start():
    threading.Thread(target=_loop, daemon=True, name="vinted-watcher").start()


# ---- rss -----------------------------------------------------------------

def _xml_text(text):
    """XML has no way to write most control characters, and a title may hold one."""
    return "".join(c for c in str(text) if c.isprintable())


def rss(home):
    with _lock:
        data = _load()
    quiet = _quiet(data)
    kept = [f for f in data["finds"] if f["watch_id"] not in quiet]
    root = ET.Element("rss", version="2.0")
    channel = ET.SubElement(root, "channel")
    ET.SubElement(channel, "title").text = "Vinted watches"
    ET.SubElement(channel, "link").text = home
    ET.SubElement(channel, "description").text = "New listings found by your watches"
    for f in kept:
        item = ET.SubElement(channel, "item")
        ET.SubElement(item, "title").text = _xml_text(f"€{f['price'] or 0:.2f} · {f['title']}")
        ET.SubElement(item, "link").text = f["url"]
        ET.SubElement(item, "guid", isPermaLink="false").text = f"{f['watch_id']}-{f['id']}"
        ET.SubElement(item, "pubDate").text = formatdate(f["found_at"])
        ET.SubElement(item, "category").text = _xml_text(f["watch"])
        ET.SubElement(item, "description").text = _xml_text(
            f'<img src="{html.escape(f["photo"] or "")}"><br>{html.escape(f["detail"])}')
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)
