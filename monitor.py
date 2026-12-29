"""Check news sources for new posts and send them to Telegram.

Reads sources.yaml, remembers what it has seen in state.json.
The first time a source is checked, its current posts are recorded
without alerting, so you only hear about posts published after that.

Every source has a channel, "ai" or "seo", each with its own Telegram chat.
Fast sources alert instantly. Daily sources are queued and sent as one
digest per channel a day (after DIGEST_TIME_UTC), also saved to digests/.
Urgent SEO news (core/spam/ranking updates) skips the queue.

Env vars: TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, TELEGRAM_CHAT_ID_SEO
(read from .env locally). Without TELEGRAM_CHAT_ID_SEO, SEO messages go
to the main chat marked [SEO].
Set DRY_RUN=1 to print alerts instead of sending them.
Set DIGEST=1 to send both digests now, whatever the time or whether they
were already sent today.
"""

import calendar
import datetime as dt
import gzip
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import feedparser
import yaml

ROOT = Path(__file__).parent
STATE_FILE = ROOT / "state.json"
SOURCES_FILE = ROOT / "sources.yaml"

MAX_SEEN = 500                # ids remembered per source
MAX_ALERTS_PER_SOURCE = 40    # cap per run, avoids floods if a site reshuffles
GIST_LENGTH = 220           # characters of description shown under each link
USER_AGENT = "Mozilla/5.0 (compatible; news-monitor/1.0)"
TIMEOUT = 30

DIGEST_TIME_UTC = (5, 30)     # 11:00 India time
DIGEST_DIR = ROOT / "digests"
PENDING = "_digest_pending"   # state.json keys starting with _ are not sources
LAST_SENT = "_digest_last_sent"

# every queued post goes into the digest; the first DIGEST_FULL get their
# summary, the rest are listed as title and link under "Also new today"
CHANNELS = {
    "ai": {"label": "AI"},
    "seo": {"label": "SEO"},
}
DIGEST_FULL = 10
BACKOFF = "_backoff"          # sources that said "too many requests", and until when
BACKOFF_SECONDS = 3600
# SEO posts with these in the title are sent at once instead of waiting
URGENT_SEO = ["core update", "spam update", "ranking update"]

# posting reminders to the main chat: (state key, UTC time, text)
REMINDERS = [
    ("_reminder_noon", (6, 30), "Pick today's post."),          # 12:00 India time
    ("_reminder_six", (12, 30), "Post ready? Queue it in Buffer."),  # 18:00 India time
]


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
    for attempt in range(2):
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
                body = resp.read()
            break
        except urllib.error.HTTPError as exc:
            # retry brief server hiccups (502, 503...), not blocks like 403 or 404
            if exc.code < 500 or attempt == 1:
                raise
        except OSError:
            if attempt == 1:
                raise
        time.sleep(10)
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
    text = re.sub(r"\s*Discussion\s*\|\s*Link\s*$", "", text)             # Product Hunt footer
    if text.lower().startswith(title.lower()):
        text = text[len(title):].lstrip(" .:-–—")
    # Google News descriptions just repeat the title and source name
    if len(text) < 40 or (title.lower()[:40] in text.lower() and len(text) < len(title) + 40):
        return ""
    return shorten(text)


_site_defaults = {}


def page_meta(url):
    """The headline and short description a page gives to search engines and social sites."""
    body = fetch(url).decode("utf-8", "replace")
    found = {}
    for tag in re.findall(r"<meta\b[^>]*>", body, re.I):
        kind = re.search(r'(?:name|property)\s*=\s*"(?:og:)?(description|title)"', tag, re.I)
        content = re.search(r'content\s*=\s*"([^"]*)"', tag, re.I)
        if kind and content:
            found.setdefault(kind.group(1).lower(), " ".join(html.unescape(content.group(1)).split()))
    if "title" not in found:
        title = re.search(r"<title[^>]*>([^<]*)</title>", body, re.I)
        if title:
            found["title"] = " ".join(html.unescape(title.group(1)).split())
    # drop a trailing site name: "Introducing X \ Anthropic", "X | Site"
    found["title"] = re.sub(r"\s+[|\\–—]\s+[^|\\–—]{2,40}$", "", found.get("title", ""))
    return found.get("title", ""), found.get("description", "")


