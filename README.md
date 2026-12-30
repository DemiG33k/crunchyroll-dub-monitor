# cr-dub-monitor

A lightweight Python monitor that scrapes [AnimeSchedule.net](https://animeschedule.net/) strictly for **Crunchyroll anime dub** releases and sends formatted alerts to a WhatsApp group via a self-hosted [WAHA](https://waha.devlike.pro/) Docker container.

Includes an interactive `curses` terminal UI (`config_ui.py`) for managing `.env` settings, running dry runs, sending test WhatsApp alerts, and viewing logs.

## Features

- **Dub-Only Filtering:** Parses the AnimeSchedule DOM directly for entries tagged `data-air-type="dub"` with a Crunchyroll stream link (`data-platform="crunchyroll"`), ignoring raw (`JPN`) and subbed (`SUB`) releases.
- **Delay Tracking:** Tracks episode status (`delayed` vs `ok`) in SQLite (`dub_monitor.db`) and re-alerts if a delayed dub flips back to airing.
- **UK Timezone Conversion:** Parses UTC ISO 8601 timestamps and converts them to `Europe/London` (GMT/BST).
- **URL Normalization:** Standardizes Crunchyroll links to `https://www.crunchyroll.com/...`.
- **Filtering & Quiet Hours:** Supports comma-separated `WATCHLIST` / `BLOCKLIST` filters and configurable UK quiet hours.
- **Self-Healing Alerts:** Tracks consecutive scrape failures and sends a WhatsApp alert when the failure threshold is reached.
- **Interactive CLI UI:** `config_ui.py` lets you edit `.env`, toggle options, trigger dry runs, send test WhatsApp messages, and tail the last 20 log lines.

## Setup

1. **Create and activate a virtual environment:**
   ```bash
   python3 -m venv venv
   source venv/bin/activate
   pip install requests beautifulsoup4 python-dotenv
   ```

2. **Configure `.env`:**
   Create a `.env` file in the project root (or use `python3 config_ui.py`):
   ```env
   ALERT_HEADER=New Anime Episode Aired!
   WATCHLIST=
   BLOCKLIST=
   INCLUDE_CR_LINK=true
   QUIET_HOURS_ENABLED=false
   QUIET_START=23:30
   QUIET_END=07:00
   SELF_HEALING_ALERTS=true
   FAILURE_ALERT_THRESHOLD=12
   MAX_LOG_LINES=1000
   DEBUG_LOGGING=false
   ANIMESCHEDULE_URL=https://animeschedule.net/

   # WhatsApp / WAHA
   WHATSAPP_CHAT_ID=your-group-id@g.us
   WHATSAPP_API_URL=http://localhost:3005/api/sendText
   WHATSAPP_API_KEY=your-waha-api-key
   WHATSAPP_SESSION=default
   ```

3. **Seed the database (first run only):**
   To avoid blasting all currently listed episodes to your WhatsApp group on the first live run, seed `dub_monitor.db` once:
   ```bash
   python3 -c "
   import cr_dub_monitor as m
   from datetime import datetime, timezone
   logger = m.setup_logging()
   conn = m.init_db()
   now = datetime.now(timezone.utc).isoformat()
   entries = m.fetch_crunchyroll_dubs(logger)
   for item in entries:
       conn.execute(
           'INSERT OR IGNORE INTO episodes (show_id, episode, title, status, air_time_utc, crunchyroll_url, notified_at) VALUES (?, ?, ?, ?, ?, ?, ?)',
           (item['show_id'], item['episode'], item['title'], item['status'], item['air_time_utc'], item['crunchyroll_url'], now)
       )
   conn.commit()
   print(f'Seeded {len(entries)} entries into {m.DB_PATH}')
   "
   ```

## Usage

- **Interactive Config UI:**
  ```bash
  python3 config_ui.py
  ```
- **Dry Run (prints alerts without sending or updating the DB):**
  ```bash
  python3 cr_dub_monitor.py --dry-run
  ```
- **Live Run:**
  ```bash
  python3 cr_dub_monitor.py
  ```

## Cron Scheduling

To check every 30 minutes:
```bash
echo "*/30 * * * * cd /home/demigeek/cr-dub-monitor && /home/demigeek/cr-dub-monitor/venv/bin/python3 cr_dub_monitor.py >> dub_monitor.log 2>&1" | crontab -
```

## Notes

- `.env`, `*.db`, `*.log`, `venv/`, and `__pycache__/` are gitignored to keep credentials and local state out of version control.
- Replaces the legacy LiveChart RSS monitor (`monitor.py`).