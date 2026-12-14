#!/usr/bin/env python3
"""
Web UI + JSON API for the Vinted reposter.

Start this (it is the container's default command) and open http://host:8080.
The scheduler only runs when AUTO_REPOST=true; otherwise everything is manual.
"""
import datetime
import hmac
import io
import os
import secrets
import threading
import time
import zipfile

from flask import (Flask, Response, jsonify, redirect, render_template, request,
                   send_file, session)

import auth
import config
import mcp_server
import notify
import search
import settings
import store
import vinted_api as api
import watcher
import worker
from store import log

UPSTREAM_ERRORS = (api.VintedError, auth.AuthError)

app = Flask(__name__)

_cache = {"data": None, "ts": 0}
CACHE_TTL = 120


def _invalidate_cache():
    _cache.update(data=None, ts=0)


worker.on_wardrobe_changed = _invalidate_cache


# ---- auth ----------------------------------------------------------------
#
# The login is a page of our own with a session cookie, not the browser's
# basic-auth popup: a password manager can fill and save a form, never a popup.
# Basic auth is still accepted on every request for curl and scripts.

MUTATING = {"POST", "PUT", "PATCH", "DELETE"}
SESSION_DAYS = 30


def _stored_key(name, renew=False):
    """
    A random key, kept next to state.json so it survives a container restart.
    If that folder is not writable it simply lasts until the next restart.
    """
    path = os.path.join(os.path.dirname(config.STATE_PATH) or ".", name)
    try:
        with open(path) as f:
            key = f.read().strip()
        if len(key) >= 32 and not renew:
            return key
    except OSError:
        pass
    key = secrets.token_hex(32)
    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "w") as f:
            f.write(key)
        os.chmod(path, 0o600)
    except OSError as e:
        log(f"WARN: cannot store a key at {path} ({e}); it will not survive a restart.")
    return key


app.secret_key = _stored_key(".web_secret")      # signs the session cookie
_mcp_key = _stored_key(".mcp_key")               # the secret part of the MCP address
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    PERMANENT_SESSION_LIFETIME=datetime.timedelta(days=SESSION_DAYS),
    MAX_CONTENT_LENGTH=100 * 1024 * 1024,     # one batch of phone photos for a draft
)


# The passwords the README and docker-compose.yml show as examples. Anyone who
# has read either knows them, so they are not accepted as a login at all.
PLACEHOLDER_PASSWORDS = {"password", "change_me", "changeme", "change-me"}
PLACEHOLDER_MESSAGE = (
    "WEB_PASSWORD is still the example value from the README. This page can delete "
    "your listings, so that password is not accepted. Set a password of your own in "
    "docker-compose and redeploy the container.")


def password_is_placeholder():
    return config.WEB_PASSWORD.strip().lower() in PLACEHOLDER_PASSWORDS


def _credentials_ok(username, password):
    if not config.WEB_PASSWORD:
        return True
    if password_is_placeholder():
        return False
    user_ok = not config.WEB_USER or hmac.compare_digest(username or "", config.WEB_USER)
    return user_ok and hmac.compare_digest(password or "", config.WEB_PASSWORD)


def logged_in():
    if not config.WEB_PASSWORD:
        return True
    if password_is_placeholder():
        return False                    # not even with a session from before
    if session.get("user") is not None:
        return True
    basic = request.authorization
    return bool(basic and _credentials_ok(basic.username, basic.password))


@app.before_request
def guard():
    if request.path in ("/api/health", "/login"):   # Docker probes health without a login
        return None
    if request.endpoint in ("rss_feed", "mcp"):      # these check the key in their address
        return None
    if request.method in MUTATING and request.path.startswith("/api/") \
            and request.headers.get("X-Requested-With") != "vinted-reposter":
        # A browser attaches the session cookie to any cross-site POST a page
        # tricks it into. A custom header it will not attach on its own, and a
        # page that tries is stopped by the CORS preflight instead.
        return jsonify({"error": "missing X-Requested-With: vinted-reposter"}), 403
    if logged_in():
        return None
    if request.path.startswith("/api/"):
        # no WWW-Authenticate header on purpose: that is what makes the popup
        return jsonify({"error": "login required"}), 401
    if request.endpoint == "index":
        session["next"] = request.path               # come back here after logging in
    return redirect("/login")


