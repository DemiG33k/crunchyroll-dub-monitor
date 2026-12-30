#!/usr/bin/env python3
import argparse
import logging
import os
import re
import sqlite3
import sys
import time
from datetime import datetime
from typing import Dict, List, Optional
from urllib.parse import urljoin

import requests
import xml.etree.ElementTree as ET
from dotenv import load_dotenv

load_dotenv()

# Logging setup
logging.basicConfig(
    level=logging.DEBUG if os.getenv("DEBUG", "1") == "1" else logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)
log = logging.getLogger("cr-dub-monitor")

# Config
DB_PATH = os.getenv("DB_PATH", "seen.db")
WA_PROVIDER = os.getenv("WA_PROVIDER", "waha").lower()
WAHA_URL = os.getenv("WAHA_URL", "http://localhost:3000").rstrip("/")
WAHA_SESSION = os.getenv("WAHA_SESSION", "default")
WA_TARGET_CHAT_ID = os.getenv("WA_TARGET_CHAT_ID", "")
GREEN_INSTANCE_ID = os.getenv("GREEN_INSTANCE_ID", "")
GREEN_API_TOKEN = os.getenv("GREEN_API_TOKEN", "")
POLL_INTERVAL = int(os.getenv("POLL_INTERVAL", "900"))
DUB_KEYWORDS = [
    k.strip().lower()
    for k in os.getenv("DUB_KEYWORDS", "english dub,dub,english audio").split(",")
    if k.strip()
]

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux aarch64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-GB,en;q=0.9",
}


