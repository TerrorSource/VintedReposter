# Vinted Reposter

A small web page, running in Docker on your NAS, that shows your Vinted wardrobe
and reposts any listing with one click. Every listing is backed up to disk, photos
included, before anything is touched.

It runs on its own: it keeps your Vinted login alive by itself. If you also use
[Vinted Token Refresher](https://github.com/TerrorSource/VintedTokenRefresher)
for Vinted-Notifications, the two share one login.

## Why

New listings show at the top of Vinted's search results. After a few weeks they
sink and nobody sees them. Reposting puts them back on top, but by hand it means
re-typing everything and re-uploading the photos for every item. This does that
for you.

## What a repost does

Vinted has no repost button, so for each item the tool:

1. reads the listing and **saves a backup** to disk,
2. uploads the photos again and **creates a new listing** with the same content,
3. **deletes the old one**, only once the new one exists. If anything fails
   before that, the old listing is untouched.

The new listing starts with zero likes and views. That is how Vinted works.

## The page

Open `http://<your-nas-ip>:8095`. Eight tabs, each with its own address (`/search`,
`/watches`, …) to bookmark or reload:

- **Listings** — your wardrobe. Per item: *Back up*, *Repost* or *Exclude*. Tick
  several to do them all. Repost asks for the price of the new listing (keep it,
  or take 5/10/20% off) and confirms that the old one will be deleted. A repost
  waits a random 30–90 seconds before it runs (the first of a batch only 1–10),
  so clicks never reach Vinted as a burst.
  Sold items can be reposted too, as long as a full copy was made while they
  were still for sale: handy when you have the same thing twice. The container
  makes that copy by itself, once an hour, for every listing that has none yet.
- **Drafts** — prepare listings now and put them on Vinted later. A draft
  starts as a copy of a backup, so category, brand, size and condition are
  already right. Change the title, description, price, package size, colour and
  photos (JPEG), then press *Place*.
- **Search** — search Vinted by words, price, category, brand, condition and colour, or
  paste a search link from vinted.nl with all its filters. Handy to see what others
  ask for the same thing. Vinted's own search is loose: tick *every word must be in
  the listing*, or name words to hide.
- **Watches** — searches that repeat themselves, and what they found.
  See [Watching for new listings](#watching-for-new-listings).
- **Backups** — download as zip, or *Restore* to recreate a listing from a backup
  (your undo). Backups are cleaned up after 30 days; set it to 0 to keep them.
- **Settings** — every option, applied immediately. Also where your Vinted login
  goes, and where you can switch on Telegram messages for failures or reposts.
- **History** — which listing became which, and when.
- **Log** — what the container is doing.

A banner shows whether you are in dry run or live mode, today's repost count and
how long your login is still valid.

## Getting it working

### 1. Two folders on your NAS

One for the configuration (your Vinted login, settings, history), one for
backups, for example:

```
/share/CACHEDEV1_DATA/Docker/vinted-reposter/config
/share/CACHEDEV1_DATA/Docker/vinted-reposter/backups
```

Only if you also run the Token Refresher: skip the `config` folder and use the
refresher's `state` folder instead. Both containers **must share it**, so they
use one login and never get in each other's way.

### 2. Start the container

In Portainer: *Stacks* → *Add stack* → *Web editor*, paste `docker-compose.yml`
from this repo. The short version, with everything you need to change:

```yaml
version: "3"

services:
  vinted-reposter:
    container_name: vinted-reposter
    image: ghcr.io/terrorsource/vintedreposter:latest
    init: true
    restart: unless-stopped
    network_mode: bridge
    environment:
      - TZ=Europe/Amsterdam
      - PUID=1000                         # run as this user, so the files are yours
      - PGID=1000
      - WEB_USER=username                 # login for the page: change both
      - WEB_PASSWORD=password             # this example value is refused
      - USER_AGENT=Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/141.0.0.0 Safari/537.36
      - DRY_RUN=true                      # only the starting value; Settings takes over
    ports:
      - 8095:8080
    volumes:
      - /share/CACHEDEV1_DATA/Docker/vinted-reposter/config:/state
      - /share/CACHEDEV1_DATA/Docker/vinted-reposter/backups:/data/backups
```

- `WEB_USER` / `WEB_PASSWORD` — the page can delete your listings, so pick
  something real. With the password left at `password`, the page shows a notice
  and lets nobody in.
- `PUID` / `PGID` — the user the container runs as, so the files it writes on
  the NAS belong to you. Leave both out to run as root. If you share the state
  folder with the Token Refresher, give it the same values.
- `USER_AGENT` — the *User Agent* line from `chrome://version` in the browser you
  use for Vinted. Vinted checks that your login is used by the same kind of browser.
- The two folder paths — the ones from step 1.

The full `docker-compose.yml` also lists the starting values for every setting
(daily cap, active hours, and so on). You can change all of those on the page
later, so leaving them out here is fine.

Deploy, open `http://<your-nas-ip>:8095` and log in. It is a normal login
page, so your browser or password manager can remember it.

### 3. Hand over your Vinted login

The container needs a few cookies from your browser. Easiest: install
[Tampermonkey](https://www.tampermonkey.net/) and add `vinted-state.user.js` from
the [Token Refresher repo](https://github.com/TerrorSource/VintedTokenRefresher).
Open the reposter page once in that browser and log in. Then on vinted.nl choose
**Send to reposter…** from the Tampermonkey menu, enter the reposter's address, done.
The script (2.2.0+) then removes the login cookies from your browser, so the browser
cannot revoke the session it handed over; log in again for a separate session of your own.

By hand instead: on vinted.nl press F12 → *Application* → *Cookies*, copy
`refresh_token_web`, `access_token_web`, `datadome`, `v_udt` and `anon_id` into
**Settings** and press **Save & refresh token**. Be quick: `refresh_token_web` is
single use, and if your browser refreshes first, the copied value is dead.

From here on the container keeps the login alive by itself, also when you do
not touch it for weeks.

### 4. Dry run, then live

The container starts in **dry run**: Repost logs what it would do and changes
nothing. Once your wardrobe looks right, switch *Dry run* off under Settings.
Reposts still only happen when you click, unless you switch on automatic reposting.

## Automatic reposting

Under Settings. When on, the container reposts by itself: items older than 30
days, at most 3 a day, between 09:00 and 22:00, with a random pause of 2–10
minutes between them. All of that is adjustable, and *Exclude* on the Listings
tab keeps an item out. Start small: reposting your whole wardrobe daily can get
your account banned.

## Watching for new listings

Press *Watch this search* in the Search tab. The search is then repeated every 10
minutes (Settings), and what is listed from that moment on shows up in three places:
the Watches tab, Telegram if a bot is set under Settings, and an RSS feed. The feed
needs no login, so keep its address to yourself.

- **Only sellers from…** — country codes like `NL, BE`. Vinted does not put the country
  in its results, so this costs one extra request per new listing.
- Searching runs **without your Vinted login**, on a session of its own. It does use the
  same IP address as your reposts. If Vinted refuses the searches, all watches pause for
  an hour; do not set the interval lower than you need.
- Watches also run in dry run: they only read.

## Claude and ChatGPT

An assistant can search Vinted, read listings and manage your watches for you: *"find me
a green wool coat under €40, as good as new, and keep an eye on it"*. It connects to
an address under **Settings → Claude and ChatGPT** (an MCP server).

It can also look at the photos: a search can come with numbered contact sheets of the
main photos, and a listing with its own photos, for when a title does not say what it is.
Those come from Vinted's photo server and do not use up searches.

For a search too busy to follow yourself, an assistant can make a *quiet* watch: it
keeps what it finds for the assistant to go through (*"everything from the last 24 hours,
with photos"*), without Telegram, the RSS feed or the Watches tab.

It cannot reach your Vinted account: no reposting, placing, buying or messages. Anyone
who has the address can use it, so treat it like a password. *New address* ends the old one.

**On your own network**, Claude Code works right away:

```bash
claude mcp add --transport http vinted http://<your-nas-ip>:8095/mcp/<key>
```

**Claude on the web or your phone, and ChatGPT,** connect from the internet and need an
https address:

1. In your tunnel or reverse proxy, publish a hostname with **only the path `/mcp/`**,
   going to `http://<your-nas-ip>:8095`. Never publish the whole page.
2. Do not put a login (such as Cloudflare Access) in front of that path: the assistant
   cannot pass it. The key in the address is what protects it.
3. Add `https://<your-hostname>/mcp/<key>` as a custom connector, without authentication.
   In Claude: *Settings → Connectors → Add custom connector*. In ChatGPT: create one
   under *Apps & Connectors*, with developer mode on. What your plan allows there differs.

## When something goes wrong

- **Login expired / 401** — send the cookies again (Tampermonkey or Settings).
- **CAPTCHA / 403** — open vinted.nl in your browser, solve the puzzle if there
  is one, send the cookies again. Check that `USER_AGENT` matches your browser.
- **New listing created, old one still there** — a failure halfway; delete the
  old one by hand. The backup is kept.
- **Wardrobe out of date** — it is cached for two minutes; press *Reload*.

## Safety

Set a real `WEB_USER` and `WEB_PASSWORD` and **do not open port 8095 to the
internet**. Your login is stored in `state.json` in the state folder and never
leaves your NAS; the page can only see that a value is stored, not the value.
Backups stay on your NAS too. Neither is in the image or this repository.

## For developers

Python + Flask, served by waitress, talking to Vinted's `/api/v2` endpoints via
`curl_cffi`. No browser engine. Three things that each cost an evening:

- Every write needs an `X-CSRF-Token` header (from the `/items/new` page HTML),
  or Vinted answers `403 access_denied`.
- The create body needs size and condition both inside `item_attributes` and as
  flat `size_id` / `status_id`. Price is a bare number.
- The login refresh needs the `access_token_web` cookie as well, or it returns an
  empty `400`.

Searching lives in `search.py` (anonymous, `api.vinted.nl/svc-catalogue/items`) and
`watcher.py`; `mcp_server.py` offers both to assistants, with photos from `pictures.py`. Vinted ignores a filter name it does not know and answers with unfiltered
results, so check the results after a change. `python test_watcher.py` and
`python test_mcp.py` check the rest without touching Vinted, `python test_auth.py` the login refresh.

Every write to the page's own API must carry `X-Requested-With: vinted-reposter`,
which stops other sites in your browser from using it.

## Disclaimer

Vinted's terms restrict automated use, and mass re-listing can get you banned.
This tool automates what you could do by hand; using it is your own risk.
Provided as-is, no warranty.

## License

[MIT](LICENSE).
