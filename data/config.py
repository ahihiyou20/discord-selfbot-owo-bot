import copy
import ipaddress
import json
import os
import sys
import threading

from core.client_profile import rest_headers
from core.log import get_logger

log = get_logger("config")

GEM_KIND_NAMES = ("hunt", "empower", "lucky", "special")

# keys that must exist in settings.json (added with this default when missing)
# p09: gems / weapons / pray / sleep / chat_exp replace the old 2-letter and flat keys (RENAMES below). The internal
# tuning values are constants in the code that uses them now (HARDCODED_KEYS below).
NEW_KEY_DEFAULTS = {
    "log_level": "INFO",
    # p02
    "auto_stop_minutes": 0,            # 0 = never stop by itself
    "cli": {"verbose": False, "color": True},
    # p11: restored as a key (p03 had it, p09 hardcoded it)
    "reply_timeout_seconds": 10,       # seconds to wait for OwO's reply to one command (min 1), SETTINGS_GUIDE.md section 17
    # p03 / p04 (renamed in p09)
    "gems": {
        "enabled": "YES",                       # "YES" / "NO": the gem module (gems, boxes and crates from the inventory)
        "kinds": ["hunt", "empower", "lucky"],  # gem types to keep active ("special" = the 079-085 gems)
        "tier_order": "highest",                # which tier to use first: "highest" or "lowest"
        "special_enabled": False,               # special gems (079-085): false = never `owo use` them
    },
    "weapons": {
        "enabled": "YES",                       # "YES" / "NO": weapon crates (owo ws, owo buy)
    },
    "pray": {"enabled": "YES"},                 # "YES" / "NO": `owo pray` every 5-7 minutes
    "sleep": {
        "enabled": "YES",                       # "YES" / "NO": an active window, then a sleep window, repeated
        "active_seconds": [420, 1140],          # random length of one active window: [min, max] seconds
        "break_seconds": [222, 999],            # random length of one sleep window: [min, max] seconds
    },
    "sell": {"enable": "NO", "types": "all"},   # p20: "YES" / "NO": owo sell every 30-60 minutes, off by default; types = the argument of owo sell
    "command_prefix": "owo ",                   # OwO command prefix incl. its separator: "owo " -> owo hunt, "o" -> ohunt
    "use_short_commands": True,                 # "owo h" / "owo b" (OwO-Dusk's short forms); false = "owo hunt" / "owo battle"
    "boss": True,                               # answer a guild boss encounter (button click, as OwO-Dusk does)
    "boss_join_chance_percent": 80,             # p07: chance (0-100 %) to join each guild boss; 0 = never, 100 = always
    "captcha": {"webhook_url": ""},             # p05b: Discord webhook for captcha events; "" = no notifications
    "deep_sleep": {                             # long work periods, each followed by a long sleep
        "enabled": False,
        "work_minutes": [60, 180],
        "sleep_minutes": [50, 120],
        "max_cycles": 0,                        # 0 = unlimited; N = stop by itself after N work+sleep cycles
    },
    "chat_exp": {                               # p04 chat exp (EM) rotation; renamed from em.* in p09
        "enabled": "YES",                       # "YES" / "NO": the rotation runs next to hunt and battle
        "types": ["owo", "uwu", "quote"],       # what is in the rotation; [] = nothing is sent
        "interval_seconds": [30, 90],           # random delay between two chat exp sends
        "quote_source": "auto",                 # "auto" (API then local file) | "local" | "api"
    },
    # p08
    # p12: the webhook block - one URL for every event (core/webhook.py); one switch per event
    "webhook": {
        "url": "",                              # Discord webhook URL (a secret); webhook.link of p01-p11 is moved here
        "events": {"captcha": True, "lootbox": True, "crate": True, "boss": True, "rare_gem": True,
                   "low_cowoncy": True, "error": True, "start_stop": True},
    },
    "dashboard": {                              # web dashboard on the local network (no login: LAN only)
        "enabled": True,
        "port": 7270,
        "ip": "",                               # p10: address shown in the dashboard; "" = detect it (the server listens everywhere)
    },
    "log": {                                    # one log file per run: logs/bot_YYYY-MM-DD_HHMMSS.log
        "max_files": 20,                        # keep this many run logs, delete the oldest; 0 = keep all
    },
}

# p09: old settings.json keys -> new names. The old names stay here on purpose: this is what the migration looks up.
RENAMES = (
    ("gm", "gems.enabled"),
    ("gm.special", "gems.special_enabled"),
    ("gm_special", "gems.special_enabled"),
    ("gm_kinds", "gems.kinds"),
    ("gm_tier_order", "gems.tier_order"),
    ("wm", "weapons.enabled"),
    ("pm", "pray.enabled"),
    ("sm", "sleep.enabled"),
    ("sleep_active_seconds", "sleep.active_seconds"),
    ("sleep_break_seconds", "sleep.break_seconds"),
    ("em.text", "chat_exp.enabled"),
    ("em.types", "chat_exp.types"),
    ("em.interval_seconds", "chat_exp.interval_seconds"),
    ("em.quote_source", "chat_exp.quote_source"),
)
# p09: removed without a replacement (the code has not read it for a long time; the guide said so)
UNUSED_KEYS = ("em.owo", "webhook.ping", "stop")   # p12: webhook.ping was never read; the block is webhook.url / webhook.events; p18: stop too (no reader)
# p09: internal tuning values. Each one is a constant in the module that uses it now (core/transport.py,
# core/client_profile.py, core/bot.py, modules/gems.py, modules/hunt.py, modules/boss.py, modules/cash.py).
HARDCODED_KEYS = (
    "min_gap_seconds", "gap_jitter_seconds", "typing_seconds",
    "no_reply_wait_seconds", "no_reply_limit", "no_reply_auto_resume_minutes",
    "low_cowoncy_pause_minutes", "boss_response_seconds", "cash_interval_minutes", "client_build_number",
    "gm_inv_min_interval_seconds", "gm_use_max_fails", "gm_use_block_minutes", "gm_box_check_minutes",
    "gm_special_retry_minutes", "gm_special_max_tries", "gm_special_block_minutes",
)

