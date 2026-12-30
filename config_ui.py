import curses
import os
import subprocess
import sys

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ENV_PATH = os.path.join(BASE_DIR, ".env")
LOG_PATH = os.path.join(BASE_DIR, "monitor.log")

FIELDS = [
    ("ALERT_HEADER", "Alert Header", "str", "New Anime Episode Aired!"),
    ("DUB_KEYWORDS", "Watchlist (comma-sep, empty=all)", "str", ""),
    ("EXCLUDE_KEYWORDS", "Blocklist (comma-sep)", "str", ""),
    ("ENABLE_ANILIST", "AniList English Titles", "bool", "1"),
    ("ENABLE_CR_SEARCH_LINK", "Include Crunchyroll Search Link", "bool", "1"),
    ("QUIET_HOURS_ENABLED", "Quiet Hours Enabled", "bool", "0"),
    ("QUIET_START", "Quiet Start (HH:MM UK)", "str", "23:30"),
    ("QUIET_END", "Quiet End (HH:MM UK)", "str", "07:00"),
    ("FAILURE_ALERT_ENABLED", "Self-Healing Failure Alerts", "bool", "1"),
    ("FAILURE_THRESHOLD", "Failure Alert Threshold (runs)", "str", "12"),
    ("MAX_LOG_LINES", "Max Log Lines", "str", "1000"),
    ("DEBUG", "Debug Logging", "bool", "0"),
    ("RSS_URL", "RSS Feed URL", "str", "https://www.livechart.me/feeds/episodes"),
    ("WA_TARGET_CHAT_ID", "WhatsApp Chat/Group ID", "str", ""),
]

ACTIONS = [
    ("SAVE", "[ Save .env ]"),
    ("TEST", "[ Send Test WhatsApp Alert ]"),
    ("DRY",  "[ Run Dry-Run Check ]"),
    ("LOGS", "[ View Last 20 Log Lines ]"),
    ("QUIT", "[ Quit ]"),
]


def load_env() -> dict:
    data = {}
    if os.path.exists(ENV_PATH):
        with open(ENV_PATH, "r", encoding="utf-8") as f:
            for line in f:
                s = line.strip()
                if not s or s.startswith("#") or "=" not in s:
                    continue
                k, v = s.split("=", 1)
                data[k.strip()] = v.strip()
    return data


def save_env(data: dict) -> None:
    existing_lines = []
    if os.path.exists(ENV_PATH):
        with open(ENV_PATH, "r", encoding="utf-8") as f:
            existing_lines = f.readlines()

    written = set()
    out = []
    for line in existing_lines:
        s = line.strip()
        if s and not s.startswith("#") and "=" in s:
            k = s.split("=", 1)[0].strip()
            if k in data:
                out.append(f"{k}={data[k]}\n")
                written.add(k)
                continue
        out.append(line if line.endswith("\n") else line + "\n")

    for k, v in data.items():
        if k not in written:
            out.append(f"{k}={v}\n")

    with open(ENV_PATH, "w", encoding="utf-8") as f:
        f.writelines(out)


def run_cmd_screen(stdscr, title: str, cmd: list[str] | None = None, text: str = "") -> None:
    stdscr.clear()
    h, w = stdscr.getmaxyx()
    stdscr.addstr(0, 0, title[: w - 1], curses.A_BOLD)
    stdscr.addstr(1, 0, ("-" * min(len(title) + 10, w - 1)))
    if cmd:
        try:
            res = subprocess.run(cmd, cwd=BASE_DIR, capture_output=True, text=True, timeout=30)
            output = (res.stdout or "") + (res.stderr or "")
        except Exception as e:
            output = str(e)
    else:
        output = text

    lines = output.splitlines()
    for i, line in enumerate(lines[-(h - 5):], start=2):
        if i >= h - 2:
            break
        stdscr.addstr(i, 0, line[: w - 1])
    stdscr.addstr(h - 1, 0, "Press any key to return...", curses.A_REVERSE)
    stdscr.refresh()
    stdscr.getch()


