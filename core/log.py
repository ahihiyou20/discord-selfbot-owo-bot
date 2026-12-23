"""Central logging for the bot.

Three outputs, ONE logging system:
  * logs/bot_YYYY-MM-DD_HHMMSS.log - one file per run (p08), full detail (date, level, component, DEBUG when configured),
                    secrets redacted. logs/latest.txt holds the name of the current file.
  * console       - compact fixed-column lines `HH:MM:SS LEVEL tag  message` (see ConsoleFormatter), colours via ANSI.
  * dashboard     - the same lines as the file go to web.bot_state (live log viewer), through the same RedactFilter.

Usage:
    from core.log import setup_logging, get_logger, cli
    setup_logging("INFO")
    log = get_logger("scheduler")      # internal / diagnostic: file always, console only warnings+ (or INFO when cli.verbose)
    ui = cli("hunt")                   # owner-facing line: always on the console
    ui.sent("owo hunt", "queue 0.4s")  # 18:30:45 INFO  hunt  owo hunt                       queue 0.4s
    ui.ok("claimed")                   # 18:30:46 INFO  hunt  claimed
"""
import logging
import logging.handlers
import os
import re
import sys
import threading
import time
import traceback

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOG_DIR = os.path.join(BASE_DIR, "logs")
LOG_PREFIX = "bot_"                                  # p08: logs/bot_2026-11-14_035700.log
_RUN_LOG_RE = re.compile(r"^bot_(\d{4}-\d\d-\d\d_\d{6})(?:_(\d+))?\.log$")
ROOT_NAME = "owo"
CLI_PREFIX = ROOT_NAME + ".cli."
REDACTED = "<redacted>"

# Discord user tokens: base64(id) . timestamp . hmac   (+ legacy "mfa." tokens)
_TOKEN_RE = re.compile(
    r"mfa\.[A-Za-z0-9_-]{80,}"
    r"|[A-Za-z0-9_-]{23,32}\.[A-Za-z0-9_-]{6,8}\.[A-Za-z0-9_-]{25,}"
)
_WEBHOOK_RE = re.compile(
    r"https?://(?:[\w-]+\.)?discord(?:app)?\.com/api(?:/v\d+)?/webhooks/\d+/[\w-]+",
    re.IGNORECASE,
)

# Phase 5 (audit G-16): SHAPE masks, applied before the literal-secret pass so a key that was
# never registered (e.g. printed by third-party code or a traceback) cannot reach a log line.
# Every value pattern requires a token-like run (>= 6 chars) so prose such as "apikey= not set"
# is left untouched.
_CP_KEY_RE = re.compile(r"\bCP_[A-Za-z0-9]{8,}\b")
_NONECAP_KEY_RE = re.compile(r"\bnc_(?:live|test)_[A-Za-z0-9_\-]{8,}")      # NoneCap keys: nc_live_ + 32 base64url chars
_BEARER_RE = re.compile(r"(Authorization:\s*Bearer\s+)\S+", re.IGNORECASE)
_APIKEY_QUERY_RE = re.compile(r"\bapikey\s*=\s*([A-Za-z0-9._\-]{6,})", re.IGNORECASE)
_API_KEY_EQ_RE = re.compile(r"\bapi_key\s*=\s*([A-Za-z0-9._\-]{6,})", re.IGNORECASE)
_API_KEY_JSON_RE = re.compile(r'("api_key"\s*:\s*")([^"]{6,})(")')

_secrets = set()
_secrets_lock = threading.RLock()
ERROR_HOOK = None   # p12: callable(count, message) for every ERROR line; core/webhook.configure sets it (error spike)


def register_secret(value, min_length=6):
    """Add a literal value that must never reach any log handler. Values shorter than `min_length` are skipped (6 by
    default, so short words are not redacted everywhere; the dashboard password passes 1, see register_secrets_from_config)."""
    if isinstance(value, str):
        value = value.strip()
        if len(value) >= min_length:
            with _secrets_lock:
                _secrets.add(value)


def register_secrets_from_config(config):
    """Collect token / captcha API key / webhook URLs from a loaded Config."""
    try:
        register_secret(getattr(config, "token", None))
        captcha = config.get("captcha", {}) or {}
        if isinstance(captcha, dict):
            register_secret(captcha.get("api_key"))
            register_secret(captcha.get("webhook_url"))      # p05b (the pattern below also catches standard URLs)
        webhook = config.get("webhook", {}) or {}
        if isinstance(webhook, dict):
            for v in webhook.values():
                register_secret(v)
        # p17: the dashboard password, even when it is short (every occurrence in a log line is then replaced)
        register_secret(config.get("dashboard.password", ""), min_length=1)
    except Exception:  # never let logging setup break startup
        pass