@app.route("/login", methods=["GET", "POST"])
def login():
    if password_is_placeholder():
        return render_template("login.html", locked=PLACEHOLDER_MESSAGE), 403
    if not config.WEB_PASSWORD or session.get("user") is not None:
        return redirect("/")
    error = None
    if request.method == "POST":
        username = (request.form.get("username") or "").strip()
        if _credentials_ok(username, request.form.get("password")):
            target = session.get("next", "/")
            session.clear()
            session["user"] = username or "-"
            session.permanent = True
            log(f"Web login from {request.remote_addr}.")
            return redirect(target)
        time.sleep(1)                       # takes the speed out of guessing
        log(f"Failed web login from {request.remote_addr}.")
        error = "Wrong username or password."
    return render_template("login.html", error=error, user_required=bool(config.WEB_USER)), \
        (401 if error else 200)


@app.post("/logout")
def logout():
    session.clear()
    return redirect("/login")


# ---- pages ---------------------------------------------------------------

@app.get("/")
@app.get("/<any(drafts, search, watches, backups, history, settings, log):tab>")
def index(tab=None):
    """Every tab has its own address; the page itself looks at which one it is on."""
    return render_template("index.html", can_logout=bool(config.WEB_PASSWORD),
                           colours=search.COLOURS, conditions=search.CONDITIONS)


# ---- status --------------------------------------------------------------

@app.get("/api/status")
def api_status():
    return jsonify({
        "dry_run": config.DRY_RUN,
        "auto_repost": config.AUTO_REPOST,
        "locale": config.LOCALE,
        "max_per_day": config.MAX_REPOSTS_PER_DAY,
        "reposts_today": store.reposts_today(),
        "min_age_days": config.MIN_ITEM_AGE_DAYS,
        "active_hours": config.ACTIVE_HOURS,
        "within_active_hours": worker.within_active_hours(),
        "backup_before_repost": config.BACKUP_BEFORE_REPOST,
        "manual_delay": (f"{config.MANUAL_DELAY_MIN_SECONDS}-{config.MANUAL_DELAY_MAX_SECONDS}s"
                         if config.MANUAL_DELAY_MAX_SECONDS else None),
        "notify_on": config.NOTIFY_ON,
        "token": worker.token_info(),
    })


@app.get("/api/health")
def api_health():
    """For Docker's HEALTHCHECK: no login, just whether the threads are alive."""
    names = {t.name for t in threading.enumerate()}
    alive = {"vinted-worker", "vinted-scheduler", "vinted-watcher"} <= names
    return jsonify({"ok": alive}), (200 if alive else 503)


@app.get("/api/log")
def api_log():
    return jsonify({"lines": store.log_tail(int(request.args.get("n", 200)))})


@app.get("/api/jobs")
def api_jobs():
    return jsonify({"jobs": worker.jobs()})


# ---- wardrobe ------------------------------------------------------------

@app.get("/api/items")
def api_items():
    fresh = request.args.get("refresh") == "1"
    if not fresh and _cache["data"] and time.time() - _cache["ts"] < CACHE_TTL:
        data = _cache["data"]
        # backup badges and ages can have changed since the wardrobe was fetched
        worker.decorate(data["items"])
        return jsonify({**data, "cached_at": _cache["ts"]})
    try:
        data = worker.wardrobe()
    except UPSTREAM_ERRORS as e:
        return jsonify({"error": str(e)}), 502
    _cache.update(data=data, ts=time.time())
    return jsonify({**data, "cached_at": _cache["ts"]})


@app.post("/api/items/<int:item_id>/backup")
def api_backup(item_id):
    return jsonify(worker.enqueue("backup", item_id, request.json.get("title") if request.is_json else None))


@app.post("/api/items/<int:item_id>/repost")
def api_repost(item_id):
    body = request.get_json(silent=True) or {}
    price = body.get("price")
    if price not in (None, ""):
        try:
            price = round(float(price), 2)
        except (TypeError, ValueError):
            return jsonify({"error": f"'{price}' is not a price"}), 400
        if price <= 0:
            return jsonify({"error": "a price has to be above zero"}), 400
    else:
        price = None
    return jsonify(worker.enqueue("repost", item_id, body.get("title"), price=price))


