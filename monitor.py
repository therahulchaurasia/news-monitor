"""Check news sources for new posts and send them to Telegram.

Reads sources.yaml, remembers what it has seen in state.json.
The first time a source is checked, its current posts are recorded
without alerting, so you only hear about posts published after that.

Env vars: TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID (read from .env locally).
Set DRY_RUN=1 to print alerts instead of sending them.
"""

import gzip
import html
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

import feedparser
import yaml

ROOT = Path(__file__).parent
STATE_FILE = ROOT / "state.json"
SOURCES_FILE = ROOT / "sources.yaml"

DAILY_INTERVAL = 23.5 * 3600  # a bit under 24h so schedule jitter doesn't skip a day
MAX_SEEN = 500                # ids remembered per source
MAX_ALERTS_PER_SOURCE = 40    # cap per run, avoids floods if a site reshuffles
GIST_LENGTH = 220           # characters of description shown under each link
USER_AGENT = "Mozilla/5.0 (compatible; news-monitor/1.0)"
TIMEOUT = 30


def load_env_file():
    env_file = ROOT / ".env"
    if not env_file.exists():
        return
    for line in env_file.read_text(encoding="utf-8").splitlines():
        if "=" in line and not line.strip().startswith("#"):
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip())


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
        body = resp.read()
    # some servers gzip the body without saying so
    if body[:2] == b"\x1f\x8b":
        body = gzip.decompress(body)
    return body


def clean_title(title):
    title = re.sub(r"\s+via @\S+(,\s*@\S+)*\s*$", "", title)    # Search Engine Journal bylines
    title = re.sub(r"\s+-\s+Search Engine Land\s*$", "", title)  # Google News source suffix
    return title.strip()


def shorten(text):
    text = " ".join(text.split())
    if len(text) > GIST_LENGTH:
        text = text[:GIST_LENGTH].rsplit(" ", 1)[0].rstrip(",.;:") + "…"
    return text


def make_gist(summary, title):
    """Turn a feed's description into a short plain-text teaser."""
    text = " ".join(html.unescape(re.sub(r"<[^>]+>", " ", summary or "")).split())
    # Hacker News: the description is only links and counts
    hn = re.search(r"Points:\s*(\d+).*?Comments:\s*(\d+)", text)
    if hn and "Article URL:" in text:
        return f"{hn.group(1)} points · {hn.group(2)} comments"
    text = re.sub(r"The post .* appeared first on .*$", "", text).strip()  # WordPress footer
    if text.lower().startswith(title.lower()):
        text = text[len(title):].lstrip(" .:-–—")
    # Google News descriptions just repeat the title and source name
    if len(text) < 40 or (title.lower()[:40] in text.lower() and len(text) < len(title) + 40):
        return ""
    return shorten(text)


_site_defaults = {}


def page_description(url):
    body = fetch(url).decode("utf-8", "replace")
    for tag in re.findall(r"<meta\b[^>]*>", body, re.I):
        if re.search(r'(?:name|property)\s*=\s*"(?:og:)?description"', tag, re.I):
            content = re.search(r'content\s*=\s*"([^"]*)"', tag, re.I)
            if content:
                return " ".join(html.unescape(content.group(1)).split())
    return ""


def gist_from_page(url):
    """Read the short description an article page gives to search engines and social sites."""
    # many sites put one generic description on every page; learn it from the homepage
    parts = urllib.parse.urlparse(url)
    home = f"{parts.scheme}://{parts.netloc}/"
    if home not in _site_defaults:
        try:
            _site_defaults[home] = page_description(home)
        except Exception:
            _site_defaults[home] = ""
    text = page_description(url)
    if len(text) < 40 or text == _site_defaults[home] or text.startswith("A Blog post by"):
        return ""
    return shorten(text)


def items_from_feed(source):
    feed = feedparser.parse(fetch(source["url"]))
    if feed.bozo and not feed.entries:
        raise ValueError(f"could not parse feed: {feed.bozo_exception}")
    items = []
    for entry in feed.entries:
        link = entry.get("link", "")
        item_id = entry.get("id") or link
        title = clean_title(entry.get("title", ""))
        # skip untitled items and category pages Google News sometimes lists
        if not item_id or not title or title.endswith(" Archives"):
            continue
        items.append({"id": item_id, "title": title, "link": link,
                      "gist": make_gist(entry.get("summary", ""), title)})
    return items


