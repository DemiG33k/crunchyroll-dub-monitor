# Anime Release WhatsApp Monitor

A lightweight Python monitor designed for a Raspberry Pi that polls LiveChart.me for new anime episode releases and sends WhatsApp alerts (with base64-encoded poster thumbnails) via WAHA.

## Features

- **Live RSS Polling:** Uses LiveChart.me's live episode feed (bypassing stale/Cloudflare-blocked Crunchyroll RSS feeds).
- **WhatsApp Delivery via WAHA:** Downloads poster thumbnails locally and sends them as base64 payloads for reliable WEBJS rendering.
- **Watchlist & Blocklist:** Filter to specific shows with `DUB_KEYWORDS` (leave empty to receive all releases) or mute unwanted series with `EXCLUDE_KEYWORDS`.
- **AniList English Titles:** Optionally queries AniList's free GraphQL API to display English titles alongside Romaji titles.
- **Crunchyroll Search Links:** Appends a direct Crunchyroll search URL to each alert.
- **Quiet Hours:** Pauses outbound alerts during a configurable UK time window (`Europe/London`) without dropping episodes.
- **Self-Healing Failure Alerts:** Tracks consecutive errors or empty runs in SQLite (`seen.db`) and sends a single WhatsApp warning once `FAILURE_THRESHOLD` is reached.
- **Automatic Log Rotation:** Trims `monitor.log` to `MAX_LOG_LINES` to protect SD card space.
- **Interactive CLI Config UI:** Built-in `curses` terminal UI (`config_ui.py`) to edit `.env`, toggle features, view logs, and fire test alerts—zero extra dependencies.

## Setup

1. Clone the repo and create a virtual environment:
   git clone [https://github.com/DemiG33k/crunchyroll-dub-monitor.git](https://github.com/DemiG33k/crunchyroll-dub-monitor.git)
   cd crunchyroll-dub-monitor
   python3 -m venv venv
   source venv/bin/activate
   pip install requests python-dotenv

2. Create `.env` with your WAHA settings (or edit via `python config_ui.py`):
   WAHA_URL=http://localhost:3005
   WAHA_SESSION=default
   WAHA_API_KEY=your_api_key
   WA_TARGET_CHAT_ID=120363415935067792@g.us
   RSS_URL=[https://www.livechart.me/feeds/episodes](https://www.livechart.me/feeds/episodes)
   ALERT_HEADER=New Anime Episode Aired!
   ENABLE_ANILIST=1
   ENABLE_CR_SEARCH_LINK=1
   DUB_KEYWORDS=
   EXCLUDE_KEYWORDS=
   QUIET_HOURS_ENABLED=0
   QUIET_START=23:30
   QUIET_END=07:00
   FAILURE_ALERT_ENABLED=1
   FAILURE_THRESHOLD=12
   MAX_LOG_LINES=1000
   DEBUG=0

## Usage

- Open Config UI: `python config_ui.py` (`Up/Down` to navigate, `Enter`/`Space` to edit or toggle, `s` to save, `q` to quit)
- Dry-run (no WhatsApp sent): `python monitor.py --dry-run`
- Send test alert: `python monitor.py --test-alert`

## Cronjob (15-Minute Polling)

Add this to `crontab -e`:
*/15 * * * * cd $HOME/cr-dub-monitor && $HOME/cr-dub-monitor/venv/bin/python monitor.py >> $HOME/cr-dub-monitor/monitor.log 2>&1

## Notes

- **Group vs. Self-Messaging:** Targeting a WhatsApp group (`@g.us`) gives you a dedicated alert thread instead of messaging yourself (`@c.us`).
- **Database:** Seen episode IDs and failure counts are stored locally in `seen.db`.
