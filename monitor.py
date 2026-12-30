import base64
import logging
import os
import re
import sqlite3
import sys
import urllib.parse
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from zoneinfo import ZoneInfo

import requests
from dotenv import load_dotenv

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ENV_PATH = os.path.join(BASE_DIR, ".env")
DB_PATH = os.path.join(BASE_DIR, "seen.db")
LOG_PATH = os.path.join(BASE_DIR, "monitor.log")

load_dotenv(ENV_PATH, override=True)

def env_bool(key: str, default: bool = False) -> bool:
    return os.getenv(key, "1" if default else "0").strip().lower() in ("1", "true", "yes", "on")

WAHA_URL = os.getenv("WAHA_URL", "http://localhost:3005").rstrip("/")
WAHA_SESSION = os.getenv("WAHA_SESSION", "default")
WAHA_API_KEY = os.getenv("WAHA_API_KEY", "")
WA_TARGET_CHAT_ID = os.getenv("WA_TARGET_CHAT_ID", "")

RSS_URL = os.getenv("RSS_URL", "https://www.livechart.me/feeds/episodes")
ALERT_HEADER = os.getenv("ALERT_HEADER", "New Anime Episode Aired!")
ENABLE_ANILIST = env_bool("ENABLE_ANILIST", True)
ENABLE_CR_SEARCH_LINK = env_bool("ENABLE_CR_SEARCH_LINK", True)

DUB_KEYWORDS = [k.strip().lower() for k in os.getenv("DUB_KEYWORDS", "").split(",") if k.strip()]
EXCLUDE_KEYWORDS = [k.strip().lower() for k in os.getenv("EXCLUDE_KEYWORDS", "").split(",") if k.strip()]

QUIET_HOURS_ENABLED = env_bool("QUIET_HOURS_ENABLED", False)
QUIET_START = os.getenv("QUIET_START", "23:30").strip()
QUIET_END = os.getenv("QUIET_END", "07:00").strip()

FAILURE_ALERT_ENABLED = env_bool("FAILURE_ALERT_ENABLED", True)
FAILURE_THRESHOLD = int(os.getenv("FAILURE_THRESHOLD", "12"))
MAX_LOG_LINES = int(os.getenv("MAX_LOG_LINES", "1000"))
DEBUG = env_bool("DEBUG", False)