def redact(text):
    if not isinstance(text, str) or not text:
        return text
    # Phase 5: shape masks first (they catch keys that were never registered) ...
    text = _BEARER_RE.sub(lambda m: m.group(1) + REDACTED, text)
    text = _API_KEY_JSON_RE.sub(lambda m: m.group(1) + REDACTED + m.group(3), text)
    text = _APIKEY_QUERY_RE.sub("apikey=" + REDACTED, text)
    text = _API_KEY_EQ_RE.sub("api_key=" + REDACTED, text)
    text = _CP_KEY_RE.sub(REDACTED, text)
    text = _NONECAP_KEY_RE.sub(REDACTED, text)
    # ... then the literal secrets (Phase 0 behaviour, unchanged) ...
    # snapshot under the lock: another thread may register a secret while this one iterates
    with _secrets_lock:
        secrets_snapshot = tuple(_secrets)
    # longest first so a secret that contains another one is fully removed
    for s in sorted(secrets_snapshot, key=len, reverse=True):
        if s in text:
            text = text.replace(s, REDACTED)
    text = _WEBHOOK_RE.sub(REDACTED, text)
    text = _TOKEN_RE.sub(REDACTED, text)
    return text


class RedactFilter(logging.Filter):
    """Replaces secrets in the message, its args, tracebacks and stack info."""

    def filter(self, record):
        try:
            msg = record.getMessage()
        except Exception:
            msg = str(record.msg)
        record.msg = redact(msg)
        record.args = ()
        if record.exc_info and not record.exc_text:
            try:
                record.exc_text = "".join(traceback.format_exception(*record.exc_info)).rstrip()
            except Exception:
                record.exc_text = "<unprintable traceback>"
        if record.exc_text:
            record.exc_text = redact(record.exc_text)
        if record.stack_info:
            record.stack_info = redact(record.stack_info)
        return True


# --------------------------------------------------------------------------------------------
# counters (warnings / errors of this run, shown in the session summary)
# --------------------------------------------------------------------------------------------
COUNTS = {"warning": 0, "error": 0}
_counts_lock = threading.Lock()


class NoFileFilter(logging.Filter):
    """Console-only records (cli lines that duplicate a detailed file line, '(repeated N times)')."""

    def filter(self, record):
        return not getattr(record, "console_only", False)


class CountFilter(logging.Filter):
    def filter(self, record):
        if record.name == ROOT_NAME or record.name.startswith(ROOT_NAME + "."):
            with _counts_lock:
                if record.levelno >= logging.ERROR:
                    COUNTS["error"] += 1
                elif record.levelno >= logging.WARNING:
                    COUNTS["warning"] += 1
        return True


# --------------------------------------------------------------------------------------------
# p08: per-run log file, retention, dashboard feed
# --------------------------------------------------------------------------------------------
_current_log_file = None      # the file the handlers write now
_run_log_file = None          # this process's own per-run file (a second setup_logging() call reuses it)


def run_log_path(start=None, directory=None):
    """logs/bot_YYYY-MM-DD_HHMMSS.log for a run that started at `start` (epoch). A second run in the same second gets _2, _3..."""
    directory = directory or LOG_DIR
    stamp = time.strftime("%Y-%m-%d_%H%M%S", time.localtime(start if start is not None else time.time()))
    path = os.path.join(directory, "%s%s.log" % (LOG_PREFIX, stamp))
    n = 2
    while os.path.exists(path):
        path = os.path.join(directory, "%s%s_%d.log" % (LOG_PREFIX, stamp, n))
        n += 1
    return path


def current_log_file():
    return _current_log_file


def _run_log_key(name):
    m = _RUN_LOG_RE.match(name)
    return (m.group(1), int(m.group(2) or 1)) if m else None


def apply_log_retention(max_files, directory=None, keep=None):
    """Delete the OLDEST per-run log files (by the timestamp in the file NAME, not the mtime) until at most `max_files`
    remain, the current run's file included. 0 (or less) = keep everything. Other files in logs/ (the old bot.log,
    latest.txt) are never touched. Returns the list of deleted file names."""
    directory = directory or LOG_DIR
    keep = os.path.abspath(keep or _current_log_file or "")
    try:
        limit = int(max_files)
    except (TypeError, ValueError):
        return []
    if limit <= 0:
        return []
    try:
        names = [n for n in os.listdir(directory) if _run_log_key(n)]
    except OSError:
        return []
    names.sort(key=_run_log_key)
    removed = []
    excess = len(names) - limit
    for name in names:
        if excess <= 0:
            break
        path = os.path.abspath(os.path.join(directory, name))
        if path == keep:
            continue
        try:
            os.remove(path)
            removed.append(name)
            excess -= 1
        except OSError:
            pass          # still open in another window, read-only ...: leave it
    return removed