@app.post("/api/items/<int:item_id>/exclude")
def api_exclude(item_id):
    """Add or remove this item from the scheduler's blacklist."""
    wanted = bool((request.get_json(silent=True) or {}).get("excluded", True))
    ids = set(config.EXCLUDE_ITEM_IDS)
    ids.add(item_id) if wanted else ids.discard(item_id)
    settings.update({"EXCLUDE_ITEM_IDS": sorted(ids)})
    return jsonify({"excluded": wanted, "count": len(ids)})


# ---- history ---------------------------------------------------------------

@app.get("/api/history")
def api_history():
    return jsonify({"reposts": store.repost_chain(),
                    "today": store.reposts_today(),
                    "locale": config.LOCALE})


# ---- settings ------------------------------------------------------------

@app.get("/api/settings")
def api_settings():
    return jsonify(settings.as_dict())


@app.post("/api/settings")
def api_save_settings():
    try:
        changed = settings.update(request.get_json(silent=True) or {})
    except settings.SettingsError as e:
        return jsonify({"error": str(e)}), 400
    _cache.update(data=None, ts=0)                 # locale or user id may have moved
    return jsonify({"changed": changed})


@app.post("/api/settings/test-notification")
def api_test_notification():
    problem = notify.send("🔔 <b>Vinted reposter</b>\nTest message — notifications work.")
    if problem:
        return jsonify({"error": problem}), 400
    return jsonify({"ok": True})


@app.post("/api/settings/reset")
def api_reset_settings():
    settings.reset()
    _cache.update(data=None, ts=0)
    return jsonify({"ok": True})


# ---- credentials ---------------------------------------------------------

@app.get("/api/credentials")
def api_credentials():
    """Whether each credential is stored -- never the values themselves."""
    return jsonify({"credentials": auth.credentials_status(),
                    "self_refresh": config.SELF_REFRESH,
                    "state_path": config.STATE_PATH})


@app.post("/api/credentials")
def api_save_credentials():
    body = request.get_json(silent=True) or {}
    changed = auth.update_credentials(body)
    if not changed:
        return jsonify({"changed": [], "message": "Nothing to save."})
    result = {"changed": changed}
    if body.get("refresh"):
        try:
            token = auth.refresh_now()
            result["refreshed"] = True
            result["expires_in"] = int(token["expires_at"] - time.time())
        except Exception as e:
            return jsonify({**result, "refreshed": False, "error": str(e)}), 502
    return jsonify(result)


@app.post("/api/credentials/refresh")
def api_refresh_token():
    try:
        token = auth.refresh_now()
    except Exception as e:
        return jsonify({"error": str(e)}), 502
    _cache.update(data=None, ts=0)            # a new token may see a new wardrobe
    return jsonify({"ok": True, "expires_in": int(token["expires_at"] - time.time())})


@app.post("/api/backup-all")
def api_backup_all():
    try:
        data = _cache["data"] or worker.wardrobe()
    except UPSTREAM_ERRORS as e:
        return jsonify({"error": str(e)}), 502
    # sold listings are archived too, just partially -- that is what a backup is for
    queued = [worker.enqueue("backup", it["id"], it["title"]) for it in data["items"]]
    partial = sum(1 for it in data["items"] if not it.get("can_edit", True))
    log(f"Queued {len(queued)} backup job(s), {partial} of them partial (sold/closed).")
    return jsonify({"queued": len(queued), "partial": partial})


# ---- backups -------------------------------------------------------------

@app.get("/api/backups")
def api_backups():
    return jsonify({"backups": store.list_backups()})


@app.get("/api/backups/<int:item_id>/photo/<int:n>")
def api_backup_photo(item_id, n):
    paths = store.backup_photos(item_id)
    if n < 1 or n > len(paths):
        return jsonify({"error": "no such photo"}), 404
    return send_file(paths[n - 1])


@app.get("/api/backups/<int:item_id>/download")
def api_backup_download(item_id):
    detail = store.load_backup(item_id)
    if not detail:
        return jsonify({"error": "no backup"}), 404
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.write(os.path.join(config.BACKUP_DIR, str(item_id), "item.json"),
                f"{item_id}/item.json")
        for p in store.backup_photos(item_id):
            z.write(p, f"{item_id}/photos/{os.path.basename(p)}")
    buf.seek(0)
    return send_file(buf, mimetype="application/zip", as_attachment=True,
                     download_name=f"vinted-{item_id}.zip")


@app.post("/api/backups/<int:item_id>/restore")
def api_restore(item_id):
    return jsonify(worker.enqueue("restore", item_id))