def prompt_edit(stdscr, label: str, current: str) -> str:
    h, w = stdscr.getmaxyx()
    curses.echo()
    curses.curs_set(1)
    stdscr.move(h - 2, 0)
    stdscr.clrtoeol()
    stdscr.addstr(h - 2, 0, f"{label}: "[: w - 1], curses.A_BOLD)
    stdscr.refresh()
    try:
        raw = stdscr.getstr(h - 2, min(len(label) + 2, w - 2), 200)
        val = raw.decode("utf-8", errors="ignore").strip()
    except Exception:
        val = current
    curses.noecho()
    curses.curs_set(0)
    return val


def main(stdscr) -> None:
    curses.curs_set(0)
    env = load_env()
    for k, _, _, default in FIELDS:
        env.setdefault(k, default)

    idx = 0
    total = len(FIELDS) + len(ACTIONS)
    status = "Use ↑/↓ to navigate, Enter to edit/toggle, s to Save, q to Quit"

    while True:
        stdscr.clear()
        h, w = stdscr.getmaxyx()
        stdscr.addstr(0, 0, "Anime Monitor Config UI", curses.A_BOLD)
        stdscr.addstr(1, 0, status[: w - 1])

        row = 3
        for i, (k, label, ftype, _) in enumerate(FIELDS):
            if row >= h - 3:
                break
            val = env.get(k, "")
            if ftype == "bool":
                display = "[ON]" if val.lower() in ("1", "true", "yes", "on") else "[OFF]"
            else:
                display = val if len(val) < 42 else val[:39] + "..."
            line = f"  {label:<34} : {display}"
            attr = curses.A_REVERSE if i == idx else curses.A_NORMAL
            stdscr.addstr(row, 0, line[: w - 1], attr)
            row += 1

        row += 1
        for j, (_, label) in enumerate(ACTIONS):
            if row >= h - 2:
                break
            pos = len(FIELDS) + j
            attr = curses.A_REVERSE if pos == idx else curses.A_NORMAL
            stdscr.addstr(row, 2, label[: w - 3], attr)
            row += 1

        stdscr.refresh()
        ch = stdscr.getch()

        if ch in (curses.KEY_UP, ord("k")):
            idx = (idx - 1) % total
        elif ch in (curses.KEY_DOWN, ord("j")):
            idx = (idx + 1) % total
        elif ch in (ord("q"), 27):
            break
        elif ch == ord("s"):
            save_env(env)
            status = "Saved to .env!"
        elif ch in (10, 13, curses.KEY_ENTER, ord(" ")):
            if idx < len(FIELDS):
                k, label, ftype, _ = FIELDS[idx]
                if ftype == "bool":
                    cur = env.get(k, "0").lower() in ("1", "true", "yes", "on")
                    env[k] = "0" if cur else "1"
                    status = f"Toggled {label} -> {'ON' if not cur else 'OFF'} (press s to save)"
                else:
                    env[k] = prompt_edit(stdscr, f"Edit {label} (Enter to clear)", env.get(k, ""))
                    status = f"Updated {label} (press s to save)"
            else:
                action = ACTIONS[idx - len(FIELDS)][0]
                if action == "SAVE":
                    save_env(env)
                    status = "Saved to .env!"
                elif action == "TEST":
                    save_env(env)
                    run_cmd_screen(stdscr, "Test Alert Output", [sys.executable, "monitor.py", "--test-alert"])
                elif action == "DRY":
                    save_env(env)
                    run_cmd_screen(stdscr, "Dry-Run Output", [sys.executable, "monitor.py", "--dry-run"])
                elif action == "LOGS":
                    txt = "No monitor.log yet."
                    if os.path.exists(LOG_PATH):
                        with open(LOG_PATH, "r", encoding="utf-8", errors="ignore") as f:
                            txt = "".join(f.readlines()[-20:])
                    run_cmd_screen(stdscr, "Recent Logs (monitor.log)", text=txt)
                elif action == "QUIT":
                    break


if __name__ == "__main__":
    curses.wrapper(main)