CHAT_EXP_TYPES = ("owo", "uwu", "quote")
CHAT_EXP_QUOTE_SOURCES = ("auto", "local", "api")


def _flag(value, default, name):
    """true / false from settings.json; anything else gives the default (with one warning)."""
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    log.warning("'%s' in settings.json must be true or false; using %s", name, "true" if default else "false")
    return default

# every top-level key the code knows (unknown keys are reported once as a probable typo)
KNOWN_KEYS = frozenset((
    "token", "channel", "daily", "sell", "captcha", "webhook",
)) | frozenset(NEW_KEY_DEFAULTS.keys())
KNOWN_CLI_KEYS = frozenset(NEW_KEY_DEFAULTS["cli"].keys())


# ---- p13: the settings the dashboard shows and may change (web settings page) -----------------------------------
# Never editable from the dashboard, on purpose: token and channel (account / critical ids), captcha.* (secrets), the
# webhook URL (a secret) and dashboard.password (p17). hot_reload True = the change takes effect at once: the code reads the config on every use, or a
# listener applies it (main.apply_hot_settings: prefix, reply timeout, log level; core/scheduler.apply_config: sleep).
# hot_reload False = saved at once, applied on the next start (the value is read once when the bot starts).
BLOCKED_KEYS = ("token", "channel", "webhook.url", "webhook.link", "dashboard.password")
BLOCKED_PREFIXES = ("captcha.",)


def _k(key, label, type_, default, help_, hot, **extra):
    meta = {"key": key, "label": label, "type": type_, "default": default, "help": help_, "hot_reload": hot}
    meta.update(extra)
    return meta


_WEBHOOK_EVENTS = (
    ("captcha", "Captcha events", "captcha detected, resolved or failed"),
    ("lootbox", "Lootbox events", "a lootbox was opened"),
    ("crate", "Crate events", "a crate or a boss crate was opened"),
    ("boss", "Guild boss events", "the guild boss was joined"),
    ("rare_gem", "Gem events", "an active gem is used up"),
    ("low_cowoncy", "Low cowoncy", "the balance is below 1000 (at most every 30 min)"),
    ("error", "Error spike", "5 ERROR lines in one run"),
    ("start_stop", "Start and stop", "the bot started or stopped"),
)