def init_db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS seen_episodes (
            ep_id TEXT PRIMARY KEY,
            title TEXT,
            url TEXT,
            thumbnail TEXT,
            seen_at TEXT
        )
        """
    )
    conn.commit()
    return conn


def is_seen(conn: sqlite3.Connection, ep_id: str) -> bool:
    cur = conn.execute("SELECT 1 FROM seen_episodes WHERE ep_id = ?", (ep_id,))
    return cur.fetchone() is not None


def mark_seen(conn: sqlite3.Connection, ep: Dict[str, str]) -> None:
    conn.execute(
        """
        INSERT OR IGNORE INTO seen_episodes (ep_id, title, url, thumbnail, seen_at)
        VALUES (?, ?, ?, ?, ?)
        """,
        (
            ep["id"],
            ep["title"],
            ep["url"],
            ep.get("thumbnail", ""),
            datetime.utcnow().isoformat(),
        ),
    )
    conn.commit()


def is_dub_release(text: str) -> bool:
    if not DUB_KEYWORDS:
        return True
    lower = text.lower()
    # Explicitly catch "(English Dub)", "English Dub", "[Dub]", etc.
    for kw in DUB_KEYWORDS:
        if re.search(rf"\b{re.escape(kw)}\b", lower):
            return True
    return False


def fetch_calendar_html() -> List[Dict[str, str]]:
    """Scrapes the Crunchyroll simulcast calendar HTML page."""
    url = "https://www.crunchyroll.com/simulcastcalendar"
    log.debug(f"Fetching {url}")
    resp = requests.get(url, headers=HEADERS, timeout=20)
    resp.raise_for_status()

    soup = BeautifulSoup(resp.text, "html.parser")
    episodes: List[Dict[str, str]] = []

    # Crunchyroll calendar cards use article.release
    cards = soup.select("article.release")
    log.debug(f"Found {len(cards)} calendar cards")

    for card in cards:
        title_el = card.select_one("h1.season-name a") or card.select_one(".episode-name")
        link_el = card.select_one("a.available-episode-link") or card.select_one("a[href]")
        img_el = card.select_one("img.thumbnail") or card.select_one("img")
        ep_el = card.select_one("h1.episode-name") or card.select_one(".episode-number")
        time_el = card.select_one("time.available-time")

        show_title = title_el.get_text(" ", strip=True) if title_el else ""
        ep_text = ep_el.get_text(" ", strip=True) if ep_el else ""
        full_text = f"{show_title} {ep_text} {card.get_text(' ', strip=True)}"

        if not is_dub_release(full_text):
            continue

        href = urljoin(url, link_el["href"]) if link_el and link_el.get("href") else url
        thumb = ""
        if img_el:
            thumb = img_el.get("src") or img_el.get("data-src") or ""

        air_time = time_el.get_text(strip=True) if time_el else ""
        ep_id = href.rstrip("/").split("/")[-1] or f"{show_title}-{ep_text}"

        episodes.append(
            {
                "id": ep_id,
                "title": f"{show_title} - {ep_text}".strip(" -"),
                "url": href,
                "thumbnail": thumb,
                "air_time": air_time,
            }
        )

    log.info(f"Filtered {len(episodes)} dub episodes from calendar")
    return episodes


def fetch_rss_fallback() -> List[Dict[str, str]]:
    url = "https://www.livechart.me/feeds/episodes"
    log.debug(f"Fetching RSS: {url}")
    resp = requests.get(url, headers=HEADERS, timeout=20)
    resp.raise_for_status()
    root = ET.fromstring(resp.content)
    ns = {"media": "http://search.yahoo.com/mrss/"}
    episodes = []
    for item in root.findall("./channel/item"):
        title = (item.findtext("title") or "").strip()
        desc = (item.findtext("description") or "").strip()
        link = (item.findtext("link") or "").strip()
        guid = (item.findtext("guid") or link).strip()
        if not is_dub_release(f"{title} {desc}"):
            log.debug(f"Skipping non-dub: {title}")
            continue
        mt = item.find("media:thumbnail", ns)
        thumb = mt.attrib.get("url", "") if mt is not None else ""
        from email.utils import parsedate_to_datetime
        from zoneinfo import ZoneInfo
        raw_date = (item.findtext("pubDate") or "").strip()
        try:
            uk_time = parsedate_to_datetime(raw_date).astimezone(ZoneInfo("Europe/London")).strftime("%a %d %b, %H:%M %Z")
        except Exception:
            uk_time = raw_date
        episodes.append({"id": guid, "title": title, "url": link, "thumbnail": thumb, "air_time": uk_time})
    log.info(f"Filtered {len(episodes)} dub episodes from RSS")
    return episodes

def send_whatsapp_waha(caption: str, image_url: Optional[str]) -> bool:
    if not WA_TARGET_CHAT_ID:
        log.error("WA_TARGET_CHAT_ID is not set in .env")
        return False

    if image_url:
        endpoint = f"{WAHA_URL}/api/sendImage"
        import base64
        img_resp = requests.get(image_url, headers=HEADERS, timeout=15)
        img_resp.raise_for_status()
        b64 = base64.b64encode(img_resp.content).decode("utf-8")
        mime = img_resp.headers.get("Content-Type", "image/jpeg").split(";")[0]
        payload = {
            "session": WAHA_SESSION,
            "chatId": WA_TARGET_CHAT_ID,
            "file": {"mimetype": mime, "filename": "thumb.jpg", "data": b64},
            "caption": caption,
        }
    else:
        endpoint = f"{WAHA_URL}/api/sendText"
        payload = {
            "session": WAHA_SESSION,
            "chatId": WA_TARGET_CHAT_ID,
            "text": caption,
        }

    log.debug(f"POST {endpoint} -> {payload}")
    headers = {"X-Api-Key": os.getenv("WAHA_API_KEY", "")}; resp = requests.post(endpoint, json=payload, headers=headers, timeout=20)
    if resp.status_code in (200, 201):
        log.info("WhatsApp notification sent via WAHA")
        return True
    log.error(f"WAHA failed ({resp.status_code}): {resp.text}")
    return False


def send_whatsapp_greenapi(caption: str, image_url: Optional[str]) -> bool:
    if not (GREEN_INSTANCE_ID and GREEN_API_TOKEN and WA_TARGET_CHAT_ID):
        log.error("Green-API credentials or WA_TARGET_CHAT_ID missing in .env")
        return False

    base = f"https://api.green-api.com/waInstance{GREEN_INSTANCE_ID}"
    if image_url:
        endpoint = f"{base}/sendFileByUrl/{GREEN_API_TOKEN}"
        payload = {
            "chatId": WA_TARGET_CHAT_ID,
            "urlFile": image_url,
            "fileName": "thumbnail.jpg",
            "caption": caption,
        }
    else:
        endpoint = f"{base}/sendMessage/{GREEN_API_TOKEN}"
        payload = {
            "chatId": WA_TARGET_CHAT_ID,
            "message": caption,
        }

    log.debug(f"POST {endpoint}")
    headers = {"X-Api-Key": os.getenv("WAHA_API_KEY", "")}; resp = requests.post(endpoint, json=payload, headers=headers, timeout=20)
    if resp.status_code == 200:
        log.info("WhatsApp notification sent via Green-API")
        return True
    log.error(f"Green-API failed ({resp.status_code}): {resp.text}")
    return False


def notify(ep: Dict[str, str], dry_run: bool = False) -> bool:
    time_line = f"\nTime: {ep['air_time']}" if ep.get("air_time") else ""
    caption = f"New Crunchyroll Dub Released!\n\n*{ep['title']}*{time_line}\n{ep['url']}"
    thumb = ep.get("thumbnail") or None

    if dry_run:
        log.info(f"[DRY RUN] Would send:\n{caption}\nThumbnail: {thumb}")
        return True

    if WA_PROVIDER == "greenapi":
        return send_whatsapp_greenapi(caption, thumb)
    return send_whatsapp_waha(caption, thumb)


def run_check(conn: sqlite3.Connection, dry_run: bool = False) -> None:
    try:
        episodes = fetch_rss_fallback()
        if not episodes:
            log.warning("Calendar HTML returned 0 dubs (possible layout change/CF). Trying RSS fallback.")
            episodes = fetch_rss_fallback()
    except Exception as e:
        log.error(f"Error fetching calendar HTML: {e}. Trying RSS fallback.")
        try:
            episodes = fetch_rss_fallback()
        except Exception as e2:
            log.error(f"RSS fallback also failed: {e2}")
            return

    new_count = 0
    for ep in episodes:
        if is_seen(conn, ep["id"]):
            log.debug(f"Already seen: {ep['title']}")
            continue

        log.info(f"NEW DUB FOUND: {ep['title']}")
        if notify(ep, dry_run=dry_run):
            mark_seen(conn, ep)
            new_count += 1

    log.info(f"Check complete. New dub notifications sent: {new_count}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Crunchyroll Dub Calendar WhatsApp Monitor")
    parser.add_argument("--dry-run", action="store_true", help="Print alerts without sending WhatsApp messages")
    parser.add_argument("--loop", action="store_true", help="Run continuously every POLL_INTERVAL seconds")
    parser.add_argument("--test-alert", action="store_true", help="Send a test WhatsApp message with thumbnail")
    args = parser.parse_args()

    conn = init_db()

    if args.test_alert:
        test_ep = {
            "id": "test-001",
            "title": "Test Dub Episode (English Dub)",
            "url": "https://www.crunchyroll.com",
            "thumbnail": "https://picsum.photos/640/360.jpg",
            "air_time": "Now",
        }
        notify(test_ep, dry_run=args.dry_run)
        return

    if args.loop:
        log.info(f"Starting loop mode (interval={POLL_INTERVAL}s)")
        while True:
            run_check(conn, dry_run=args.dry_run)
            time.sleep(POLL_INTERVAL)
    else:
        run_check(conn, dry_run=args.dry_run)


if __name__ == "__main__":
    main()
