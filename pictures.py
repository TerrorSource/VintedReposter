"""
Photos for assistants. They cannot open a link, so the MCP server hands them the
pictures themselves: one numbered contact sheet for a page of search results,
or the photos of one listing.

Only Vinted's photo server (*.vinted.net) is asked, never the site or its API,
so looking at photos does not use up the searches Vinted allows. A photo that
cannot be had becomes a grey tile; it never fails the search it belongs to.
"""
import base64
import io
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit

import requests
from PIL import Image, ImageDraw, ImageFont, ImageOps

import config

TILE = (200, 280)            # one listing on a contact sheet, portrait like Vinted's photos
COLUMNS = 6
PER_SHEET = 24               # 6 x 4 tiles: 1200 x 1120, small enough not to be scaled down
LARGE = (800, 800)           # one photo of one listing
MOST_PHOTOS = 8
WORKERS = 6                  # photos fetched at the same time
TIMEOUT = 15
MAX_BYTES = 8_000_000


def _fetch(url):
    """The picture at url, or None. Only https from Vinted's own photo server."""
    parts = urlsplit(url or "")
    if parts.scheme != "https" or not (parts.hostname or "").endswith(".vinted.net"):
        return None
    try:
        r = requests.get(url, timeout=TIMEOUT, headers={"User-Agent": config.USER_AGENT})
        if r.status_code != 200 or len(r.content) > MAX_BYTES:
            return None
        picture = Image.open(io.BytesIO(r.content))
        picture.load()
        return picture.convert("RGB")
    except (requests.RequestException, OSError, Image.DecompressionBombError):
        return None


def _fetch_all(urls):
    with ThreadPoolExecutor(WORKERS) as pool:
        return list(pool.map(_fetch, urls))


def _content(picture):
    """As MCP image content."""
    out = io.BytesIO()
    picture.save(out, "JPEG", quality=80)
    return {"type": "image", "data": base64.b64encode(out.getvalue()).decode(), "mimeType": "image/jpeg"}


def _tile(picture, number, font):
    tile = Image.new("RGB", TILE, "#dddddd" if picture is None else "white")
    if picture is not None:
        fitted = ImageOps.contain(picture, TILE)
        tile.paste(fitted, ((TILE[0] - fitted.width) // 2, (TILE[1] - fitted.height) // 2))
    draw = ImageDraw.Draw(tile)
    label = str(number)
    box = draw.textbbox((0, 0), label, font=font)
    draw.rectangle((0, 0, box[2] + 12, box[3] + 10), fill="black")
    draw.text((6, 4), label, fill="white", font=font)
    draw.rectangle((0, 0, TILE[0] - 1, TILE[1] - 1), outline="#999999")
    return tile


def sheets(urls, first=1):
    """Contact sheets of the photos at urls, numbered from first, PER_SHEET to a sheet."""
    pictures, font = _fetch_all(urls), ImageFont.load_default(size=26)
    out = []
    for start in range(0, len(pictures), PER_SHEET):
        chunk = pictures[start:start + PER_SHEET]
        columns, rows = min(COLUMNS, len(chunk)), -(-len(chunk) // COLUMNS)
        sheet = Image.new("RGB", (columns * TILE[0], rows * TILE[1]), "white")
        for i, picture in enumerate(chunk):
            sheet.paste(_tile(picture, first + start + i, font), ((i % COLUMNS) * TILE[0], (i // COLUMNS) * TILE[1]))
        out.append(_content(sheet))
    return out


def photos(urls, most):
    """The first `most` photos at urls, each on its own. Ones that cannot be had are left out."""
    return [_content(ImageOps.contain(p, LARGE)) for p in _fetch_all(urls[:most]) if p is not None]