CONFIG_SCHEMA = [
    {"section": "General", "keys": [
        _k("command_prefix", "Command prefix", "string", "owo ",
           "Prefix of every OwO command, space included (\"owo \" or \"o\")", True, max_length=12, validator="prefix"),
        _k("auto_stop_minutes", "Auto-stop (minutes)", "int", 0,
           "Stop by itself after N minutes (0 = never)", False, min=0, max=1440),
        _k("reply_timeout_seconds", "Reply timeout (seconds)", "int", 10,
           "Seconds to wait for OwO's reply to one command", True, min=3, max=30),
        _k("use_short_commands", "Short commands", "bool", True,
           "Send 'owo h' and 'owo b' instead of 'owo hunt' and 'owo battle'", True),
        _k("daily", "Daily reward", "select", "YES", "Claim owo daily when it is ready", True, options=["YES", "NO"]),
        _k("log_level", "Log level", "select", "INFO", "Detail of the log file of this run", True,
           options=["DEBUG", "INFO", "WARNING", "ERROR"]),
    ]},
    {"section": "Sleep", "keys": [
        _k("sleep.enabled", "Sleep breaks", "select", "YES",
           "Random sleep breaks between the active windows", True, options=["YES", "NO"]),
        _k("sleep.active_seconds", "Active window (seconds)", "list", [420, 1140],
           "Length of one active window: [min, max] seconds", True, item_type="int", length=2, min=60, max=86400,
           ordered=True),
        _k("sleep.break_seconds", "Sleep break (seconds)", "list", [222, 999],
           "Length of one sleep break: [min, max] seconds", True, item_type="int", length=2, min=60, max=86400,
           ordered=True),
    ]},
    {"section": "Deep Sleep", "keys": [
        _k("deep_sleep.enabled", "Deep sleep", "bool", False,
           "Long work periods, each followed by a long sleep", False),
        _k("deep_sleep.work_minutes", "Deep work (minutes)", "list", [60, 180],
           "Work period before a deep sleep: [min, max] minutes", False, item_type="int", length=2, min=1, max=1440,
           ordered=True),
        _k("deep_sleep.sleep_minutes", "Deep sleep (minutes)", "list", [50, 120],
           "Deep sleep length: [min, max] minutes", False, item_type="int", length=2, min=1, max=1440, ordered=True),
        _k("deep_sleep.max_cycles", "Deep sleep cycles", "int", 0,
           "Stop after N complete cycles (0 = no limit)", False, min=0, max=1000),
    ]},
    {"section": "Gems", "keys": [
        _k("gems.enabled", "Gems and boxes", "select", "YES",
           "Keep gems active and open lootboxes and crates from the inventory", False, options=["YES", "NO"]),
        _k("gems.kinds", "Gem kinds", "list", ["hunt", "empower", "lucky"],
           "Gem types kept active (special = the 079-085 gems)", False, item_type="string",
           options=["hunt", "empower", "lucky", "special"]),
        _k("gems.tier_order", "Gem tier order", "select", "highest", "Use the highest or the lowest tier first", False,
           options=["highest", "lowest"]),
        _k("gems.special_enabled", "Special gems", "bool", False,
           "Allow 'owo use' of the special gems (079-085)", False),
    ]},
    {"section": "Weapons", "keys": [
        _k("weapons.enabled", "Weapon crates", "select", "YES",
           "Buy and open weapon crates (owo ws, owo buy)", False, options=["YES", "NO"]),
    ]},
    {"section": "Pray", "keys": [
        _k("pray.enabled", "Pray", "select", "YES", "Send owo pray every 5-7 minutes", True, options=["YES", "NO"]),
    ]},
    {"section": "Sell", "keys": [
        _k("sell.enable", "Sell animals", "select", NEW_KEY_DEFAULTS["sell"]["enable"], "Send owo sell at random intervals", True,
           options=["YES", "NO"]),
        _k("sell.types", "Sell types", "string", "all",
           "What to sell: 'all' or the argument of owo sell", True, max_length=40),
    ]},
    {"section": "Chat Experience", "keys": [
        _k("chat_exp.enabled", "Chat experience", "select", "YES",
           "Chat messages (owo / uwu / quotes) for experience", False, options=["YES", "NO"]),
        _k("chat_exp.types", "Chat types", "list", ["owo", "uwu", "quote"],
           "What is sent: owo, uwu, quote (empty = nothing)", False, item_type="string",
           options=["owo", "uwu", "quote"]),
        _k("chat_exp.interval_seconds", "Chat interval (seconds)", "list", [30, 90],
           "Random delay between two chat sends: [min, max] seconds", False, item_type="int", length=2, min=5,
           max=3600, ordered=True),
        _k("chat_exp.quote_source", "Quote source", "select", "auto", "Where the quotes come from", False,
           options=["auto", "local", "api"]),
    ]},
    {"section": "Boss", "keys": [
        _k("boss", "Guild boss", "bool", True, "Join the guild boss when it appears (button click)", False),
        _k("boss_join_chance_percent", "Boss join chance (%)", "int", 80,
           "Chance to join each boss (0 = never, 100 = always)", False, min=0, max=100),
    ]},
    {"section": "Dashboard", "keys": [
        _k("dashboard.enabled", "Dashboard", "bool", True, "Web dashboard on the local network (no login)", False),
        _k("dashboard.port", "Dashboard port", "int", 7270, "TCP port of the dashboard", False, min=1, max=65535),
        _k("dashboard.ip", "Dashboard address", "string", "",
           "IPv4 shown in the dashboard; empty = detect it", False, max_length=15, validator="ipv4_or_empty"),
    ]},
    {"section": "Log", "keys": [
        _k("log.max_files", "Run log files kept", "int", 20,
           "How many run log files stay in logs/ (0 = keep all)", False, min=0, max=1000),
    ]},
    {"section": "CLI", "keys": [
        _k("cli.verbose", "Verbose console", "bool", False, "Show DEBUG lines in the console", False),
        _k("cli.color", "Console colours", "bool", True, "Colours in the console", False),
    ]},
    {"section": "Webhook", "keys": [
        _k("webhook.events." + name, label, "bool", True, "Send for: " + text + " (webhook.url)", True)
        for name, label, text in _WEBHOOK_EVENTS
    ]},
]


def is_blocked(key):
    return key in BLOCKED_KEYS or any(key.startswith(p) for p in BLOCKED_PREFIXES)


def schema_index():
    return {meta["key"]: meta for section in CONFIG_SCHEMA for meta in section["keys"]}