def items_from_page(source):
    body = fetch(source["url"]).decode("utf-8", "replace")
    prefix = source.get("match", "/")
    items, seen = [], set()
    for href in re.findall(r'href="([^"#?]+)"', body):
        absolute = urllib.parse.urljoin(source["url"], href)
        path = urllib.parse.urlparse(absolute).path
        if not path.startswith(prefix) or path.rstrip("/") == prefix.rstrip("/"):
            continue
        if absolute in seen:
            continue
        seen.add(absolute)
        slug = path.rstrip("/").rsplit("/", 1)[-1]
        title = slug.replace("-", " ").capitalize()
        items.append({"id": absolute, "title": title, "link": absolute})
    if not items:
        raise ValueError(f"no links matching {prefix!r} found, page layout may have changed")
    return items


def send_telegram(text):
    if os.environ.get("DRY_RUN"):
        print("---- would send ----\n" + text)
        return
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    data = urllib.parse.urlencode({
        "chat_id": os.environ["TELEGRAM_CHAT_ID"],
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": "true",
    }).encode()
    req = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage", data=data)
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
                if json.load(resp).get("ok"):
                    return
                raise RuntimeError("Telegram rejected the message")
        except (OSError, RuntimeError):
            if attempt == 2:
                raise
            time.sleep(5)


def format_alerts(source_name, items):
    """Build Telegram messages, splitting before the 4096-character limit."""
    header = f"🆕 <b>{html.escape(source_name)}</b>"
    messages, current = [], header
    for item in items:
        title = html.escape(item["title"])
        link = html.escape(item["link"], quote=True)
        block = f'• <a href="{link}">{title}</a>' if link else f"• {title}"
        if item.get("gist"):
            block += f"\n   <i>{html.escape(item['gist'])}</i>"
        if len(current) + len(block) + 2 > 3800:
            messages.append(current)
            current = header + " (cont.)"
        current += "\n\n" + block
    messages.append(current)
    return messages


def main():
    sys.stdout.reconfigure(encoding="utf-8")  # Windows consoles choke on emoji
    load_env_file()
    sources = yaml.safe_load(SOURCES_FILE.read_text(encoding="utf-8"))["sources"]
    state = json.loads(STATE_FILE.read_text(encoding="utf-8")) if STATE_FILE.exists() else {}
    now = time.time()
    changed = False
    failures = []

    for source in sources:
        name = source["name"]
        entry = state.get(name)
        if source.get("speed") == "daily" and entry and now - entry.get("last_checked", 0) < DAILY_INTERVAL:
            continue

        try:
            getter = items_from_page if source.get("type") == "page" else items_from_feed
            items = getter(source)
        except Exception as exc:
            print(f"[error] {name}: {exc}", file=sys.stderr)
            failures.append(name)
            continue

        # remember at least everything currently listed, or old posts beyond
        # the cap would look new on the next run
        keep = max(MAX_SEEN, len(items) * 2)

        if entry is None:
            state[name] = {"seen": [i["id"] for i in items]}
            if source.get("speed") == "daily":
                state[name]["last_checked"] = now
            print(f"[setup] {name}: recorded {len(items)} existing posts, no alert")
            changed = True
            continue

        seen = set(entry["seen"])
        new_items = [i for i in items if i["id"] not in seen]
        if new_items:
            for item in new_items[:MAX_ALERTS_PER_SOURCE]:
                # Google News links only redirect, so their pages have nothing to read
                if not item.get("gist") and item["link"] and "news.google.com" not in item["link"]:
                    try:
                        item["gist"] = gist_from_page(item["link"])
                    except Exception as exc:
                        print(f"[gist] {name}: could not read {item['link']}: {exc}", file=sys.stderr)
            try:
                for message in format_alerts(name, new_items[:MAX_ALERTS_PER_SOURCE]):
                    send_telegram(message)
            except Exception as exc:
                # leave these unseen so the next run tries again
                print(f"[error] {name}: could not send alert: {exc}", file=sys.stderr)
                failures.append(name)
                continue
            entry["seen"] = ([i["id"] for i in new_items] + entry["seen"])[:keep]
            print(f"[new] {name}: {len(new_items)} new")
            changed = True
        else:
            print(f"[ok] {name}: nothing new")

        if source.get("speed") == "daily":
            entry["last_checked"] = now
            changed = True

    if changed:
        STATE_FILE.write_text(json.dumps(state, indent=1, sort_keys=True) + "\n", encoding="utf-8")

    if failures and len(failures) == len(sources):
        sys.exit("every source failed, check network or sources.yaml")


if __name__ == "__main__":
    main()