def page_description(url):
    return page_meta(url)[1]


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
        stamp = entry.get("published_parsed") or entry.get("updated_parsed")
        item = {"id": item_id, "title": title, "link": link,
                "gist": make_gist(entry.get("summary", ""), title),
                "published": calendar.timegm(stamp) if stamp else None}
        product_hunt_launch(item)
        items.append(item)
    return items


def product_hunt_launch(item):
    """Product Hunt's feed links to the product page, which is the same for
    every launch of a product and may not show this one. Link the title to the
    launch's own /r/p/<id> link (it opens the product's website), keep the
    Product Hunt page as a second link, and show the launch date."""
    launch = re.fullmatch(r"tag:www\.producthunt\.com,\d+:Post/(\d+)", item["id"])
    if not launch:
        return
    item["extra_link"] = ["Product Hunt page", item["link"]]
    item["link"] = f"https://www.producthunt.com/r/p/{launch.group(1)}"
    if item["published"]:
        day = dt.datetime.fromtimestamp(item["published"], dt.timezone.utc)
        item["note"] = f"PH, {day:%b} {day.day}"


def items_from_page(source):
    """Article links on a normal web page. `pattern` (a regex on the link's path)
    or `match` (the start of the path) decides which links count as articles."""
    body = fetch(source["url"]).decode("utf-8", "replace")
    prefix = source.get("match", "/")
    pattern = re.compile(source["pattern"]) if source.get("pattern") else None
    items, seen = [], set()
    for href in re.findall(r'href="([^"#?]+)"', body):
        absolute = urllib.parse.urljoin(source["url"], href)
        parts = urllib.parse.urlparse(absolute)
        path = parts.path
        if parts.netloc != urllib.parse.urlparse(source["url"]).netloc:
            continue
        if pattern:
            if not pattern.search(path):
                continue
        elif not path.startswith(prefix) or path.rstrip("/") == prefix.rstrip("/"):
            continue
        if absolute in seen:
            continue
        seen.add(absolute)
        slug = path.rstrip("/").rsplit("/", 1)[-1]
        title = slug.replace("-", " ").capitalize()
        items.append({"id": absolute, "title": title, "link": absolute})
    if not items:
        rule = source.get("pattern") or prefix
        raise ValueError(f"no links matching {rule!r} found, page layout may have changed")
    return items


def chat_for(channel):
    """Chat id for a channel, and a prefix when the SEO chat isn't set up yet."""
    if channel == "seo":
        seo = os.environ.get("TELEGRAM_CHAT_ID_SEO")
        if seo:
            return seo, ""
        return os.environ.get("TELEGRAM_CHAT_ID", ""), "[SEO] "
    return os.environ.get("TELEGRAM_CHAT_ID", ""), ""


