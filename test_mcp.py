"""Self-check for the MCP endpoint, without touching Vinted: python test_mcp.py"""
import base64
import io
import json
import os
import tempfile
import time

folder = tempfile.mkdtemp()
os.environ.update(STATE_PATH=f"{folder}/state.json", TOKEN_PATH=f"{folder}/token.json", BACKUP_DIR=f"{folder}/b",
                  SETTINGS_PATH=f"{folder}/settings.json", HISTORY_PATH=f"{folder}/h.json",
                  WATCHES_PATH=f"{folder}/watches.json", WEB_USER="me", WEB_PASSWORD="a-real-one")

import app                          # noqa: E402  (config reads the environment on import)
import mcp_server                   # noqa: E402
import search                       # noqa: E402

web = app.app.test_client()
path = f"/mcp/{app._mcp_key}"


def rpc(method, params=None, to=None, **more):
    return web.post(to or path, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params, **more})


def call(tool, **args):
    result = rpc("tools/call", {"name": tool, "arguments": args}).json["result"]
    text = result["content"][0]["text"]
    return text if result["isError"] else json.loads(text)


# --- who gets in
assert rpc("ping", to="/mcp/wrong").status_code == 404 and rpc("ping", to="/mcp/é").status_code == 404
assert web.get("/api/mcp").status_code == 401                          # the address itself needs the login
assert web.get(path).status_code == 405                                # not a redirect to the login page
assert rpc("ping").json == {"jsonrpc": "2.0", "id": 1, "result": {}}

# --- the protocol
hello = rpc("initialize", {"protocolVersion": "2025-06-18"}).json["result"]
assert hello["protocolVersion"] == "2025-06-18" and "tools" in hello["capabilities"]
assert rpc("initialize", {"protocolVersion": "1999"}).json["result"]["protocolVersion"] == mcp_server.VERSIONS[0]
note = web.post(path, json={"jsonrpc": "2.0", "method": "notifications/initialized"})
assert note.status_code == 202 and not note.data
assert rpc("nope").json["error"]["code"] == -32601
assert rpc("tools/call", {"name": "nope"}).json["error"]["code"] == -32602
assert web.post(path, data="x").json["error"]["code"] == -32600
assert web.post(path, json=[1]).json["error"]["code"] == -32600
assert {t["name"] for t in rpc("tools/list").json["result"]["tools"]} == set(mcp_server.TOOLS) and \
    not any("run" in t for t in rpc("tools/list").json["result"]["tools"])

# --- the tools
asked = {}


def fake(spec, **options):
    asked.update(spec=spec, **options)
    hit = {"id": 7, "title": "iPhone Air case", "label": "", "price": 5.0, "total": 5.95, "detail": "Heel goed",
           "seller": "a", "seller_id": 1, "url": "https://www.vinted.nl/items/7", "thumb": "x", "photo": "x"}
    return {"items": [hit, {**hit, "id": 8, "title": "AirPods"}], "total": 2, "pages": 1}


search.search = fake
search.categories = lambda: [{"id": 3667, "title": "Elektronica › Mobiele telefoonhoesjes"}]
found = call("search_vinted", text="iphone air", every_word=True, conditions=["Heel goed"], category_ids=[3667], price_to=20)
assert [x["id"] for x in found["listings"]] == [7] and "thumb" not in found["listings"][0]
assert {k: [p["id"] for p in v] for k, v in asked["spec"]["filters"].items()} == {"catalog": [3667], "status": [2]}
assert "not one of" in call("search_vinted", text="x", conditions=["Perfect"])
assert "Enter something" in call("search_vinted") and "pick one of" in call("search_vinted", text="x", order="up")
assert "KeyError" in call("get_listing") and call("find_filters", kind="category", text="hoesjes")[0]["id"] == 3667

new = call("add_watch", text="iphone air", category_ids=[3667], countries=["nl"])
assert new["search"] == "iphone air · Mobiele telefoonhoesjes"
assert call("change_watch", id=new["id"], action="pause") == {"ok": True}
watch, = call("list_watches")["watches"]
assert watch["on"] is False and watch["only_from"] == ["NL"]
assert call("change_watch", id=new["id"], action="delete") == {"ok": True} and not call("list_watches")["watches"]
assert "no watch" in call("change_watch", id="w1", action="resume")

# --- photos, from a stand-in for Vinted's photo server
import pictures                     # noqa: E402
from PIL import Image               # noqa: E402

real_fetch, fetched = pictures._fetch, []
assert real_fetch("https://evil.example/a.jpg") is None and real_fetch("http://images1.vinted.net/a.jpg") is None
pictures._fetch = lambda url: fetched.append(url) or (None if url == "gone" else Image.new("RGB", (60, 80), "red"))


def full(tool, **args):
    return rpc("tools/call", {"name": tool, "arguments": args}).json["result"]