@app.delete("/api/backups/<int:item_id>")
def api_backup_delete(item_id):
    """Removes the local archive only; the listing on Vinted is untouched."""
    try:
        removed = store.delete_backup(item_id)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    if not removed:
        return jsonify({"error": "no such backup"}), 404
    return jsonify({"ok": True})


# ---- drafts --------------------------------------------------------------

def _draft(draft_id):
    try:
        return store.load_draft(draft_id)
    except ValueError:
        return None


@app.get("/api/drafts")
def api_drafts():
    sources = [{"item_id": m["item_id"], "title": m.get("title"), "price": m.get("price")}
               for m in store.list_backups() if store.has_full_backup(m["item_id"])]
    return jsonify({"drafts": store.list_drafts(), "sources": sources})


@app.post("/api/drafts")
def api_draft_create():
    try:
        source = int((request.get_json(silent=True) or {}).get("source"))
        return jsonify(store.create_draft(source))
    except (TypeError, ValueError) as e:
        return jsonify({"error": str(e) or "pick a backup to start from"}), 400


@app.patch("/api/drafts/<draft_id>")
def api_draft_update(draft_id):
    if not _draft(draft_id):
        return jsonify({"error": "no such draft"}), 404
    try:
        return jsonify(store.update_draft(draft_id, request.get_json(silent=True) or {}))
    except ValueError as e:
        return jsonify({"error": str(e)}), 400


_package_sizes = {}      # catalog id -> (fetched at, sizes); they rarely change


@app.get("/api/drafts/<draft_id>/package_sizes")
def api_draft_package_sizes(draft_id):
    """The shipping sizes Vinted offers for the draft's category, for the dropdown."""
    draft = _draft(draft_id)
    if not draft:
        return jsonify({"error": "no such draft"}), 404
    catalog_id = draft["item"].get("catalog_id")
    cached = _package_sizes.get(catalog_id)
    if not cached or time.time() - cached[0] > 3600:
        try:
            sizes = worker.get_client().package_sizes(catalog_id)
        except UPSTREAM_ERRORS as e:
            return jsonify({"error": str(e)}), 502
        cached = _package_sizes[catalog_id] = (time.time(), [
            {k: s.get(k) for k in ("id", "title", "name", "description")} for s in sizes])
    return jsonify(cached[1])


@app.get("/api/drafts/<draft_id>/photo/<int:n>")
def api_draft_photo(draft_id, n):
    paths = store.draft_photos(draft_id) if _draft(draft_id) else []
    if n < 1 or n > len(paths):
        return jsonify({"error": "no such photo"}), 404
    return send_file(paths[n - 1])


@app.post("/api/drafts/<draft_id>/photos")
def api_draft_photo_add(draft_id):
    if not _draft(draft_id):
        return jsonify({"error": "no such draft"}), 404
    try:
        for f in request.files.getlist("photos"):
            store.add_draft_photo(draft_id, f.read())
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    return jsonify({"photos": len(store.draft_photos(draft_id))})


@app.delete("/api/drafts/<draft_id>/photo/<int:n>")
def api_draft_photo_delete(draft_id, n):
    if not _draft(draft_id):
        return jsonify({"error": "no such draft"}), 404
    try:
        store.delete_draft_photo(draft_id, n)
    except ValueError as e:
        return jsonify({"error": str(e)}), 404
    return jsonify({"photos": len(store.draft_photos(draft_id))})


@app.post("/api/drafts/<draft_id>/place")
def api_draft_place(draft_id):
    found = _draft(draft_id)
    if not found:
        return jsonify({"error": "no such draft"}), 404
    try:
        worker._ready_draft(draft_id)            # say what is missing now, not after the wait
    except api.VintedError as e:
        return jsonify({"error": str(e)}), 400
    return jsonify(worker.enqueue("draft", draft_id, found["item"].get("title")))


@app.delete("/api/drafts/<draft_id>")
def api_draft_delete(draft_id):
    if not _draft(draft_id):
        return jsonify({"error": "no such draft"}), 404
    store.delete_draft(draft_id)
    return jsonify({"ok": True})


# ---- search and watches --------------------------------------------------