def write_latest(log_path):
    """logs/latest.txt = the name of the current log file (no symlink: those need admin rights on Windows)."""
    try:
        with open(os.path.join(os.path.dirname(log_path), "latest.txt"), "w", encoding="utf-8") as f:
            f.write(os.path.basename(log_path) + "\n")
    except OSError:
        pass


class DashboardHandler(logging.Handler):
    """Feeds web.bot_state with the lines the log file gets (same filters, same format) and counts warnings / errors."""

    def emit(self, record):
        try:
            from web import bot_state
            bot_state.append_log(self.format(record))
            if record.name == ROOT_NAME or record.name.startswith(ROOT_NAME + "."):
                if record.levelno >= logging.ERROR:
                    count = bot_state.incr("errors")
                    hook = ERROR_HOOK             # p12: the webhook error-spike check (its own errors are not raised)
                    if hook is not None:
                        hook(count, record.getMessage())
                elif record.levelno >= logging.WARNING:
                    bot_state.incr("warnings")
        except Exception:
            pass          # the dashboard must never break logging


# --------------------------------------------------------------------------------------------
# file format
# --------------------------------------------------------------------------------------------
_RESET = "\033[0m"


class _FileFormatter(logging.Formatter):
    """HH:MM:SS | LEVEL | component | message   (file also gets the date in front)"""

    def __init__(self):
        super().__init__("%(asctime)s | %(levelname)s | %(component)s | %(message)s", "%Y-%m-%d %H:%M:%S")

    def format(self, record):
        name = record.name
        comp = name[len(ROOT_NAME) + 1:] if name.startswith(ROOT_NAME + ".") else name
        if comp.startswith("cli."):
            comp = comp[4:]
        record.component = comp
        orig = record.levelname
        record.levelname = orig.ljust(7)
        try:
            return super().format(record)
        finally:
            record.levelname = orig


# --------------------------------------------------------------------------------------------
# console format
# --------------------------------------------------------------------------------------------
_DIM = "\033[2m"
KINDS = ("sent", "ok", "info", "warn", "err", "sleep")      # CliLogger kinds (the console shows the level, not the kind)
TAG_WIDTH = 5
REPEAT_SECONDS = 300.0

# p06: colours of the console level column
LEVEL_COLORS = {"DEBUG": "\033[90m", "INFO ": "\033[92m", "WARN ": "\033[93m", "ERROR": "\033[91m", "CRIT ": "\033[41;97m"}

# logger / component name -> tag of at most TAG_WIDTH characters
SHORT_TAGS = {
    "transport": "send", "sender": "send", "events": "event", "event": "event", "gateway": "gate", "startup": "gate",
    "scheduler": "sched", "replies": "reply", "channels": "chan", "autostop": "stop", "config": "cfg",
    "webhook": "hook", "battle": "battl", "weapons": "weap", "lootbox": "lootb", "system": "sys", "commands": "cmd",
    "captcha": "capt", "owo_parsers": "parse", "client_profile": "prof",
}
_PACKAGE_PREFIXES = (ROOT_NAME, "cli", "core", "modules", "data", "utils")


def short_tag(name):
    """`owo.cli.hunt`, `core.transport`, `modules.hunt`, `events` -> `hunt`, `send`, `hunt`, `event` (at most 5 chars)."""
    parts = [p for p in str(name or "").split(".") if p]
    while len(parts) > 1 and parts[0] in _PACKAGE_PREFIXES:
        parts.pop(0)
    key = parts[-1] if parts else "sys"
    return SHORT_TAGS.get(key, key)[:TAG_WIDTH]


def level_label(levelno):
    """5-character level column: DEBUG / INFO  / WARN  / ERROR / CRIT ."""
    if levelno >= logging.CRITICAL:
        return "CRIT "
    if levelno >= logging.ERROR:
        return "ERROR"
    if levelno >= logging.WARNING:
        return "WARN "
    if levelno >= logging.INFO:
        return "INFO "
    return "DEBUG"