logging.basicConfig(
    level=logging.DEBUG if DEBUG else logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
log = logging.getLogger("cr-dub-monitor")
UK_TZ = ZoneInfo("Europe/London")


def trim_log() -> None:
    if MAX_LOG_LINES <= 0 or not os.path.exists(LOG_PATH):
        return
    try:
        with open(LOG_PATH, "r", encoding="utf-8", errors="ignore") as f:
            lines = f.readlines()
        if len(lines) > MAX_LOG_LINES:
            with open(LOG_PATH, "w", encoding="utf-8") as f:
                f.writelines(lines[-MAX_LOG_LINES:])
    except Exception as e:
        log.debug(f"Log trim skipped: {e}")


def init_db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.execute(
        """CREATE TABLE IF NOT EXISTS seen (
            id TEXT PRIMARY KEY,
            title TEXT,
            seen_at TEXT
        )"""
    )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS state (
            key TEXT PRIMARY KEY,
            value TEXT
        )"""
    )
    conn.commit()
    return conn


def get_state(conn: sqlite3.Connection, key: str, default: str = "0") -> str:
    row = conn.execute("SELECT value FROM state WHERE key = ?", (key,)).fetchone()
    return row[0] if row else default


def set_state(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO state (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )
    conn.commit()


def is_quiet_hours() -> bool:
    if not QUIET_HOURS_ENABLED:
        return False
    try:
        now = datetime.now(UK_TZ)
        now_m = now.hour * 60 + now.minute
        sh, sm = map(int, QUIET_START.split(":"))
        eh, em = map(int, QUIET_END.split(":"))
        start_m, end_m = sh * 60 + sm, eh * 60 + em
        if start_m <= end_m:
            return start_m <= now_m < end_m
        return now_m >= start_m or now_m < end_m
    except Exception:
        return False


def matches_filters(text: str) -> bool:
    lower = text.lower()
    for ex in EXCLUDE_KEYWORDS:
        if ex in lower:
            return False
    if not DUB_KEYWORDS:
        return True
    return any(kw in lower for kw in DUB_KEYWORDS)


def lookup_english_title(raw_title: str) -> str | None:
    if not ENABLE_ANILIST:
        return None
    # Strip trailing episode marker like " #13"
    clean = re.sub(r"\s*#\d+.*$", "", raw_title).strip()
    if len(clean) < 2:
        return None
    query = """
    query ($search: String) {
      Media(search: $search, type: ANIME) {
        title { english romaji }
      }
    }
    """
    try:
        r = requests.post(
            "https://graphql.anilist.co",
            json={"query": query, "variables": {"search": clean}},
            timeout=6,
        )
        if r.status_code == 200:
            media = (r.json().get("data") or {}).get("Media") or {}
            titles = media.get("title") or {}
            eng = titles.get("english")
            if eng and eng.lower() != clean.lower():
                return eng
    except Exception as e:
        log.debug(f"AniList lookup failed for '{clean}': {e}")
    return None


def fetch_episodes() -> list[dict]:
    headers = {"User-Agent": "Mozilla/5.0 (cr-dub-monitor)"}
    log.debug(f"Fetching RSS: {RSS_URL}")
    resp = requests.get(RSS_URL, headers=headers, timeout=15)
    resp.raise_for_status()

    root = ET.fromstring(resp.content)
    ns = {"media": "http://search.yahoo.com/mrss/"}
    items = root.findall("./channel/item")
    episodes = []

    for item in items:
        title = (item.findtext("title") or "").strip()
        desc = (item.findtext("description") or "").strip()
        link = (item.findtext("link") or "").strip()
        guid = (item.findtext("guid") or link).strip()

        if not matches_filters(f"{title} {desc}"):
            log.debug(f"Filtered out: {title}")
            continue

        mt = item.find("media:thumbnail", ns)
        thumb = mt.attrib.get("url", "") if mt is not None else ""
        if not thumb:
            enc = item.find("enclosure")
            thumb = enc.attrib.get("url", "") if enc is not None else ""

        raw_date = (item.findtext("pubDate") or "").strip()
        try:
            air_time = parsedate_to_datetime(raw_date).astimezone(UK_TZ).strftime("%a %d %b, %H:%M %Z")
        except Exception:
            air_time = raw_date

        episodes.append({
            "id": guid,
            "title": title,
            "url": link,
            "thumbnail": thumb,
            "air_time": air_time,
        })

    return episodes


def format_caption(ep: dict, eng_title: str | None = None) -> str:
    lines = [ALERT_HEADER, "", f"*{ep['title']}*"]
    if eng_title:
        lines.append(f"EN: {eng_title}")
    if ep.get("air_time"):
        lines.append(f"Time: {ep['air_time']}")
    if ep.get("url"):
        lines.append(ep["url"])
    if ENABLE_CR_SEARCH_LINK:
        base_name = re.sub(r"\s*#\d+.*$", "", eng_title or ep["title"]).strip()
        q = urllib.parse.quote(base_name)
        lines.append(f"Crunchyroll: https://www.crunchyroll.com/search?q={q}")
    return "\n".join(lines)


def send_whatsapp(caption: str, thumb_url: str = "") -> bool:
    headers = {"X-Api-Key": WAHA_API_KEY, "Content-Type": "application/json"}
    if thumb_url:
        try:
            img = requests.get(thumb_url, headers={"User-Agent": "Mozilla/5.0"}, timeout=10)
            img.raise_for_status()
            ctype = img.headers.get("Content-Type", "image/jpeg").split(";")[0]
            b64 = base64.b64encode(img.content).decode("ascii")
            payload = {
                "session": WAHA_SESSION,
                "chatId": WA_TARGET_CHAT_ID,
                "caption": caption,
                "file": {
                    "mimetype": ctype,
                    "filename": "poster.jpg",
                    "data": b64,
                },
            }
            r = requests.post(f"{WAHA_URL}/api/sendImage", json=payload, headers=headers, timeout=20)
            if r.status_code in (200, 201):
                return True
            log.warning(f"sendImage failed ({r.status_code}): {r.text[:200]}")
        except Exception as e:
            log.warning(f"Thumbnail download/send failed, falling back to text: {e}")

    payload = {"session": WAHA_SESSION, "chatId": WA_TARGET_CHAT_ID, "text": caption}
    r = requests.post(f"{WAHA_URL}/api/sendText", json=payload, headers=headers, timeout=15)
    if r.status_code in (200, 201):
        return True
    log.error(f"sendText failed ({r.status_code}): {r.text[:200]}")
    return False


def main() -> None:
    dry_run = "--dry-run" in sys.argv
    test_alert = "--test-alert" in sys.argv
    conn = init_db()

    if test_alert:
        sample = {
            "title": "Test Anime Episode #1",
            "url": "https://www.livechart.me",
            "air_time": datetime.now(UK_TZ).strftime("%a %d %b, %H:%M %Z"),
        }
        caption = format_caption(sample, "Test Anime (English Title)")
        ok = send_whatsapp(caption)
        log.info(f"Test alert sent: {ok}")
        return

    if is_quiet_hours() and not dry_run:
        log.info(f"Quiet hours active ({QUIET_START}-{QUIET_END} UK). Holding alerts.")
        trim_log()
        return

    try:
        episodes = fetch_episodes()
    except Exception as e:
        fails = int(get_state(conn, "consecutive_failures", "0")) + 1
        set_state(conn, "consecutive_failures", str(fails))
        log.error(f"Feed fetch failed ({fails} in a row): {e}")
        if FAILURE_ALERT_ENABLED and fails == FAILURE_THRESHOLD and not dry_run:
            send_whatsapp(f"⚠️ Anime Monitor Alert\nFeed has failed {fails} times in a row:\n{e}")
        trim_log()
        return

    if not episodes and not DUB_KEYWORDS:
        fails = int(get_state(conn, "consecutive_failures", "0")) + 1
        set_state(conn, "consecutive_failures", str(fails))
        if FAILURE_ALERT_ENABLED and fails == FAILURE_THRESHOLD and not dry_run:
            send_whatsapp(f"⚠️ Anime Monitor Alert\nFeed returned 0 items for {fails} consecutive checks.")
    else:
        set_state(conn, "consecutive_failures", "0")

    log.info(f"Matched {len(episodes)} episodes from feed")
    sent = 0

    for ep in episodes:
        exists = conn.execute("SELECT 1 FROM seen WHERE id = ?", (ep["id"],)).fetchone()
        if exists:
            continue

        eng_title = lookup_english_title(ep["title"])
        caption = format_caption(ep, eng_title)
        log.info(f"NEW EPISODE: {ep['title']}" + (f" ({eng_title})" if eng_title else ""))

        if dry_run:
            log.info(f"[DRY RUN] Would send:\n{caption}")
            sent += 1
        else:
            if send_whatsapp(caption, ep.get("thumbnail", "")):
                sent += 1
            else:
                continue

        if not dry_run:
            conn.execute(
                "INSERT OR IGNORE INTO seen (id, title, seen_at) VALUES (?, ?, ?)",
                (ep["id"], ep["title"], datetime.now(timezone.utc).isoformat()),
            )
            conn.commit()

    log.info(f"Check complete. Notifications sent: {sent}")
    trim_log()


if __name__ == "__main__":
    main()
