"""
Telegram notifications.

Nothing here is allowed to break the thing it reports on: a notification that
fails is logged and forgotten, never raised into the job that triggered it.
"""
import html

import requests

import config
from store import log

TIMEOUT = 15


def configured():
    return bool(config.TELEGRAM_BOT_TOKEN and config.TELEGRAM_CHAT_ID)


def send(text, photo=None):
    """Returns None on success, or a reason why it did not go out."""
    if not configured():
        return "no bot token or chat id set"
    if photo and _post("sendPhoto", photo=photo, caption=text) is None:
        return None                       # else Telegram would not have the picture: text only
    return _post("sendMessage", text=text, disable_web_page_preview=True)


def _post(method, **fields):
    url = f"https://api.telegram.org/bot{config.TELEGRAM_BOT_TOKEN}/{method}"
    try:
        r = requests.post(url, timeout=TIMEOUT, json={
            "chat_id": config.TELEGRAM_CHAT_ID, "parse_mode": "HTML", **fields})
    except requests.RequestException as e:
        # the exception quotes the url, and the token is in it
        return f"could not reach Telegram: {e}".replace(config.TELEGRAM_BOT_TOKEN, "***")
    if r.status_code != 200:
        # Telegram explains itself well; pass its own wording through
        try:
            return r.json().get("description") or r.text[:160]
        except ValueError:
            return f"HTTP {r.status_code}: {r.text[:160]}"
    return None


def _emit(text, photo=None):
    problem = send(text, photo)
    if problem:
        log(f"Telegram notification not sent: {problem}")


def job_failed(kind, item_id, title, message):
    if config.NOTIFY_ON == "off":
        return
    _emit(f"⚠️ <b>Vinted reposter</b>\n{kind} of <b>{title or item_id}</b> failed:\n"
          f"<code>{message[:400]}</code>")


def repost_done(item_id, title, new_id, price_note=""):
    if config.NOTIFY_ON != "all":
        return
    _emit(f"✅ <b>Vinted reposter</b>\nReposted <b>{title}</b>{price_note}\n"
          f"#{item_id} → #{new_id}")


def token_problem(message):
    if config.NOTIFY_ON == "off":
        return
    _emit(f"🔑 <b>Vinted reposter</b>\nThe login needs attention:\n"
          f"<code>{message[:400]}</code>")


# ---- watches: having a bot is enough, NOTIFY_ON is about the reposter itself

def watch_found(watch, item):
    details = " · ".join(html.escape(d) for d in (item["detail"], item.get("country")) if d)
    total = f" (€{item['total']:.2f} incl. fee)" if item["total"] else ""
    _emit(f"🔎 <b>{html.escape(watch)}</b>\n"
          f'<a href="{html.escape(item["url"])}">{html.escape(item["title"])}</a>\n'
          f"€{item['price'] or 0:.2f}{total}" + (f"\n{details}" if details else ""), item["photo"])


def watch_more(watch, count):
    _emit(f"🔎 <b>{html.escape(watch)}</b>\nAnd {count} more: see the Watches tab.")


def watcher_refused(message):
    _emit(f"🔎 <b>Vinted reposter</b>\nVinted refuses the searches of your watches. They pause, "
          f"and are tried again every hour.\n<code>{html.escape(message[:400])}</code>")