shown = full("search_vinted", text="iphone", photos=True)
answer, sheet = json.loads(shown["content"][0]["text"]), shown["content"][1]
assert [x["n"] for x in answer["listings"]] == [1, 2] and fetched == ["x", "x"] and len(shown["content"]) == 2
assert sheet["type"] == "image" and sheet["mimeType"] == "image/jpeg"
assert Image.open(io.BytesIO(base64.b64decode(sheet["data"]))).size == (2 * pictures.TILE[0], pictures.TILE[1])
assert len(full("search_vinted", text="iphone")["content"]) == 1          # no photos unless asked
assert len(pictures.sheets(["x"] * 30)) == 2                               # 24 to a sheet



class Page:                             # a listing page, cut down to what listing() reads
    def __init__(self, main):
        data = '{"photos":[{"url":"a"},{"url":"b"}],"similar":[{"photos":[{"url":"other"}]}]}'
        self.text = (f'<script type="application/ld+json">{{"@type":"Product","image":"{main}"}}</script>'
                     f"<script>self.__next_f.push([1,{json.dumps(data)}])</script>")


search._get = lambda url, params=None: Page("a")
assert search.listing(1)["photos"] == ["a", "b"]
search._get = lambda url, params=None: Page("z")
assert search.listing(1)["photos"] == ["z"]                                # never another listing's photos

search.listing = lambda i: {"id": i, "title": "t", "photo": "a", "photos": ["a", "gone", "c", "d"]}
fetched.clear()
got = full("get_listing", id=5)
about = json.loads(got["content"][0]["text"])
assert about["photo_count"] == 4 and about["photos_shown"] == 2 and "photos" not in about
assert sorted(fetched) == ["a", "c", "gone"] and len(got["content"]) == 3          # three asked for, one could not be had
assert len(full("get_listing", id=5, photos=0)["content"]) == 1
assert full("get_listing", id=5, photos="many")["isError"]

# --- a quiet watch, read back by the hour and with photos
import watcher                      # noqa: E402

quiet = call("add_watch", text="parfum", quiet=True)
with watcher._lock:
    data = watcher._load()
    one = {"title": "Le Male", "price": 60.0, "total": 63.7, "detail": "", "seller": "s", "url": "u", "thumb": "x",
           "watch_id": quiet["id"], "watch": "parfum"}
    data["finds"] = [{**one, "id": 9, "found_at": int(time.time())}, {**one, "id": 8, "found_at": int(time.time()) - 3 * 86400}]
    watcher.store._atomic_write(watcher.config.WATCHES_PATH, data)
got = full("list_watches", watch=quiet["id"], hours=24, photos=True)
about = json.loads(got["content"][0]["text"])
assert [f["id"] for f in about["found"]] == [9] and about["found"][0]["n"] == 1 and len(got["content"]) == 2
assert about["watches"][0]["quiet"] is True and len(call("list_watches", watch=quiet["id"])["found"]) == 2
with watcher._lock:
    data = watcher._load()
    data["finds"] = [{**one, "id": i, "found_at": int(time.time())} for i in range(100)]
    watcher.store._atomic_write(watcher.config.WATCHES_PATH, data)
got = full("list_watches", watch=quiet["id"], photos=True)
about = json.loads(got["content"][0]["text"])
assert len(about["found"]) == 96 and about["left_out"].startswith("4 older") and len(got["content"]) == 1 + 4
assert len(call("list_watches", watch=quiet["id"])["found"]) == 100        # the limit is about photos
assert "no watch" in call("list_watches", watch="w0") and "pick pause" in call("change_watch", id=quiet["id"], action="x")
assert call("change_watch", id=quiet["id"], action="unmute") == {"ok": True} and not call("list_watches")["watches"][0]["quiet"]
assert call("change_watch", id=quiet["id"], action="delete") == {"ok": True}

# --- every tab is a page: it survives a reload and a login, and nothing else is one
visitor = app.app.test_client()
assert visitor.get("/watches").headers["Location"] == "/login"
back = visitor.post("/login", data={"username": "me", "password": "a-real-one"})
assert back.headers["Location"] == "/watches"
for tab in ("", "drafts", "search", "watches", "backups", "history", "settings", "log"):
    page = visitor.get(f"/{tab}")
    assert page.status_code == 200 and f'<a href="/{tab}"' in page.text, tab
assert visitor.get("/nope").status_code == 404

# --- a new address ends the old one
login = {"headers": {"X-Requested-With": "vinted-reposter"}, "auth": ("me", "a-real-one")}
assert web.post("/api/mcp", auth=login["auth"]).status_code == 403     # no cross-site renewals
renewed = web.post("/api/mcp", **login).json["path"]
assert renewed != path and rpc("ping").status_code == 404 and rpc("ping", to=renewed).status_code == 200
assert open(f"{folder}/.mcp_key").read() == renewed.split("/")[-1]
assert "Mosterdgeel" in web.get("/", auth=login["auth"]).text          # the page gets its lists from search.py
print("PASS")
