"""Preview the Stydis web dashboard with fake data.

    python preview_dashboard.py                  # http://127.0.0.1:7270, opens the browser
    python preview_dashboard.py --port 8080      # another port
    python preview_dashboard.py --no-browser     # only print the address

The dashboard runs on loopback with simulated data. Changes to demo settings are kept in memory for this run.
"""

import argparse
import copy
import logging
import random
import sys
import threading
import time
import webbrowser

from data.config import CONFIG_SCHEMA, schema_index, validate_value
from web import bot_state
from web.server import _make_server, create_app

DEFAULT_PORT = 7270


# ---- fake data -------------------------------------------------------------------------------------------------------

# The info block: the same labels as core/banner.py (the page reads gems, sleep, deep, captcha from them) plus four
# extra rows, which the page shows as chips.
INFO_ROWS = [
    ("account", bot_state.MASKED_ACCOUNT + " (redacted)"),
    ("channel", "1234567890123456789"),
    ("prefix", "owo (short commands)"),
    ("gems", "hunt, empower, lucky"),
    ("sleep", "work 7-19 min, break 4-17 min"),
    ("deep", "off"),
    ("autostop", "120 min"),
    ("captcha", "auto"),
    ("Discum", "1.4.1-stydis"),
    ("Python", "3.11.9"),
    ("OS", "Windows 11"),
    ("Mode", "Preview"),
]

# (state, seconds): the state cycler's plan, repeated forever.
STATE_PLAN = (
    ("farming", 20),
    ("sleeping", 25),
    ("farming", 20),
    ("deep_sleep", 30),
    ("farming", 20),
    ("captcha", 15),
    ("farming", 20),
    ("paused", 15),
)

# (level, component, text, extra counter). Components are the names the bot's loggers use (core/*.py get_logger).
LOG_TEMPLATES = (
    ("INFO", "sender", "sent: owo hunt", None),
    ("INFO", "replies", "hunt: {n} animals caught", None),
    ("INFO", "sender", "sent: owo battle", None),
    ("INFO", "replies", "battle: won +{c} cowoncy", None),
    ("INFO", "sender", "sent: owo pray", None),
    ("INFO", "replies", "pray: blessed by user#1234", None),
    ("WARNING", "replies", "reply timeout: owo hunt ({r} s)", "reply_timeouts"),
    ("INFO", "events", "gems: hunt gem active (tier {t})", None),
    ("INFO", "events", "guild boss appeared, joining (chance {p}%)", None),
    ("INFO", "events", "guild boss: joined successfully", None),
    ("DEBUG", "sender", "cooldown {s:.1f} s before the next command", None),
    ("ERROR", "bot", "websocket reconnecting (attempt {a})", None),
    ("INFO", "bot", "websocket connected", None),
    ("INFO", "events", "inventory: {b} lootboxes, {k} crate", None),
    ("INFO", "events", "sell: sold all animals (+{c} cowoncy)", None),
    ("INFO", "sender", "sent: owo daily", None),
    ("INFO", "replies", "daily reward claimed (+{c} cowoncy)", None),
    ("DEBUG", "channels", "channel check ok", None),
    ("INFO", "events", "lucky gem used (tier {t})", None),
    ("WARNING", "sender", "slow send: {s:.1f} s", None),
)

# A healthy run shows few warnings and very few errors: the live feed draws them less often (the counts follow the lines).
LOG_WEIGHTS = tuple(0.1 if level == "WARNING" else 0.03 if level == "ERROR" else 1.0
                    for level, _component, _text, _counter in LOG_TEMPLATES)


def _fill(text):
    return text.format(
        n=random.randint(1, 5), c=random.randint(20, 400), t=random.randint(1, 3), r=10,
        s=random.uniform(2.0, 8.0), a=random.randint(1, 3), b=random.randint(1, 5),
        k=random.randint(0, 2), p=random.choice((50, 80, 100)),
    )


def _line(stamp, level, component, text):
    # the layout of core/log.py's file and dashboard lines: "date time | LEVEL | component | message"
    return "%s | %-7s | %s | %s" % (stamp, level, component, text)


