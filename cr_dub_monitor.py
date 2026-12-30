#!/usr/bin/env python3
import argparse
import logging
import os
import re
import sqlite3
import sys
from datetime import datetime, time, timezone
from pathlib import Path
from typing import Dict, List, Optional
from urllib.parse import urlparse, urlunparse
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

UK_TZ = ZoneInfo("Europe/London")
SCHEDULE_URL = os.getenv("ANIMESCHEDULE_URL", "https://animeschedule.net/")
DB_PATH = BASE_DIR / os.getenv("DB_FILE", "dub_monitor.db")
LOG_PATH = BASE_DIR / os.getenv("LOG_FILE", "dub_monitor.log")

# --- Config from your existing .env ---
ALERT_HEADER = os.getenv("ALERT_HEADER", "New Anime Episode Aired!").strip()
WATCHLIST = [
    x.strip().lower() for x in os.getenv("WATCHLIST", "").split(",") if x.strip()
]
BLOCKLIST = [
    x.strip().lower() for x in os.getenv("BLOCKLIST", "").split(",") if x.strip()
]
INCLUDE_CR_LINK = os.getenv("INCLUDE_CR_LINK", "true").lower() in ("1", "true", "yes", "on")

QUIET_HOURS_ENABLED = os.getenv("QUIET_HOURS_ENABLED", "false").lower() in ("1", "true", "yes", "on")
QUIET_START_STR = os.getenv("QUIET_START", "23:30").strip()
QUIET_END_STR = os.getenv("QUIET_END", "07:00").strip()

SELF_HEALING_ALERTS = os.getenv("SELF_HEALING_ALERTS", "true").lower() in ("1", "true", "yes", "on")
FAILURE_THRESHOLD = int(os.getenv("FAILURE_ALERT_THRESHOLD", "12"))
MAX_LOG_LINES = int(os.getenv("MAX_LOG_LINES", "1000"))
DEBUG_LOGGING = os.getenv("DEBUG_LOGGING", "false").lower() in ("1", "true", "yes", "on")

# --- WhatsApp bridge config ---
WHATSAPP_GROUP_ID = os.getenv("WHATSAPP_CHAT_ID", "120363415935067792@g.us").strip()
WHATSAPP_API_URL = os.getenv("WHATSAPP_API_URL", "http://localhost:3000/api/sendText").strip()
WHATSAPP_API_KEY = os.getenv("WHATSAPP_API_KEY", "").strip()
WHATSAPP_SESSION = os.getenv("WHATSAPP_SESSION", "default").strip()


def setup_logging() -> logging.Logger:
    level = logging.DEBUG if DEBUG_LOGGING else logging.INFO
    logger = logging.getLogger("cr-dub-monitor")
    logger.setLevel(level)
    logger.handlers.clear()

    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", "%Y-%m-%d %H:%M:%S")

    fh = logging.FileHandler(LOG_PATH, encoding="utf-8")
    fh.setFormatter(fmt)
    logger.addHandler(fh)

    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(fmt)
    logger.addHandler(sh)
    return logger


def trim_log_file(max_lines: int) -> None:
    if max_lines <= 0 or not LOG_PATH.exists():
        return
    try:
        lines = LOG_PATH.read_text(encoding="utf-8").splitlines()
        if len(lines) > max_lines:
            LOG_PATH.write_text("\n".join(lines[-max_lines:]) + "\n", encoding="utf-8")
    except Exception:
        pass