def send_telegram(text, channel="ai"):
    chat_id, prefix = chat_for(channel)
    text = prefix + text
    if os.environ.get("DRY_RUN"):
        print(f"---- would send to {channel} chat ----\n" + text)
        return
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    data = urllib.parse.urlencode({
        "chat_id": chat_id,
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


def visible_length(text):
    """Telegram's 4096-character limit counts the text after HTML tags are removed."""
    return len(html.unescape(re.sub(r"<[^>]+>", "", text)))


MESSAGE_LIMIT = 3900  # a little under Telegram's 4096


def item_block(item, full=True):
    """One post as Telegram HTML: linked title, optional note like (PH, Dec 27),
    then (if full) the summary and any second link."""
    title = html.escape(item["title"])
    link = html.escape(item["link"], quote=True)
    block = f'• <a href="{link}">{title}</a>' if link else f"• {title}"
    if item.get("note"):
        block += f" ({html.escape(item['note'])})"
    extra = item.get("extra_link")
    if full:
        if item.get("gist"):
            block += f"\n   <i>{html.escape(item['gist'])}</i>"
        if extra:
            block += f'\n   <a href="{html.escape(extra[1], quote=True)}">{html.escape(extra[0])}</a>'
    elif extra:
        block += f' · <a href="{html.escape(extra[1], quote=True)}">{html.escape(extra[0])}</a>'
    return block


def format_alerts(source_name, items, icon="🆕"):
    """Build Telegram messages, splitting before the 4096-character limit."""
    header = f"{icon} <b>{html.escape(source_name)}</b>"
    messages, current = [], header
    for item in items:
        block = item_block(item)
        if visible_length(current) + visible_length(block) + 2 > MESSAGE_LIMIT:
            messages.append(current)
            current = header + " (cont.)"
        current += "\n\n" + block
    messages.append(current)
    return messages


def keyword_patterns(keywords):
    # keywords of 3 letters or fewer ("PR", "GEO", "GPT") must be whole words,
    # or they'd match inside "product", "Georgia"...
    return [re.compile(rf"\b{re.escape(k)}\b" if len(k) <= 3 else re.escape(k), re.I)
            for k in keywords]


def order_digest(pending, keywords, source_order):
    """Every queued post: keyword matches first (newest first), then the rest
    grouped by source in sources.yaml order (newest first within a source)."""
    patterns = keyword_patterns(keywords)
    order = {name: i for i, name in enumerate(source_order)}

    def newest(item):
        return -(item.get("published") or item.get("found_at") or 0)

    def is_match(item):
        text = f"{item['title']} {item.get('gist', '')}"
        return any(p.search(text) for p in patterns)

    matches = sorted((i for i in pending if is_match(i)), key=newest)
    rest = sorted((i for i in pending if not is_match(i)),
                  key=lambda i: (order.get(i["source"], len(order)), newest(i)))
    return matches + rest


def group_by_source(items):
    """Consecutive runs of the same source, keeping the given order."""
    groups = []
    for item in items:
        if groups and groups[-1][0] == item["source"]:
            groups[-1][1].append(item)
        else:
            groups.append((item["source"], [item]))
    return groups


def format_digest(items, title):
    """The first DIGEST_FULL posts with summaries, the rest as title and link.
    Split into several messages if it passes Telegram's length limit."""
    header = f"📰 <b>{html.escape(title)}</b>"
    messages, current = [], header

    def add(text, heading):
        nonlocal current
        if visible_length(current) + visible_length(text) + 1 > MESSAGE_LIMIT:
            messages.append(current)
            current = f"{header} (cont.)\n\n{heading}"
        current += "\n" + text

    full, short = items[:DIGEST_FULL], items[DIGEST_FULL:]
    for source, group in group_by_source(full):
        heading = f"<b>{html.escape(source)}</b>"
        current += "\n\n" + heading
        for item in group:
            add(item_block(item), heading)
    if short:
        current += f"\n\n➕ <b>Also new today ({len(short)})</b>"
        for source, group in group_by_source(short):
            heading = f"<i>{html.escape(source)}</i>"
            current += "\n\n" + heading
            for item in group:
                add(item_block(item, full=False), heading)
    messages.append(current)
    return messages


def digest_markdown(items, title):
    """The saved copy keeps every summary."""
    def clean(text):
        return text.replace("[", "(").replace("]", ")")
    lines = [f"# {title}", ""]
    for source, group in group_by_source(items):
        lines += [f"## {source}", ""]
        for item in group:
            line = f"- [{clean(item['title'])}]({item['link']})"
            if item.get("note"):
                line += f" ({item['note']})"
            if item.get("gist"):
                line += f": {item['gist']}"
            if item.get("extra_link"):
                line += f" [{item['extra_link'][0]}]({item['extra_link'][1]})"
            lines.append(line)
        lines.append("")
    return "\n".join(lines)


def is_due(state, key, at_utc):
    """True once per UTC day at or after at_utc, until `key` records today."""
    now = dt.datetime.now(dt.timezone.utc)
    return (now.hour, now.minute) >= at_utc and state.get(key) != now.date().isoformat()


def send_digest(state, channel, sources, keywords):
    """Send one channel's queued posts as a digest and save it to digests/.
    Marked sent only after Telegram accepts it, so a failed send retries."""
    cfg = CHANNELS[channel]
    now = dt.datetime.now(dt.timezone.utc)
    today = now.date().isoformat()
    queue = state.setdefault(PENDING, {}).get(channel, [])
    picked = order_digest(queue, keywords, [s["name"] for s in sources])
    title = f"{cfg['label']} digest, {now.date():%d %b %Y}"
    if picked:
        messages = format_digest(picked, title)
        markdown = digest_markdown(picked, title)
    else:
        # say so, so a quiet day doesn't look like a broken monitor
        messages = [f"📰 <b>{title}</b>\n\nNothing new today."]
        markdown = f"# {title}\n\nNothing new today.\n"
    try:
        for message in messages:
            send_telegram(message, channel)
    except Exception as exc:
        print(f"[error] {channel} digest: could not send: {exc}", file=sys.stderr)
        return False

    DIGEST_DIR.mkdir(exist_ok=True)
    path = DIGEST_DIR / f"{today}-{channel}.md"
    path.write_text(markdown, encoding="utf-8")
    print(f"[digest] {channel}: sent {len(picked)} posts in {len(messages)} message(s), saved digests/{path.name}")
    state[PENDING][channel] = []
    state[f"{LAST_SENT}_{channel}"] = today
    return True


def send_reminders(state):
    """Fixed daily posting reminders to the main chat. Returns True if state changed."""
    changed = False
    for key, at_utc, text in REMINDERS:
        if is_due(state, key, at_utc):
            try:
                send_telegram(text, "ai")
            except Exception as exc:
                print(f"[error] reminder: could not send: {exc}", file=sys.stderr)
                continue
            state[key] = dt.datetime.now(dt.timezone.utc).date().isoformat()
            print(f"[reminder] sent: {text}")
            changed = True
    return changed


def migrate_state(state, sources):
    """Bring state.json from the single-digest layout to per-channel queues."""
    channel_of = {s["name"]: s.get("channel", "ai") for s in sources}
    pending = state.get(PENDING)
    if isinstance(pending, list):
        split = {"ai": [], "seo": []}
        for item in pending:
            split[channel_of.get(item.get("source"), "ai")].append(item)
        state[PENDING] = split
    if LAST_SENT in state:
        last = state.pop(LAST_SENT)
        state.setdefault(f"{LAST_SENT}_ai", last)
        # the SEO digest starts the day after it's introduced
        state.setdefault(f"{LAST_SENT}_seo", last)


def main():
    sys.stdout.reconfigure(encoding="utf-8")  # Windows consoles choke on emoji
    load_env_file()
    config = yaml.safe_load(SOURCES_FILE.read_text(encoding="utf-8"))
    sources = config["sources"]
    keywords = config.get("digest_keywords") or {}
    if isinstance(keywords, list):  # older layout: one list for everything
        keywords = {"ai": keywords}
    state = json.loads(STATE_FILE.read_text(encoding="utf-8")) if STATE_FILE.exists() else {}
    migrate_state(state, sources)
    now = time.time()
    changed = False
    failures = []
    urgent = [re.compile(re.escape(w), re.I) for w in URGENT_SEO]

    for source in sources:
        name = source["name"]
        channel = source.get("channel", "ai")
        entry = state.get(name)

        backoff = state.setdefault(BACKOFF, {})
        if backoff.get(name, 0) > now:
            print(f"[skip] {name}: rate-limited, next try after "
                  f"{dt.datetime.fromtimestamp(backoff[name], dt.timezone.utc):%H:%M} UTC")
            continue
        try:
            getter = items_from_page if source.get("type") == "page" else items_from_feed
            items = getter(source)
        except Exception as exc:
            if getattr(exc, "code", None) == 429:
                # "too many requests": leave the site alone for an hour
                backoff[name] = now + BACKOFF_SECONDS
                changed = True
                print(f"[skip] {name}: HTTP 429 too many requests, pausing 1 hour", file=sys.stderr)
            else:
                print(f"[error] {name}: {exc}", file=sys.stderr)
                failures.append(name)
            continue
        if backoff.pop(name, None) is not None:
            changed = True

        # remember at least everything currently listed, or old posts beyond
        # the cap would look new on the next run
        keep = max(MAX_SEEN, len(items) * 2)

        if entry is None:
            state[name] = {"seen": [i["id"] for i in items]}
            print(f"[setup] {name}: recorded {len(items)} existing posts, no alert")
            changed = True
            continue

        seen = set(entry["seen"])
        new_items = [i for i in items if i["id"] not in seen][:MAX_ALERTS_PER_SOURCE]
        if not new_items:
            print(f"[ok] {name}: nothing new")
            continue

        for item in new_items:
            # page sources only know the link, so read the article for its headline too
            if source.get("type") == "page" and item["link"]:
                try:
                    title, _ = page_meta(item["link"])
                    if title:
                        item["title"] = title
                except Exception as exc:
                    print(f"[gist] {name}: could not read {item['link']}: {exc}", file=sys.stderr)
            # Google News links only redirect, so their pages have nothing to read
            if not item.get("gist") and item["link"] and "news.google.com" not in item["link"]:
                try:
                    item["gist"] = gist_from_page(item["link"])
                except Exception as exc:
                    print(f"[gist] {name}: could not read {item['link']}: {exc}", file=sys.stderr)

        # sources with only_if keep just the posts matching one of its keywords
        if source.get("only_if"):
            only = keyword_patterns(source["only_if"])
            kept = [i for i in new_items
                    if any(p.search(f"{i['title']} {i.get('gist', '')}") for p in only)]
            if len(kept) < len(new_items):
                print(f"[filter] {name}: skipped {len(new_items) - len(kept)} off-topic posts")
        else:
            kept = new_items

        instant, queued = kept, []
        if source.get("speed") == "daily":
            # daily posts wait for the digest, except urgent SEO news
            instant = [i for i in kept
                       if channel == "seo" and any(p.search(i["title"]) for p in urgent)]
            queued = [i for i in kept if i not in instant]

        if instant:
            try:
                icon = "🆕" if source.get("speed") != "daily" else "🚨"
                for message in format_alerts(name, instant, icon):
                    send_telegram(message, channel)
            except Exception as exc:
                # leave these unseen so the next run tries again
                print(f"[error] {name}: could not send alert: {exc}", file=sys.stderr)
                failures.append(name)
                continue
            print(f"[new] {name}: {len(instant)} sent now")
        if queued:
            queue = state.setdefault(PENDING, {}).setdefault(channel, [])
            for item in queued:
                queue.append({"source": name, "title": item["title"], "link": item["link"],
                              "gist": item.get("gist", ""), "published": item.get("published"),
                              "note": item.get("note", ""), "extra_link": item.get("extra_link"),
                              "found_at": now})
            print(f"[queued] {name}: {len(queued)} held for the {channel} digest")

        entry["seen"] = ([i["id"] for i in new_items] + entry["seen"])[:keep]
        entry.pop("last_checked", None)
        changed = True

    forced = bool(os.environ.get("DIGEST"))
    for channel in CHANNELS:
        if forced or is_due(state, f"{LAST_SENT}_{channel}", DIGEST_TIME_UTC):
            if send_digest(state, channel, sources, keywords.get(channel, [])):
                changed = True

    if send_reminders(state):
        changed = True

    if changed:
        STATE_FILE.write_text(json.dumps(state, indent=1, sort_keys=True) + "\n", encoding="utf-8")

    if failures and len(failures) == len(sources):
        sys.exit("every source failed, check network or sources.yaml")


if __name__ == "__main__":
    main()
