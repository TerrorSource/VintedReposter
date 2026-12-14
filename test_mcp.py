"""Self-check for the MCP endpoint, without touching Vinted: python test_mcp.py"""
import json
import os
import tempfile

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