def init_db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS episodes (
            show_id TEXT NOT NULL,
            episode TEXT NOT NULL,
            title TEXT NOT NULL,
            status TEXT NOT NULL,
            air_time_utc TEXT NOT NULL,
            crunchyroll_url TEXT NOT NULL,
            notified_at TEXT,
            PRIMARY KEY (show_id, episode)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS meta (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        )
        """
    )
    conn.commit()
    return conn


def get_meta(conn: sqlite3.Connection, key: str, default: str = "0") -> str:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row[0] if row else default


def set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )
    conn.commit()


def normalize_cr_url(raw_href: str) -> str:
    url = "https:" + raw_href if raw_href.startswith("//") else raw_href
    parsed = urlparse(url)
    netloc = parsed.netloc.lower()
    if netloc == "crunchyroll.com":
        netloc = "www.crunchyroll.com"
    return urlunparse(("https", netloc, parsed.path, "", "", ""))


def parse_uk_time(hhmm: str) -> time:
    hh, mm = map(int, hhmm.split(":"))
    return time(hour=hh, minute=mm)


def in_quiet_hours(now_uk: Optional[datetime] = None) -> bool:
    if not QUIET_HOURS_ENABLED:
        return False
    now_uk = now_uk or datetime.now(UK_TZ)
    current = now_uk.time()
    start = parse_uk_time(QUIET_START_STR)
    end = parse_uk_time(QUIET_END_STR)
    if start <= end:
        return start <= current <= end
    return current >= start or current <= end


def matches_filters(title: str, route: str) -> bool:
    haystack = f"{title} {route}".lower()
    if BLOCKLIST and any(b in haystack for b in BLOCKLIST):
        return False
    if WATCHLIST and not any(w in haystack for w in WATCHLIST):
        return False
    return True


def fetch_crunchyroll_dubs(logger: logging.Logger) -> List[Dict]:
    headers = {"User-Agent": "Mozilla/5.0 (compatible; cr-dub-monitor/1.0)"}
    resp = requests.get(SCHEDULE_URL, headers=headers, timeout=20)
    resp.raise_for_status()

    soup = BeautifulSoup(resp.text, "html.parser")
    entries: List[Dict] = []

    for card in soup.select("div.timetable-column-show"):
        air_type = card.select_one("span.air-type-text")
        cr_link = card.select_one('a.stream-link[data-platform="crunchyroll"]')
        if not (air_type and air_type.get("data-air-type") == "dub" and cr_link):
            continue

        show_id = card.get("data-show-id", "").strip()
        route = card.get("data-route", "").strip()
        title_el = card.select_one("h2.show-title-bar")
        ep_el = card.select_one("span.show-episode")
        time_el = card.select_one("time.show-air-time[datetime]")

        if not (show_id and title_el and ep_el and time_el):
            logger.debug("Skipping incomplete card: show_id=%s route=%s", show_id, route)
            continue

        title = title_el.get_text(strip=True)
        episode = re.sub(r"\s+", " ", ep_el.get_text(strip=True))
        dt_utc_str = time_el["datetime"].strip()

        try:
            dt_utc = datetime.fromisoformat(dt_utc_str.replace("Z", "+00:00"))
            dt_uk = dt_utc.astimezone(UK_TZ)
        except ValueError:
            logger.debug("Invalid datetime '%s' for %s", dt_utc_str, title)
            continue

        status = "delayed" if "delayed-air" in card.get("class", []) else "ok"
        cr_url = normalize_cr_url(cr_link["href"])

        if not matches_filters(title, route):
            logger.debug("Filtered out: %s (%s)", title, episode)
            continue

        entries.append(
            {
                "show_id": show_id,
                "route": route,
                "title": title,
                "episode": episode,
                "status": status,
                "air_time_utc": dt_utc.isoformat(),
                "air_time_uk": dt_uk.strftime("%a %d %b %H:%M %Z"),
                "crunchyroll_url": cr_url,
            }
        )

    return entries


def send_whatsapp_message(text: str, logger: logging.Logger, dry_run: bool = False) -> bool:
    if dry_run:
        logger.info("[DRY-RUN] Would send to %s:\n%s", WHATSAPP_GROUP_ID, text)
        return True

    payload = {
        "chatId": WHATSAPP_GROUP_ID,
        "text": text,
        "session": WHATSAPP_SESSION,
    }
    headers = {"Content-Type": "application/json"}
    if WHATSAPP_API_KEY:
        headers["X-Api-Key"] = WHATSAPP_API_KEY

    resp = requests.post(WHATSAPP_API_URL, json=payload, headers=headers, timeout=15)
    resp.raise_for_status()
    logger.info("Sent WhatsApp alert to %s", WHATSAPP_GROUP_ID)
    return True


def format_alert(item: Dict, reason: str) -> str:
    tag = "Delayed -> Now Airing" if reason == "un-delayed" else (
        "Delayed" if item["status"] == "delayed" else "New Dub Episode"
    )
    lines = [
        f"*{ALERT_HEADER}*",
        f"*{item['title']}* — {item['episode']}",
        f"Status: {tag}",
        f"UK Time: {item['air_time_uk']}",
    ]
    if INCLUDE_CR_LINK:
        lines.append(f"Crunchyroll: {item['crunchyroll_url']}")
    return "\n".join(lines)


def run_check(dry_run: bool = False) -> None:
    logger = setup_logging()
    conn = init_db()

    try:
        entries = fetch_crunchyroll_dubs(logger)
        logger.info("Fetched %d matching Crunchyroll dub entries.", len(entries))
        set_meta(conn, "consecutive_failures", "0")
    except Exception as exc:
        failures = int(get_meta(conn, "consecutive_failures", "0")) + 1
        set_meta(conn, "consecutive_failures", str(failures))
        logger.error("Scrape failed (%d/%d): %s", failures, FAILURE_THRESHOLD, exc)

        if SELF_HEALING_ALERTS and failures == FAILURE_THRESHOLD and not dry_run:
            try:
                send_whatsapp_message(
                    f"*cr-dub-monitor Alert*\nFailed {failures} consecutive runs.\nLast error: {exc}",
                    logger,
                )
            except Exception as send_exc:
                logger.error("Failed to send failure alert: %s", send_exc)
        trim_log_file(MAX_LOG_LINES)
        return

    if in_quiet_hours() and not dry_run:
        logger.info("Inside quiet hours (%s-%s UK); skipping notifications this run.", QUIET_START_STR, QUIET_END_STR)
        trim_log_file(MAX_LOG_LINES)
        return

    now_iso = datetime.now(timezone.utc).isoformat()
    alerts_sent = 0

    for item in entries:
        row = conn.execute(
            "SELECT status FROM episodes WHERE show_id = ? AND episode = ?",
            (item["show_id"], item["episode"]),
        ).fetchone()

        reason: Optional[str] = None
        if row is None:
            reason = "new"
        elif row[0] == "delayed" and item["status"] == "ok":
            reason = "un-delayed"

        if reason:
            msg = format_alert(item, reason)
            try:
                send_whatsapp_message(msg, logger, dry_run=dry_run)
                alerts_sent += 1
                if not dry_run:
                    conn.execute(
                        """
                        INSERT INTO episodes (show_id, episode, title, status, air_time_utc, crunchyroll_url, notified_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(show_id, episode) DO UPDATE SET
                            title = excluded.title,
                            status = excluded.status,
                            air_time_utc = excluded.air_time_utc,
                            crunchyroll_url = excluded.crunchyroll_url,
                            notified_at = excluded.notified_at
                        """,
                        (
                            item["show_id"],
                            item["episode"],
                            item["title"],
                            item["status"],
                            item["air_time_utc"],
                            item["crunchyroll_url"],
                            now_iso,
                        ),
                    )
                    conn.commit()
            except Exception as exc:
                logger.error("Failed sending alert for %s %s: %s", item["title"], item["episode"], exc)
        else:
            logger.debug("No change: %s %s (%s)", item["title"], item["episode"], item["status"])

    logger.info("Run complete. Alerts sent: %d (dry_run=%s)", alerts_sent, dry_run)
    trim_log_file(MAX_LOG_LINES)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Crunchyroll Dub Monitor -> WhatsApp Group")
    parser.add_argument("--dry-run", action="store_true", help="Print alerts without sending or updating DB")
    args = parser.parse_args()
    run_check(dry_run=args.dry_run)