def validate_value(key, value, meta):
    """None when `value` is acceptable for the schema entry `meta`; otherwise the error text (for the owner)."""
    kind = meta["type"]
    if kind == "bool":
        if not isinstance(value, bool):
            return "%s: expected true or false" % key
    elif kind in ("int", "float"):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return "%s: expected a number" % key
        if kind == "int" and isinstance(value, float) and not value.is_integer():
            return "%s: expected a whole number" % key
        if "min" in meta and value < meta["min"]:
            return "%s: minimum is %s" % (key, meta["min"])
        if "max" in meta and value > meta["max"]:
            return "%s: maximum is %s" % (key, meta["max"])
    elif kind == "string":
        if not isinstance(value, str):
            return "%s: expected text" % key
        if "max_length" in meta and len(value) > meta["max_length"]:
            return "%s: at most %d characters" % (key, meta["max_length"])
        if meta.get("validator") == "prefix" and (not value.strip() or value != value.lstrip()
                                                  or any(c in value for c in "\r\n\t")):
            return "%s: must not be empty, start with a space or contain a line break" % key
        if meta.get("validator") == "ipv4_or_empty" and value.strip():
            try:
                ipaddress.IPv4Address(value.strip())
            except ValueError:
                return "%s: expected an IPv4 address like 192.168.1.100, or empty" % key
    elif kind == "select":
        if not isinstance(value, str) or value not in meta["options"]:
            return "%s: must be one of %s" % (key, ", ".join(meta["options"]))
    elif kind == "list":
        if not isinstance(value, list):
            return "%s: expected a list" % key
        if "length" in meta and len(value) != meta["length"]:
            return "%s: expected %d items" % (key, meta["length"])
        for item in value:
            if meta.get("item_type") == "int":
                if isinstance(item, bool) or not isinstance(item, int):
                    return "%s: the items must be whole numbers" % key
                if "min" in meta and item < meta["min"]:
                    return "%s: minimum is %s" % (key, meta["min"])
                if "max" in meta and item > meta["max"]:
                    return "%s: maximum is %s" % (key, meta["max"])
            elif meta.get("item_type") == "string":
                if not isinstance(item, str):
                    return "%s: the items must be text" % key
                if "options" in meta and item not in meta["options"]:
                    return "%s: '%s' is not one of %s" % (key, item, ", ".join(meta["options"]))
        if meta.get("ordered") and len(value) == 2 and value[0] > value[1]:
            return "%s: the first number must not be larger than the second" % key
    return None


class ConfigError(Exception):
    """settings.json cannot be used (invalid JSON ...). The message is meant for the owner."""


def _pair(value, default, name):
    """[min, max] of two non-negative numbers, else the default (with one warning)."""
    try:
        a, b = float(value[0]), float(value[1])
        if len(value) == 2 and 0 <= a <= b:
            return (a, b)
    except Exception:
        pass
    log.warning("'%s' in settings.json must be two numbers [min, max] with 0 <= min <= max; using %s", name, list(default))
    return (float(default[0]), float(default[1]))


def _number(value, default, name, minimum=0.0):
    try:
        v = float(value)
        if v >= minimum:
            return v
    except (TypeError, ValueError):
        pass
    log.warning("'%s' in settings.json must be a number >= %s; using %s", name, minimum, default)
    return float(default)


def _detect_indent(raw):
    """Indent used by the existing file (so a migration does not reformat it)."""
    for line in raw.splitlines():
        stripped = line.lstrip(" \t")
        if stripped and line[0] in " \t":
            return line[:len(line) - len(stripped)]
    return 4


def _atomic_write_json(path, data, indent=4):
    """p17: writes a JSON file through `<path>.tmp` and os.replace, so a crash or a full disk cannot leave a half-written
    settings.json. On any error the temp file is removed and the error is raised; the old file is left as it was."""
    path = str(path)
    tmp = path + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=indent, ensure_ascii=False)
            f.flush()
            try:
                os.fsync(f.fileno())
            except OSError:
                pass
        os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


# ---- p09: dotted keys ("em.text") and the migration -----------------------------------------------------------------

def _has_nested(data, dotted):
    """True when the dotted key exists (also when its value is null)."""
    cur = data
    for part in dotted.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return False
        cur = cur[part]
    return True


def _get_nested(data, dotted):
    cur = data
    for part in dotted.split("."):
        if not isinstance(cur, dict):
            return None
        cur = cur.get(part)
    return cur


def _set_nested(data, dotted, value):
    """Sets the key. Missing parent dicts are created; a parent that is not a dict is replaced by one."""
    parts = dotted.split(".")
    cur = data
    for part in parts[:-1]:
        if not isinstance(cur.get(part), dict):
            cur[part] = {}
        cur = cur[part]
    cur[parts[-1]] = value


def _delete_nested(data, dotted):
    """Removes the key. A parent dict that becomes empty is removed too (the top level is never removed)."""
    parts = dotted.split(".")
    chain = [data]                       # chain[k] is the dict at parts[:k]
    for part in parts[:-1]:
        nxt = chain[-1].get(part) if isinstance(chain[-1], dict) else None
        if not isinstance(nxt, dict):
            return
        chain.append(nxt)
    chain[-1].pop(parts[-1], None)
    for k in range(len(parts) - 1, 0, -1):
        if isinstance(chain[k], dict) and not chain[k]:
            chain[k - 1].pop(parts[k - 1], None)
        else:
            break


