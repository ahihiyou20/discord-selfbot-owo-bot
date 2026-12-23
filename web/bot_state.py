"""PATCH p08: the shared state between the bot (writes) and the dashboard (reads). Thread safe, no Flask, no bot import.

The bot pushes facts here (`update`, `update_many`, `set_counts`, `append_log`); the Flask app only calls `get_state()` /
`log_tail()`. Nothing ticks in here: the bot stores moments (epoch seconds) and the dashboard works out "remaining".

    bot_state.update("cowoncy", 35729778)
    bot_state.update_many(sleep_kind="sleep", sleep_until=time.time() + 600)
    bot_state.get_state()["state"]      # derived: starting|farming|sleeping|deep_sleep|paused|captcha|stopped
"""
import collections
import threading
import time

LOG_BUFFER_LINES = 1000

# the account is never shown, not even a part of it (same rule as the CLI banner)
MASKED_ACCOUNT = "██████...████"

_lock = threading.RLock()
_cond = threading.Condition(_lock)
_state = {}
_log = collections.deque(maxlen=LOG_BUFFER_LINES)     # (seq, text) of the lines the log file got in this run
_seq = 0

DEFAULTS = {
    "ready": False,
    "stopped": False,
    "started_at": None,           # epoch of the start of this run
    "stopped_at": None,
    "counts": {},                 # StateStore.session_counts(): hunt, battle, pray, inv, use, ...
    "cowoncy": None,              # the balance: the one copy (status line, dashboard and exit summary read it)
    "cowoncy_initial": None,      # p11: first balance of `owo cash` = start of the run; None before that
    "cowoncy_delta": None,        # p11: cowoncy - cowoncy_initial; None before the first check
    "cowoncy_low": False,         # p11: the balance is below 100 (LOW_COWONCY_BALANCE in core/bot.py)
    "reply_timeouts": 0,          # p11: commands without OwO's reply within reply_timeout_seconds (this run)
    "boss_joined": 0,
    "warnings": 0,
    "errors": 0,
    "paused_reasons": [],         # scheduler pause reasons (no_reply, captcha_detected, deep_sleep ...)
    "sleep_kind": None,           # None | "sleep" | "deep_sleep"
    "sleep_until": 0.0,
    "gems_enabled": True,
    "gems_active": [],
    "gems_wanted": [],
    "captcha_last_event": None,   # {"event": "detected" | "resolved" | "failed", "at": epoch}
    "autostop_minutes": 0,
    "autostop_deadline": 0.0,     # epoch
    "channel_id": None,
    "prefix": None,
    "info": [],                   # [(label, value)] of the CLI info block
    "log_file": None,             # full path of this run's log file
    "version": None,
    "dashboard_port": None,
    "dashboard_ip": None,         # p10: the address the dashboard shows; "0.0.0.0" = none could be detected
}

# p10: time the bot was NOT farming (starting, sleeping, deep sleep, paused, captcha) since the start of the run.
# Every change of state goes through update() / update_many(), which call _track_idle_locked(); nobody else reports it.
IDLE_STATES = ("starting", "sleeping", "deep_sleep", "paused", "captcha")
_clock = time.time                          # tests replace it
_idle = {"total": 0.0, "since": None}       # closed idle seconds; start of the open idle period (None = farming / stopped)


def reset():
    """Back to the start values (tests, and the first thing a run does)."""
    global _seq
    with _lock:
        _state.clear()
        for k, v in DEFAULTS.items():
            _state[k] = list(v) if isinstance(v, list) else (dict(v) if isinstance(v, dict) else v)
        _log.clear()
        _seq = 0
        _idle["total"], _idle["since"] = 0.0, None
        _cond.notify_all()


reset()