def emit(level, component, text, counter=None):
    """One live log line. Warnings and errors are counted the way the bot's dashboard handler counts them."""
    bot_state.append_log(_line(time.strftime("%Y-%m-%d %H:%M:%S"), level, component, text))
    if level == "WARNING":
        bot_state.incr("warnings")
    elif level in ("ERROR", "CRITICAL"):
        bot_state.incr("errors")
    if counter:
        bot_state.incr(counter)


def populate_fake_data(port):
    """The start-up state of the preview: about one hour of farming with a few numbers worth looking at."""
    bot_state.reset()
    now = time.time()
    bot_state.update_many(
        ready=True,
        stopped=False,
        started_at=now - 3723,                       # 1h 2m of uptime
        stopped_at=None,
        cowoncy=35729778,
        cowoncy_initial=35700000,
        cowoncy_delta=29778,
        cowoncy_low=False,
        reply_timeouts=2,
        boss_joined=7,
        warnings=3,
        errors=1,
        paused_reasons=[],
        sleep_kind=None,
        sleep_until=0.0,
        gems_enabled=True,
        gems_active=["hunt", "empower", "lucky"],
        gems_wanted=["hunt", "empower", "lucky"],
        captcha_last_event={"event": "resolved", "at": now - 1800},
        autostop_minutes=120,
        autostop_deadline=now + 4077,
        channel_id="123456789",
        prefix="owo ",
        info=list(INFO_ROWS),
        log_file=None,                               # no file: the terminal reads the in-memory log
        dashboard_port=port,
        dashboard_ip="127.0.0.1",
    )
    bot_state.set_counts({"hunt": 847, "battle": 423, "pray": 61, "use": 12, "inv": 8})


def seed_log_history():
    """Start-up lines: the first 15 templates in order, so the terminal shows every level from the start (a warning
    at line 7, an error at line 12). The start-up counts already include them, so none is counted."""
    now = time.time()
    for i, (level, component, template, _counter) in enumerate(LOG_TEMPLATES[:15]):
        stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now - (15 - i) * 3))
        bot_state.append_log(_line(stamp, level, component, _fill(template)))


def bump_counts():
    """On every state change: 1-5 more hunts and battles, and 10-50 more cowoncy (balance and delta move together)."""
    state = bot_state.get_state()
    counts = dict(state.get("counts") or {})
    counts["hunt"] = int(counts.get("hunt", 0)) + random.randint(1, 5)
    counts["battle"] = int(counts.get("battle", 0)) + random.randint(1, 5)
    bot_state.set_counts(counts)
    gain = random.randint(10, 50)
    bot_state.update_many(
        cowoncy=int(state.get("cowoncy") or 0) + gain,
        cowoncy_delta=int(state.get("cowoncy_delta") or 0) + gain,
    )


def enter_state(name, seconds, previous):
    """Sets the fields the real bot sets for `name`, logs the change, and bumps the numbers."""
    if previous is None:
        return                                   # the first "farming" is the start-up state (populate_fake_data)
    now = time.time()
    if name == "farming":
        fields = {"sleep_kind": None, "sleep_until": 0.0, "paused_reasons": []}
        if previous == "captcha":
            fields["captcha_last_event"] = {"event": "resolved", "at": now}
            emit("INFO", "events", "captcha resolved, automation resumed")
        elif previous in ("sleeping", "deep_sleep"):
            emit("INFO", "scheduler", "farming resumed")
        elif previous == "paused":
            emit("INFO", "replies", "replies are back, farming resumed")
    elif name == "sleeping":
        fields = {"sleep_kind": "sleep", "sleep_until": now + seconds, "paused_reasons": []}
        emit("INFO", "scheduler", "sleep break: %d s" % seconds)
    elif name == "deep_sleep":
        fields = {"sleep_kind": "deep_sleep", "sleep_until": now + seconds, "paused_reasons": []}
        emit("INFO", "scheduler", "deep sleep: %d s" % seconds)
    elif name == "captcha":
        fields = {
            "sleep_kind": None,
            "sleep_until": 0.0,
            "paused_reasons": ["captcha_detected"],
            "captcha_last_event": {"event": "detected", "at": now},
        }
        emit("WARNING", "events", "captcha detected, automation paused")
    else:  # "paused"
        fields = {"sleep_kind": None, "sleep_until": 0.0, "paused_reasons": ["no_reply"]}
        emit("WARNING", "replies", "no reply from OwO, paused for %d s" % seconds, "reply_timeouts")
    bot_state.update_many(**fields)
    bump_counts()