def _migrate_settings(data, report=None):
    """p09: moves the old settings.json keys to their new names and removes the unused and the hardcoded ones.

    Changes `data` in place and returns True when anything was changed. `report` (a dict, optional) gets the lists
    "renamed" [(old, new)], "unused" [(key, old value)] and "hardcoded" [(key, old value)] for the log lines.
    When the old and the new key both exist, the new value wins and the old key is removed without a copy."""
    if report is None:
        report = {}
    renamed, unused, hardcoded = [], [], []
    changed = False
    # p12: webhook.link (p01-p11: a URL no code read) becomes webhook.url, the one URL of every event
    if _has_nested(data, "webhook.link"):
        current = _get_nested(data, "webhook.url")
        link = _get_nested(data, "webhook.link")
        if not (isinstance(current, str) and current.strip()) and isinstance(link, str) and link.strip():
            _set_nested(data, "webhook.url", link.strip())
            renamed.append(("webhook.link", "webhook.url"))
        _delete_nested(data, "webhook.link")
        changed = True
    for old, new in RENAMES:
        if not _has_nested(data, old):
            continue
        if not _has_nested(data, new):
            _set_nested(data, new, _get_nested(data, old))
            renamed.append((old, new))
        _delete_nested(data, old)
        changed = True
    for key in UNUSED_KEYS:
        if _has_nested(data, key):
            unused.append((key, _get_nested(data, key)))
            _delete_nested(data, key)
            changed = True
    for key in HARDCODED_KEYS:
        if _has_nested(data, key):
            hardcoded.append((key, _get_nested(data, key)))
            _delete_nested(data, key)
            changed = True
    report["renamed"], report["unused"], report["hardcoded"] = renamed, unused, hardcoded
    return changed


def _log_migration(report):
    """The INFO lines of a migration. Nothing is logged when nothing was migrated."""
    renamed = report.get("renamed") or []
    if renamed:
        log.info("sys config: migrated %d keys (%s)", len(renamed), ", ".join("%s -> %s" % pair for pair in renamed))
    unused = report.get("unused") or []
    if unused:
        log.info("sys config: removed %d unused key(s): %s", len(unused), ", ".join(key for key, _ in unused))
    hardcoded = report.get("hardcoded") or []
    if hardcoded:
        log.info("sys config: removed %d internal keys (now hardcoded): %s", len(hardcoded),
                 ", ".join("%s=%s" % (key, json.dumps(value)) for key, value in hardcoded))


