#!/usr/bin/env python3
import curses
import os
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Tuple

from dotenv import dotenv_values

BASE_DIR = Path(__file__).resolve().parent
ENV_PATH = BASE_DIR / ".env"
LOG_PATH = BASE_DIR / "dub_monitor.log"
MONITOR_SCRIPT = BASE_DIR / "cr_dub_monitor.py"

# (env_key, label, type: "str" | "bool")
FIELDS: List[Tuple[str, str, str]] = [
    ("ALERT_HEADER", "Alert Header", "str"),
    ("WATCHLIST", "Watchlist (comma-sep, empty=all)", "str"),
    ("BLOCKLIST", "Blocklist (comma-sep)", "str"),
    ("ANILIST_ENGLISH_TITLES", "AniList English Titles", "bool"),
    ("INCLUDE_CR_LINK", "Include Crunchyroll Search Link", "bool"),
    ("QUIET_HOURS_ENABLED", "Quiet Hours Enabled", "bool"),
    ("QUIET_START", "Quiet Start (HH:MM UK)", "str"),
    ("QUIET_END", "Quiet End (HH:MM UK)", "str"),
    ("SELF_HEALING_ALERTS", "Self-Healing Failure Alerts", "bool"),
    ("FAILURE_ALERT_THRESHOLD", "Failure Alert Threshold (runs)", "str"),
    ("MAX_LOG_LINES", "Max Log Lines", "str"),
    ("DEBUG_LOGGING", "Debug Logging", "bool"),
    ("ANIMESCHEDULE_URL", "Schedule / RSS URL", "str"),
    ("WHATSAPP_CHAT_ID", "WhatsApp Chat/Group ID", "str"),
]

DEFAULTS: Dict[str, str] = {
    "ALERT_HEADER": "New Anime Episode Aired!",
    "WATCHLIST": "",
    "BLOCKLIST": "",
    "ANILIST_ENGLISH_TITLES": "true",
    "INCLUDE_CR_LINK": "true",
    "QUIET_HOURS_ENABLED": "false",
    "QUIET_START": "23:30",
    "QUIET_END": "07:00",
    "SELF_HEALING_ALERTS": "true",
    "FAILURE_ALERT_THRESHOLD": "12",
    "MAX_LOG_LINES": "1000",
    "DEBUG_LOGGING": "false",
    "ANIMESCHEDULE_URL": "https://animeschedule.net/",
    "WHATSAPP_CHAT_ID": "120363415935067792@g.us",
}

ACTIONS = [
    ("save", "Save .env"),
    ("test_wa", "Send Test WhatsApp Alert"),
    ("dry_run", "Run Dry-Run Check"),
    ("logs", "View Last 20 Log Lines"),
    ("quit", "Quit"),
]


def is_true(val: str) -> bool:
    return str(val).strip().lower() in ("1", "true", "yes", "on")


def load_env() -> Dict[str, str]:
    existing = dict(dotenv_values(ENV_PATH)) if ENV_PATH.exists() else {}
    merged = {**DEFAULTS, **{k: str(v) for k, v in existing.items() if v is not None}}
    return merged


def save_env(values: Dict[str, str]) -> None:
    lines = []
    for k, v in values.items():
        # Preserve clean single-line formatting
        clean_v = str(v).replace("\n", " ")
        lines.append(f"{k}={clean_v}")
    ENV_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")


def show_popup(stdscr, title: str, text: str) -> None:
    lines = text.splitlines() or ["(no output)"]
    max_y, max_x = stdscr.getmaxyx()
    scroll = 0
    view_h = max(1, max_y - 5)

    while True:
        stdscr.clear()
        stdscr.addstr(0, 2, f"=== {title} ===", curses.A_BOLD)
        stdscr.addstr(1, 2, "Use ↑/↓ to scroll, any other key (q/Enter/Esc) to return")
        for i in range(view_h):
            idx = scroll + i
            if idx >= len(lines):
                break
            stdscr.addstr(3 + i, 2, lines[idx][: max_x - 4])
        stdscr.refresh()
        key = stdscr.getch()
        if key in (curses.KEY_UP, ord("k")) and scroll > 0:
            scroll -= 1
        elif key in (curses.KEY_DOWN, ord("j")) and scroll + view_h < len(lines):
            scroll += 1
        else:
            break


def prompt_edit(stdscr, label: str, current: str) -> str:
    max_y, max_x = stdscr.getmaxyx()
    curses.echo()
    curses.curs_set(1)
    y = min(max_y - 2, len(FIELDS) + len(ACTIONS) + 7)
    stdscr.move(y, 0)
    stdscr.clrtoeol()
    prompt = f"Edit {label} (Enter to confirm): "
    stdscr.addstr(y, 2, prompt[: max_x - 4], curses.A_BOLD)
    stdscr.refresh()
    try:
        raw = stdscr.getstr(y, min(2 + len(prompt), max_x - 10), max(20, max_x - len(prompt) - 6))
        new_val = raw.decode("utf-8").strip()
    except Exception:
        new_val = current
    curses.noecho()
    curses.curs_set(0)
    return new_val if new_val != "" or label.startswith("Watchlist") or label.startswith("Blocklist") else current