def console_component(record):
    """The component a console line belongs to: the cli component, else the logger name without `owo.`."""
    name = record.name
    if name.startswith(CLI_PREFIX):
        return name[len(CLI_PREFIX):]
    short = name[len(ROOT_NAME) + 1:] if name.startswith(ROOT_NAME + ".") else name
    return short or "system"


def console_marker_kind(record):
    kind = getattr(record, "mk", None)
    if kind in KINDS:
        return kind
    if record.levelno >= logging.ERROR:
        return "err"
    if record.levelno >= logging.WARNING:
        return "warn"
    return "info"


class ConsoleFormatter(logging.Formatter):
    """`HH:MM:SS LEVEL tag   message` - the file keeps its own, verbose format (_FileFormatter)."""

    def __init__(self, color=True):
        super().__init__()
        self.color = color

    def format(self, record):
        try:
            msg = record.getMessage()
        except Exception:
            msg = str(record.msg)
        msg = redact(msg)
        msg = " | ".join(part.strip() for part in str(msg).splitlines() if part.strip())
        stamp = time.strftime("%H:%M:%S", time.localtime(record.created))
        level = level_label(record.levelno)
        tag = short_tag(console_component(record)).ljust(TAG_WIDTH)
        if self.color:
            stamp = "%s%s%s" % (_DIM, stamp, _RESET)
            level = "%s%s%s" % (LEVEL_COLORS[level], level, _RESET)
        return "%s %s %s %s" % (stamp, level, tag, msg)


class ConsoleFilter(logging.Filter):
    """Decides what the owner sees.

    * records of `owo.cli.*` loggers: always
    * everything else: WARNING and above; INFO and DEBUG only with cli.verbose (DEBUG records exist only with log_level DEBUG)
    * identical warnings/errors are shown once; the number of suppressed repeats is reported by flush_repeats()
    """

    def __init__(self, verbose=False):
        super().__init__()
        self.verbose = verbose
        self._lock = threading.Lock()
        self._seen = {}   # key -> [first_ts, suppressed, last_report_ts, sample_record_info]

    def filter(self, record):
        is_cli = record.name.startswith(CLI_PREFIX)
        if not is_cli:
            if record.levelno < logging.WARNING and not self.verbose:
                return False
        if record.levelno >= logging.WARNING:
            try:
                key = (record.levelno, record.name, record.getMessage())
            except Exception:
                key = (record.levelno, record.name, str(record.msg))
            now = time.time()
            with self._lock:
                entry = self._seen.get(key)
                if entry is None:
                    self._seen[key] = [now, 0, now, (console_component(record), console_marker_kind(record))]
                    if len(self._seen) > 500:
                        self._prune(now)
                    return True
                if now - entry[0] > REPEAT_SECONDS * 2 and entry[1] == 0:
                    entry[0] = now
                    return True
                entry[1] += 1
                return False
        return True

    def _prune(self, now):
        for k in [k for k, v in self._seen.items() if now - v[0] > REPEAT_SECONDS * 4 and v[1] == 0]:
            self._seen.pop(k, None)

    def pending_repeats(self, force=False):
        """[(component, kind, count)] of suppressed repeats that are due for a report (at most once per 5 min each)."""
        now = time.time()
        out = []
        with self._lock:
            for key, entry in list(self._seen.items()):
                if entry[1] > 0 and (force or now - entry[2] >= REPEAT_SECONDS):
                    out.append((entry[3][0], entry[3][1], entry[1], key[2]))
                    entry[1] = 0
                    entry[2] = now
        return out


_console_handler = None
_console_filter = None
_console_formatter = None


class _ConsoleHandler(logging.StreamHandler):
    def emit(self, record):
        try:
            super().emit(record)
        except Exception:
            self.handleError(record)


def configure_console(verbose=None, color=None):
    """Change console behaviour after the config was loaded (cli.verbose / cli.color)."""
    if _console_filter is not None and verbose is not None:
        _console_filter.verbose = bool(verbose)
    if _console_formatter is not None and color is not None:
        _console_formatter.color = bool(color)


def flush_repeats(force=False):
    """Print '(repeated N times)' lines for warnings that were suppressed on the console."""
    if _console_filter is None:
        return
    for comp, kind, count, _msg in _console_filter.pending_repeats(force):
        get_cli(comp).emit(kind, "(repeated %d times)" % count, file_too=False)


def parse_level(level, default=logging.INFO):
    if isinstance(level, int):
        return level
    if isinstance(level, str):
        value = logging.getLevelName(level.strip().upper())
        if isinstance(value, int):
            return value
    return default


def _make_stdout_safe():
    # A cp1252 console must never turn a log line into a UnicodeEncodeError.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except Exception:
            pass