class Config:
    def __init__(self, config_file="settings.json"):
        self.config_file = config_file
        self._reload_lock = threading.RLock()
        self._listeners = []
        self._indent = 4
        self.data = self._load()
        self.token = self.get('token')
        if isinstance(self.token, str):
            self.token = self.token.strip()
        # F10: the channel id must be a string (discum concatenates it into URLs)
        channel = self.get('channel')
        if channel is not None and not isinstance(channel, str):
            log.warning("'channel' in settings.json is %s, converting to a string", type(channel).__name__)
        self.channel = str(channel).strip() if channel is not None else channel
        self.daily = self.get('daily')
        self.sell = self.get('sell', {})
        self.webhook = self.get('webhook', {})
        self.log_level = str(self.get('log_level', NEW_KEY_DEFAULTS["log_level"]))
        self.OwOID = '408785106942164992'
        self.stopped = False

        # p02: cli / auto stop (validated, never raise)
        self.auto_stop_minutes = _number(self.get('auto_stop_minutes'), 0, 'auto_stop_minutes')
        cli_cfg = self.get('cli', {})
        if not isinstance(cli_cfg, dict):
            log.warning("'cli' in settings.json must be an object like {\"verbose\": false, \"color\": true}; using defaults")
            cli_cfg = {}
        self.cli_verbose = bool(cli_cfg.get('verbose', False))
        self.cli_color = bool(cli_cfg.get('color', True))

        # p09: the renamed sections. The values stay "YES" / "NO" strings: the modules compare them with == "YES".
        self.gems_enabled = self.get('gems.enabled', NEW_KEY_DEFAULTS['gems']['enabled'])
        kinds = self.get('gems.kinds')
        valid = [k for k in (kinds if isinstance(kinds, list) else []) if k in GEM_KIND_NAMES]
        if not isinstance(kinds, list) or len(valid) != len(kinds):
            log.warning("'gems.kinds' in settings.json must be a list with any of %s; using %s",
                        list(GEM_KIND_NAMES), NEW_KEY_DEFAULTS['gems']['kinds'])
            valid = list(NEW_KEY_DEFAULTS['gems']['kinds'])
        self.gems_kinds = tuple(dict.fromkeys(valid))
        order = str(self.get('gems.tier_order', NEW_KEY_DEFAULTS['gems']['tier_order'])).strip().lower()
        if order not in ('highest', 'lowest'):
            log.warning("'gems.tier_order' in settings.json must be \"highest\" or \"lowest\"; using \"highest\"")
            order = 'highest'
        self.gems_tier_order = order
        self.gems_special_enabled = _flag(self.get('gems.special_enabled'), NEW_KEY_DEFAULTS['gems']['special_enabled'],
                                          'gems.special_enabled')
        self.weapons_enabled = self.get('weapons.enabled', NEW_KEY_DEFAULTS['weapons']['enabled'])
        self.weapons_min_shards = 40      # fixed: one crate always costs 40 weapon shards
        self.pray_enabled = self.get('pray.enabled', NEW_KEY_DEFAULTS['pray']['enabled'])
        self.sleep_enabled = self.get('sleep.enabled', NEW_KEY_DEFAULTS['sleep']['enabled'])
        # the active window and the sleep window of the schedule (scheduler.py)
        self.sleep_work_seconds = _pair(self.get('sleep.active_seconds'), NEW_KEY_DEFAULTS['sleep']['active_seconds'],
                                        'sleep.active_seconds')
        self.sleep_rest_seconds = _pair(self.get('sleep.break_seconds'), NEW_KEY_DEFAULTS['sleep']['break_seconds'],
                                        'sleep.break_seconds')
        self.chat_exp_enabled = self.get('chat_exp.enabled', NEW_KEY_DEFAULTS['chat_exp']['enabled'])
        self.chat_exp_types, self.chat_exp_interval_seconds, self.chat_exp_quote_source = self._chat_exp_settings()

        # p04
        prefix = self.get('command_prefix', NEW_KEY_DEFAULTS['command_prefix'])
        if (not isinstance(prefix, str) or not prefix.strip() or prefix != prefix.lstrip() or len(prefix) > 12
                or any(c in prefix for c in (chr(13), chr(10), chr(9)))):
            log.warning("'command_prefix' in settings.json must be a short text without leading space (like \"owo \" or \"o\"); using \"owo \"")
            prefix = NEW_KEY_DEFAULTS['command_prefix']
        self.command_prefix = prefix
        self.use_short_commands = _flag(self.get('use_short_commands'), NEW_KEY_DEFAULTS['use_short_commands'],
                                        'use_short_commands')
        self.boss_enabled = _flag(self.get('boss'), NEW_KEY_DEFAULTS['boss'], 'boss')
        self.boss_join_chance_percent = self._percent('boss_join_chance_percent')
        self.deep_sleep = self._deep_sleep_settings()
        self.dashboard_enabled, self.dashboard_port, self.log_max_files = self._p08_settings()
        self.dashboard_ip = self._dashboard_ip_setting()
        # p11: the reply wait of the strict reply gate (core/transport.py); a wrong value gives the default with one warning
        self.reply_timeout_seconds = _number(self.get('reply_timeout_seconds'), NEW_KEY_DEFAULTS['reply_timeout_seconds'],
                                             'reply_timeout_seconds', 1.0)
        self.account_id = None      # the account id from the token check (GET /users/@me), set by check()
        self.dmsID = None
        self.guildID = None

    def _percent(self, key):
        """A number 0-100 from settings.json, else the default (with one warning)."""
        default = NEW_KEY_DEFAULTS[key]
        value = self.get(key)
        if value is None:
            return float(default)
        if not isinstance(value, bool):
            try:
                v = float(value)
                if 0.0 <= v <= 100.0:
                    return v
            except (TypeError, ValueError):
                pass
        log.warning("'%s' in settings.json must be a number from 0 to 100; using %s", key, default)
        return float(default)

    def _p08_settings(self):
        """(dashboard.enabled, dashboard.port, log.max_files); a wrong value gives the default with one warning."""
        dash_default = NEW_KEY_DEFAULTS['dashboard']
        dash = self.get('dashboard', {})
        if not isinstance(dash, dict):
            log.warning("'dashboard' in settings.json must be an object like {\"enabled\": true, \"port\": 7270}; using defaults")
            dash = {}
        enabled = _flag(dash.get('enabled'), dash_default['enabled'], 'dashboard.enabled')
        port = dash.get('port', dash_default['port'])
        if isinstance(port, bool) or not isinstance(port, (int, float)) or int(port) != port or not 1 <= int(port) <= 65535:
            log.warning("'dashboard.port' in settings.json must be a whole number from 1 to 65535; using %s", dash_default['port'])
            port = dash_default['port']
        log_default = NEW_KEY_DEFAULTS['log']
        logcfg = self.get('log', {})
        if not isinstance(logcfg, dict):
            log.warning("'log' in settings.json must be an object like {\"max_files\": 20}; using defaults")
            logcfg = {}
        max_files = logcfg.get('max_files', log_default['max_files'])
        if isinstance(max_files, bool) or not isinstance(max_files, (int, float)) or int(max_files) != max_files or max_files < 0:
            log.warning("'log.max_files' in settings.json must be a whole number >= 0 (0 = keep all); using %s", log_default['max_files'])
            max_files = log_default['max_files']
        return enabled, int(port), int(max_files)

    def _dashboard_ip_setting(self):
        """dashboard.ip (p10): "" = detect the address automatically; otherwise the IPv4 address the dashboard shows (the
        server listens on every interface either way). A wrong value gives "" with one warning."""
        dash = self.get('dashboard', {})
        value = dash.get('ip', '') if isinstance(dash, dict) else ''
        if value is None:
            return ''
        if isinstance(value, str):
            text = value.strip()
            if text == '':
                return ''
            try:
                ip = ipaddress.IPv4Address(text)
                if not ip.is_unspecified:
                    return str(ip)
            except ValueError:
                pass
        log.warning("'dashboard.ip' in settings.json must be an IPv4 address like \"192.168.1.100\" or \"\" (automatic); using automatic")
        return ''

    def _deep_sleep_settings(self):
        default = NEW_KEY_DEFAULTS['deep_sleep']
        raw = self.get('deep_sleep', {})
        if not isinstance(raw, dict):
            log.warning("'deep_sleep' in settings.json must be an object; deep sleep stays off")
            raw = {"enabled": False}
        work = _pair(raw.get('work_minutes', default['work_minutes']), default['work_minutes'], 'deep_sleep.work_minutes')
        sleep = _pair(raw.get('sleep_minutes', default['sleep_minutes']), default['sleep_minutes'], 'deep_sleep.sleep_minutes')
        if work[0] <= 0 or sleep[0] <= 0:
            log.warning("'deep_sleep' minutes must be above 0; using the defaults")
            work, sleep = tuple(map(float, default['work_minutes'])), tuple(map(float, default['sleep_minutes']))
        max_cycles = int(_number(raw.get('max_cycles', 0), 0, 'deep_sleep.max_cycles'))
        return {
            "enabled": _flag(raw.get('enabled', False), False, 'deep_sleep.enabled'),
            "work_minutes": work,
            "sleep_minutes": sleep,
            "max_cycles": max_cycles,
        }

    def _chat_exp_settings(self):
        """(types, interval range, quote source) of the chat exp rotation (chat_exp.types / .interval_seconds / .quote_source)."""
        default = NEW_KEY_DEFAULTS['chat_exp']
        chat = self.get('chat_exp', {})
        chat = chat if isinstance(chat, dict) else {}
        raw_types = chat.get('types', default['types'])
        if not isinstance(raw_types, list) or any(t not in CHAT_EXP_TYPES for t in raw_types):
            log.warning("'chat_exp.types' in settings.json must be a list with any of %s; using %s",
                        list(CHAT_EXP_TYPES), default['types'])
            raw_types = default['types']
        types = tuple(dict.fromkeys(raw_types))
        interval = _pair(chat.get('interval_seconds', default['interval_seconds']), default['interval_seconds'],
                         'chat_exp.interval_seconds')
        source = str(chat.get('quote_source', default['quote_source'])).strip().lower()
        if source not in CHAT_EXP_QUOTE_SOURCES:
            log.warning("'chat_exp.quote_source' in settings.json must be one of %s; using \"auto\"", list(CHAT_EXP_QUOTE_SOURCES))
            source = default['quote_source']
        return types, interval, source

    def _load(self):
        leftover = self.config_file + ".tmp"          # p17: a write cut off before os.replace (see _atomic_write_json)
        if os.path.exists(leftover):
            try:
                os.remove(leftover)
                log.warning("sys config: removed leftover %s.tmp", os.path.basename(self.config_file))
            except OSError:
                log.warning("sys config: leftover %s.tmp could not be removed", os.path.basename(self.config_file))
        if not os.path.exists(self.config_file):
            self._create_default()

        with open(self.config_file, 'r', encoding='utf-8') as f:
            raw = f.read()
        self._indent = _detect_indent(raw)
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ConfigError("%s is not valid JSON: line %d, column %d: %s. Check for a missing comma, bracket or quote."
                              % (os.path.basename(self.config_file), exc.lineno, exc.colno, exc.msg)) from None
        if not isinstance(data, dict):
            raise ConfigError("%s must contain a JSON object ({ ... }) at the top level." % os.path.basename(self.config_file))
        # p09: old key names first, before any default is filled in (so an old value is never replaced by a default)
        report = {}
        migrated = _migrate_settings(data, report)
        # add new keys when missing; the file is only rewritten when something changed
        added = []
        for key, default in NEW_KEY_DEFAULTS.items():
            if key not in data:
                data[key] = copy.deepcopy(default)
                added.append(key)
            elif isinstance(default, dict) and isinstance(data[key], dict):
                for sub, subdefault in default.items():
                    if sub not in data[key]:
                        data[key][sub] = copy.deepcopy(subdefault)
                        added.append("%s.%s" % (key, sub))
        unknown = sorted(k for k in data if k not in KNOWN_KEYS)
        if unknown:
            log.warning("unknown key(s) in settings.json (typo?): %s - see SETTINGS_GUIDE.md", ", ".join(unknown))
        if isinstance(data.get("cli"), dict):
            bad = sorted(k for k in data["cli"] if k not in KNOWN_CLI_KEYS)
            if bad:
                log.warning("unknown key(s) in settings.json 'cli' (typo?): %s", ", ".join(bad))
        changed = migrated or bool(added)
        if changed:
            self.data = data
            try:
                self._save()
                if migrated:
                    _log_migration(report)
                if added:
                    log.info("added missing keys to %s: %s", os.path.basename(self.config_file), ", ".join(added))
            except OSError:
                log.exception("could not write the changed keys to %s (continuing with them in memory)", self.config_file)
        return data

    def _create_default(self):
        default = {
            "token": "",
            "channel": "",
            "daily": "YES",
            "sell": copy.deepcopy(NEW_KEY_DEFAULTS["sell"]),
            "webhook": {"url": ""},
            "captcha": {
                "enabled": False,
                "api_key": "",
                "service": "yescaptcha",
                "enable_image": True,
                "model_path": "best.onnx"
            },
        }
        for key, value in NEW_KEY_DEFAULTS.items():
            if isinstance(value, dict) and isinstance(default.get(key), dict):
                default[key].update(copy.deepcopy(value))      # captcha: keeps captcha.enabled / api_key ...
            else:
                default[key] = copy.deepcopy(value)
        self.data = default
        self._save()

    def _save(self):
        _atomic_write_json(self.config_file, self.data, self._indent)

    def get(self, key, default=None):
        keys = key.split('.')
        value = self.data
        for k in keys:
            if isinstance(value, dict):
                value = value.get(k)
            else:
                return default
        return value if value is not None else default

    def get_captcha_config(self):
        captcha = self.get('captcha', {})
        defaults = {
            'enabled': False,
            'api_key': '',
            'service': 'yescaptcha',
            'enable_image': True,
            'model_path': 'best.onnx'
        }
        result = defaults.copy()
        for key, value in captcha.items():
            if value is not None:
                result[key] = value
        return result

    def on_reload(self, fn):
        """p13: fn(config) runs after every reload (the dashboard saved a setting). Used by main.py and the scheduler."""
        self._listeners.append(fn)

    def reload(self):
        """p13: read settings.json again into this object. Parsing is the start-up parsing (no migration writes: the file
        is already current). Runtime state is kept: stopped, the counters, the account and the DM / guild ids. Then the
        listeners run. Thread-safe: one reload at a time; readers see each attribute either old or new."""
        with self._reload_lock:
            fresh = Config(self.config_file)
            keep = {"stopped", "account_id", "dmsID", "guildID", "_reload_lock", "_listeners"}
            for name, value in vars(fresh).items():
                if name not in keep:
                    setattr(self, name, value)
            listeners = list(self._listeners)
        for fn in listeners:
            try:
                fn(self)
            except Exception:
                log.exception("a settings listener failed")
        return self

    def check(self, timeout=(10, 30)):
        """Validate token/channel. Exit codes: 1 = settings missing, 2 = token rejected (HTTP 401).
        A network problem is only a warning: the gateway will retry."""
        if not self.token or not self.channel:
            log.error("Please enter Token and Channel ID in settings.json")
            sys.exit(1)
        if not self.channel.isdigit():
            log.error("'channel' in settings.json must be a numeric channel id (got %d characters)", len(self.channel))
            sys.exit(3)

        import requests
        try:
            response = requests.get(
                'https://discord.com/api/v9/users/@me',
                headers=rest_headers(self.token),
                timeout=timeout,
            )
        except requests.exceptions.RequestException as exc:
            log.warning("could not verify the token (network error: %s). Continuing - the gateway will retry.",
                        type(exc).__name__)
            return False
        except Exception:
            log.exception("unexpected error while verifying the token. Continuing.")
            return False

        if response.status_code == 401:
            log.error("TOKEN INVALID: Discord answered HTTP 401 for GET /users/@me. Fix 'token' in settings.json.")
            sys.exit(2)
        if not response.ok:
            log.warning("token check answered HTTP %s (not 401, so the token is probably fine); continuing",
                        response.status_code)
            return False
        log.info("token accepted by Discord (HTTP %s)", response.status_code)
        try:                                       # p04: the account id, so the DM cache can be read before READY
            body = response.json()
            if isinstance(body, dict) and body.get('id'):
                self.account_id = str(body['id'])
        except Exception:                          # a token check answer that is not JSON is not an error here
            pass
        return True