def run_test_whatsapp(values: Dict[str, str]) -> str:
    save_env(values)
    cmd = [
        sys.executable,
        "-c",
        (
            "import cr_dub_monitor as m; "
            "logger = m.setup_logging(); "
            "m.send_whatsapp_message('*cr-dub-monitor Test Alert*\\nWhatsApp integration is working!', logger, dry_run=False); "
            "print('OK: Test alert sent to ' + m.WHATSAPP_GROUP_ID)"
        ),
    ]
    res = subprocess.run(cmd, cwd=BASE_DIR, capture_output=True, text=True, timeout=30)
    out = (res.stdout + "\n" + res.stderr).strip()
    return out or f"Exit code {res.returncode}"


def run_dry_run(values: Dict[str, str]) -> str:
    save_env(values)
    res = subprocess.run(
        [sys.executable, str(MONITOR_SCRIPT), "--dry-run"],
        cwd=BASE_DIR,
        capture_output=True,
        text=True,
        timeout=60,
    )
    out = (res.stdout + "\n" + res.stderr).strip()
    return out or f"Exit code {res.returncode}"


def read_last_logs(n: int = 20) -> str:
    if not LOG_PATH.exists():
        return f"No log file found at {LOG_PATH} yet."
    lines = LOG_PATH.read_text(encoding="utf-8", errors="replace").splitlines()
    return "\n".join(lines[-n:]) if lines else "(log file is empty)"


def main(stdscr) -> None:
    curses.curs_set(0)
    stdscr.keypad(True)
    values = load_env()
    total_items = len(FIELDS) + len(ACTIONS)
    idx = 0
    status_msg = ""

    while True:
        stdscr.clear()
        max_y, max_x = stdscr.getmaxyx()

        stdscr.addstr(0, 2, "Anime Monitor Config UI", curses.A_BOLD)
        stdscr.addstr(1, 2, "Use ↑/↓ to navigate, Enter to edit/toggle, s to Save, q to Quit")

        row = 3
        for i, (key, label, ftype) in enumerate(FIELDS):
            if row >= max_y - 3:
                break
            val = values.get(key, "")
            display_val = "[ON]" if (ftype == "bool" and is_true(val)) else (
                "[OFF]" if ftype == "bool" else val
            )
            line = f"  {label:<35}: {display_val}"
            attr = curses.A_REVERSE if i == idx else curses.A_NORMAL
            stdscr.addstr(row, 2, line[: max_x - 4], attr)
            row += 1

        row += 1
        for j, (_, label) in enumerate(ACTIONS):
            if row >= max_y - 2:
                break
            item_idx = len(FIELDS) + j
            line = f"  [ {label} ]"
            attr = curses.A_REVERSE if item_idx == idx else curses.A_NORMAL
            stdscr.addstr(row, 2, line[: max_x - 4], attr)
            row += 1

        if status_msg and max_y > 2:
            stdscr.addstr(max_y - 1, 2, status_msg[: max_x - 4], curses.A_DIM)

        stdscr.refresh()
        ch = stdscr.getch()

        if ch in (curses.KEY_UP, ord("k")):
            idx = (idx - 1) % total_items
        elif ch in (curses.KEY_DOWN, ord("j")):
            idx = (idx + 1) % total_items
        elif ch in (ord("s"), ord("S")):
            save_env(values)
            status_msg = f"Saved settings to {ENV_PATH}"
        elif ch in (ord("q"), ord("Q")):
            break
        elif ch in (10, 13, curses.KEY_ENTER):
            if idx < len(FIELDS):
                key, label, ftype = FIELDS[idx]
                if ftype == "bool":
                    values[key] = "false" if is_true(values.get(key, "")) else "true"
                    status_msg = f"Toggled {label} -> {values[key]}"
                else:
                    values[key] = prompt_edit(stdscr, label, values.get(key, ""))
                    status_msg = f"Updated {label} (press 's' or Save .env to persist)"
            else:
                action_key, _ = ACTIONS[idx - len(FIELDS)]
                if action_key == "save":
                    save_env(values)
                    status_msg = f"Saved settings to {ENV_PATH}"
                elif action_key == "test_wa":
                    status_msg = "Sending test WhatsApp alert..."
                    stdscr.refresh()
                    out = run_test_whatsapp(values)
                    show_popup(stdscr, "Test WhatsApp Alert", out)
                    status_msg = "Test alert finished."
                elif action_key == "dry_run":
                    status_msg = "Running dry-run check..."
                    stdscr.refresh()
                    out = run_dry_run(values)
                    show_popup(stdscr, "Dry-Run Check Output", out)
                    status_msg = "Dry-run check finished."
                elif action_key == "logs":
                    show_popup(stdscr, "Last 20 Log Lines", read_last_logs(20))
                elif action_key == "quit":
                    break


if __name__ == "__main__":
    curses.wrapper(main)