@app.post("/api/search")
def api_search():
    """Reads only. A POST because a search is a nested object, not a query string."""
    body = request.get_json(silent=True) or {}
    try:
        spec = search.clean(body.get("spec"))
        page = min(max(int(body.get("page") or 1), 1), 50)
    except (TypeError, ValueError) as e:
        return jsonify({"error": str(e)}), 400
    order = body.get("order") if body.get("order") in search.ORDERS else search.ORDERS[0]
    try:
        found = search.search(spec, page=page, per_page=48, order=order)
    except api.VintedError as e:
        return jsonify({"error": str(e)}), 502
    items = [it for it in found["items"] if search.matches(spec, it)]
    return jsonify({**found, "items": items, "hidden": len(found["items"]) - len(items)})


@app.post("/api/search/link")
def api_search_link():
    try:
        spec, ignored = search.parse_link((request.get_json(silent=True) or {}).get("link"))
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    return jsonify({"spec": spec, "ignored": ignored})


@app.get("/api/search/suggest")
def api_search_suggest():
    try:
        return jsonify(search.suggest(request.args.get("kind"), request.args.get("q", "")))
    except api.VintedError as e:
        return jsonify({"error": str(e)}), 502


@app.get("/api/watches")
def api_watches():
    return jsonify({**watcher.overview(), "rss": f"/rss/{_feed_key()}"})


@app.post("/api/watches")
def api_watch_add():
    try:
        return jsonify({"id": watcher.add(request.get_json(silent=True))})
    except ValueError as e:
        return jsonify({"error": str(e)}), 400


@app.patch("/api/watches/<watch_id>")
def api_watch_change(watch_id):
    try:
        known = watcher.change(watch_id, request.get_json(silent=True) or {})
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    return (jsonify({"ok": True}), 200) if known else (jsonify({"error": "no such watch"}), 404)


@app.delete("/api/watches/<watch_id>")
def api_watch_delete(watch_id):
    if not watcher.remove(watch_id):
        return jsonify({"error": "no such watch"}), 404
    return jsonify({"ok": True})


def _feed_key():
    """RSS readers cannot log in, so the feed's address is the secret."""
    return hmac.new(app.secret_key.encode(), b"rss", "sha256").hexdigest()[:32]


@app.get("/rss/<key>")
def rss_feed(key):
    if not hmac.compare_digest(key.encode(), _feed_key().encode()):
        return jsonify({"error": "no such feed"}), 404
    return Response(watcher.rss(request.url_root), mimetype="application/rss+xml")


# ---- mcp -----------------------------------------------------------------

@app.route("/api/mcp", methods=["GET", "POST"])
def api_mcp():
    """The address for Claude and ChatGPT; a POST replaces it."""
    global _mcp_key
    if request.method == "POST":
        _mcp_key = _stored_key(".mcp_key", renew=True)
        log("New MCP address made; the old one no longer works.")
    return jsonify({"path": f"/mcp/{_mcp_key}"})


@app.route("/mcp/<key>", methods=["GET", "POST", "DELETE"])
def mcp(key):
    if not hmac.compare_digest(key.encode(), _mcp_key.encode()):
        return jsonify({"error": "no such address"}), 404
    if request.method != "POST":                 # no server-sent stream, no sessions to end
        return Response(status=405, headers={"Allow": "POST"})
    answer = mcp_server.handle(request.get_json(silent=True))
    return jsonify(answer) if answer else Response(status=202)


def main():
    settings.load()
    log(f"Vinted reposter starting. locale={config.LOCALE} dry_run={config.DRY_RUN} "
        f"auto_repost={config.AUTO_REPOST} web={config.WEB_HOST}:{config.WEB_PORT}")
    if config.DRY_RUN:
        log("DRY_RUN is on: nothing will be uploaded, created or deleted.")
    if not config.WEB_PASSWORD:
        log("WARNING: no password set. Anyone who can reach this port can delete "
            "and re-list your items. Set WEB_USER/WEB_PASSWORD in docker-compose.")
    elif password_is_placeholder():
        log(f"ERROR: nobody can log in. {PLACEHOLDER_MESSAGE}")
    os.makedirs(config.BACKUP_DIR, exist_ok=True)
    worker.start()
    watcher.start()
    # A real WSGI server: Flask's built-in one is for development and says so
    # in the log on every start.
    from waitress import serve
    serve(app, host=config.WEB_HOST, port=config.WEB_PORT, threads=8, ident=None)


if __name__ == "__main__":
    main()