def state_cycler():
    """Daemon thread: walks through STATE_PLAN forever."""
    previous = None
    while True:
        for name, seconds in STATE_PLAN:
            enter_state(name, seconds, previous)
            previous = name
            time.sleep(seconds)


def log_feeder():
    """Daemon thread: one fake log line every 1-4 seconds."""
    while True:
        time.sleep(random.uniform(1.0, 4.0))
        level, component, template, counter = random.choices(LOG_TEMPLATES, weights=LOG_WEIGHTS)[0]
        emit(level, component, _fill(template), counter)


# ---- in-memory settings ------------------------------------------------------------------------------------------------

class _PreviewConfig:
    """Supply the configuration interface used by the dashboard's settings guard."""

    def get(self, key, default=None):
        return default


class FakeSettingsEditor:
    """Validate and retain demo settings for the lifetime of the preview."""

    def __init__(self):
        self.config = _PreviewConfig()
        self._values = {}
        self._schema = schema_index()
        self._lock = threading.Lock()

    def payload(self):
        with self._lock:
            values = self._values.copy()
        sections = []
        for section in CONFIG_SCHEMA:
            keys = []
            for meta in section["keys"]:
                item = copy.deepcopy(meta)
                item["value"] = copy.deepcopy(values.get(meta["key"], meta["default"]))
                keys.append(item)
            sections.append({"section": section["section"], "keys": keys})
        return sections

    def apply(self, changes):
        errors = []
        for key, value in changes.items():
            meta = self._schema.get(key)
            if meta is None:
                errors.append("Unknown demo setting: %s" % key)
                continue
            error = validate_value(key, value, meta)
            if error:
                errors.append(error)
        if errors:
            return False, errors, [], []
        with self._lock:
            self._values.update(copy.deepcopy(changes))
        return True, [], sorted(changes), ["stored for this preview session"]


def create_preview_app():
    app = create_app(settings=FakeSettingsEditor())
    app.config.update(STYDIS_PREVIEW=True, TRUSTED_HOSTS=["localhost", "127.0.0.1"])
    return app


# ---- main ----------------------------------------------------------------------------------------------------------

def main(argv=None):
    try:
        sys.stdout.reconfigure(line_buffering=True)
    except (AttributeError, ValueError):
        pass
    parser = argparse.ArgumentParser(description="Preview the Stydis web dashboard with fake data (no bot, no Discord).")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="localhost port (default %d)" % DEFAULT_PORT)
    parser.add_argument("--no-browser", action="store_true", help="do not open the browser")
    args = parser.parse_args(argv)
    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")

    logging.getLogger("werkzeug").setLevel(logging.WARNING)
    app = create_preview_app()
    try:
        server = _make_server("127.0.0.1", args.port, app)
    except OSError as exc:
        print("Cannot start the preview on port %d: %s" % (args.port, exc))
        print("Stop the process using this port, or choose another port with --port N.")
        return 1

    populate_fake_data(args.port)
    seed_log_history()
    threading.Thread(target=state_cycler, name="preview-states", daemon=True).start()
    threading.Thread(target=log_feeder, name="preview-logs", daemon=True).start()

    url = "http://127.0.0.1:%d" % args.port
    print("=" * 60)
    print("  STYDIS DASHBOARD PREVIEW")
    print("  %s" % url)
    print("  Simulated data. Demo settings are kept in memory for this run.")
    print("  Press Ctrl+C to stop")
    print("=" * 60)

    if not args.no_browser:
        opener = threading.Timer(1.0, webbrowser.open, args=(url,))
        opener.daemon = True
        opener.start()

    try:
        server.serve_forever()            # werkzeug returns on Ctrl+C (it swallows KeyboardInterrupt itself)
    finally:
        server.server_close()
        print("Stopped.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