class SettingsEditor:
    """p13: the dashboard's view of the settings: CONFIG_SCHEMA with the current values, and writes to settings.json.
    Only schema keys can be written; blocked keys are refused. Each write: validate -> write
    -> Config.reload() -> the listeners (hot reload). No backup file is made (p19)."""

    def __init__(self, config):
        self.config = config
        self._write_lock = threading.Lock()

    def payload(self):
        sections = []
        for section in CONFIG_SCHEMA:
            keys = []
            for meta in section["keys"]:
                value = self.config.get(meta["key"], None)
                item = dict(meta)
                item["value"] = meta["default"] if value is None else value
                keys.append(item)
            sections.append({"section": section["section"], "keys": keys})
        return sections

    def apply(self, changes):
        """(ok, errors, applied, notes). Nothing is written when any value is refused."""
        index = schema_index()
        errors = []
        for key, value in changes.items():
            if is_blocked(key):
                errors.append("Key not editable from the dashboard: %s" % key)
            elif key not in index:
                errors.append("Unknown key: %s" % key)
            else:
                error = validate_value(key, value, index[key])
                if error:
                    errors.append(error)
        if errors:
            return False, errors, [], []
        if not changes:
            return True, [], [], []
        with self._write_lock, self.config._reload_lock:
            try:
                with open(self.config.config_file, "r", encoding="utf-8") as fh:
                    data = json.load(fh)
            except (OSError, ValueError) as exc:
                return False, ["could not read settings.json (%s)" % type(exc).__name__], [], []
            for key, value in changes.items():
                _set_nested(data, key, value)
            try:
                _atomic_write_json(self.config.config_file, data, self.config._indent)
            except OSError as exc:
                return False, ["could not write settings.json (%s)" % type(exc).__name__], [], []
            self.config.reload()
        applied = sorted(changes)
        notes = []
        for key in applied:
            log.info("sys config changed via dashboard: %s = %s", key, json.dumps(changes[key], ensure_ascii=False))
            if not index[key]["hot_reload"]:
                notes.append("%s: takes effect on next restart" % key)
        return True, [], applied, notes


def reload_config(config):
    """p13: re-read settings.json into `config` (see Config.reload)."""
    return config.reload()