def setup_logging(level="INFO", log_file=None, verbose=False, color=True, stream=None):
    """Install console + file + dashboard handlers (idempotent). Returns the 'owo' logger.

    p08: without `log_file` this run writes logs/bot_YYYY-MM-DD_HHMMSS.log (a new file per process, never appended to an
    old one) and logs/latest.txt names it. An explicit `log_file` (tests) is used as it is."""
    global _console_handler, _console_filter, _console_formatter, _current_log_file, _run_log_file
    _make_stdout_safe()
    try:
        import colorama
        colorama.just_fix_windows_console()
    except Exception:
        pass

    root = logging.getLogger()
    for h in list(root.handlers):
        if getattr(h, "_owo_handler", False):
            root.removeHandler(h)
            try:
                h.close()
            except Exception:
                pass

    redact_filter = RedactFilter()
    handlers = []

    console = _ConsoleHandler(stream or sys.stdout)
    _console_formatter = ConsoleFormatter(color=color)
    _console_filter = ConsoleFilter(verbose=verbose)
    console.setFormatter(_console_formatter)
    console.addFilter(redact_filter)
    console.addFilter(_console_filter)
    _console_handler = console
    handlers.append(console)

    per_run = log_file is None
    if per_run:
        log_file = _run_log_file if (_run_log_file and os.path.exists(_run_log_file)) else run_log_path()
    try:
        os.makedirs(os.path.dirname(log_file), exist_ok=True)
        fileh = logging.FileHandler(log_file, mode="a", encoding="utf-8")
        fileh.setFormatter(_FileFormatter())
        fileh.addFilter(redact_filter)
        fileh.addFilter(NoFileFilter())
        fileh.addFilter(CountFilter())
        handlers.append(fileh)
        _current_log_file = os.path.abspath(log_file)
        if per_run:
            _run_log_file = _current_log_file
            write_latest(log_file)
    except Exception as exc:  # read-only folder etc: keep console logging
        sys.stderr.write("WARNING: cannot open log file %s: %s\n" % (log_file, exc))
        console.addFilter(CountFilter())
        _current_log_file = None

    # p08: the dashboard's live log viewer gets exactly what the file gets (RedactFilter first, so no secret can pass)
    dash = DashboardHandler()
    dash.setFormatter(_FileFormatter())
    dash.addFilter(redact_filter)
    dash.addFilter(NoFileFilter())
    handlers.append(dash)
    try:
        from web import bot_state
        bot_state.update("log_file", _current_log_file)
    except Exception:
        pass

    for h in handlers:
        h._owo_handler = True
        root.addHandler(h)

    root.setLevel(logging.WARNING)  # third-party libraries (websocket, urllib3...)
    logging.getLogger("websocket").setLevel(logging.CRITICAL)  # its 'goodbye' error duplicates our on_error warning
    logging.getLogger(ROOT_NAME).setLevel(parse_level(level))
    logging.captureWarnings(True)
    return logging.getLogger(ROOT_NAME)


def set_level(level):
    logging.getLogger(ROOT_NAME).setLevel(parse_level(level))


def get_logger(component):
    return logging.getLogger("%s.%s" % (ROOT_NAME, component))


# --------------------------------------------------------------------------------------------
# owner-facing lines
# --------------------------------------------------------------------------------------------
class CliLogger:
    """One line per event for the owner. `component` is the 9-char column of the console."""

    def __init__(self, component):
        self.component = component
        self._log = logging.getLogger(CLI_PREFIX + component)

    def emit(self, kind, msg, extra_text="", file_too=True):
        text = str(msg)
        if extra_text:
            text = "%-30s %s" % (text, extra_text) if kind == "sent" else "%s %s" % (text, extra_text)
        level = {"warn": logging.WARNING, "err": logging.ERROR}.get(kind, logging.INFO)
        self._log.log(level, "%s", text, extra={"mk": kind, "console_only": not file_too})

    def sent(self, msg, extra_text=""):
        self.emit("sent", msg, extra_text)

    def ok(self, msg):
        self.emit("ok", msg)

    def info(self, msg):
        self.emit("info", msg)

    def warn(self, msg):
        self.emit("warn", msg)

    def err(self, msg):
        self.emit("err", msg)

    def sleep(self, msg):
        self.emit("sleep", msg)


_cli_cache = {}
_cli_lock = threading.Lock()


def get_cli(component):
    with _cli_lock:
        c = _cli_cache.get(component)
        if c is None:
            c = _cli_cache[component] = CliLogger(component)
        return c


cli = get_cli