def _track_idle_locked():
    """Opens or closes the idle period after a change of state. The caller holds _lock. Nothing is counted before the
    run has its start time (set_run_info), and the open period ends at stopped_at when the bot stops."""
    now = _clock()
    state = derive_state(_state)
    if state == "stopped":
        if _idle["since"] is not None:
            end = float(_state.get("stopped_at") or now)
            _idle["total"] += max(0.0, end - _idle["since"])
            _idle["since"] = None
        return
    if _state.get("started_at") is None:
        return
    if state in IDLE_STATES:
        if _idle["since"] is None:
            _idle["since"] = now
    elif _idle["since"] is not None:
        _idle["total"] += max(0.0, now - _idle["since"])
        _idle["since"] = None


def update(key, value):
    with _lock:
        _state[key] = value
        _track_idle_locked()


def update_many(**values):
    with _lock:
        _state.update(values)
        _track_idle_locked()


def incr(key, amount=1):
    with _lock:
        _state[key] = int(_state.get(key) or 0) + amount
        return _state[key]


def set_counts(counts):
    """The per-command counters of this run (data/state.py session_counts)."""
    with _lock:
        _state["counts"] = dict(counts or {})


def derive_state(s):
    """The one word for the badge. Order matters: stopped > captcha > deep sleep > sleep > paused > farming."""
    if s.get("stopped"):
        return "stopped"
    reasons = [str(r) for r in (s.get("paused_reasons") or [])]
    if any(r.startswith("captcha") for r in reasons):
        return "captcha"
    if not s.get("ready"):
        return "starting"
    if s.get("sleep_kind") == "deep_sleep":
        return "deep_sleep"
    if s.get("sleep_kind") == "sleep":
        return "sleeping"
    if [r for r in reasons if r != "deep_sleep"]:
        return "paused"
    return "farming"


def get_state():
    """A copy of everything, plus the derived `state`."""
    with _lock:
        out = {k: (list(v) if isinstance(v, list) else (dict(v) if isinstance(v, dict) else v)) for k, v in _state.items()}
    out["state"] = derive_state(out)
    return out


def format_delta(delta):
    """p11: a change of the balance as the owner reads it: "-275", "+1,200", "0". None when there is no delta."""
    if delta is None:
        return None
    delta = int(delta)
    if delta == 0:
        return "0"
    return ("+" if delta > 0 else "-") + format(abs(delta), ",")


def idle_seconds(now=None):
    """Seconds the bot was not farming since the run started (p10), the open period included."""
    now = _clock() if now is None else now
    with _lock:
        total, since = _idle["total"], _idle["since"]
    if since is not None:
        total += max(0.0, now - since)
    return total


# ---- log lines (fed by core.log's dashboard handler, read by /api/logs and the SSE stream) ---------------------
def append_log(text):
    global _seq
    with _cond:
        _seq += 1
        _log.append((_seq, text))
        _cond.notify_all()
        return _seq


def log_seq():
    with _lock:
        return _seq


def log_tail(n=100):
    with _lock:
        items = list(_log)
    return [t for _s, t in items[-max(0, int(n)):]] if n else []


def wait_for_log(seq, timeout=15.0):
    """Block until a line newer than `seq` exists (or the timeout). Returns the new lines (maybe empty)."""
    with _cond:
        if _seq <= seq:
            _cond.wait(timeout)
        return [(s, t) for s, t in _log if s > seq]


# ---- one-time run info -------------------------------------------------------------------------------------------
def set_run_info(config, bot=None, max_runtime=None, started_at=None):
    """Static facts of this run, taken from the same source as the CLI info block (never the token)."""
    info = []
    try:
        from core.banner import info_lines, discum_version
        info = [[label, value] for label, value in info_lines(config, bot, max_runtime)]
        version = discum_version()
    except Exception:
        version = None
    update_many(
        started_at=started_at if started_at is not None else time.time(),
        channel_id=str(getattr(config, "channel", "") or ""),
        prefix=str(getattr(config, "command_prefix", "") or ""),
        gems_enabled=(getattr(config, "gems_enabled", None) == "YES"),
        info=info,
        version=version,
    )
