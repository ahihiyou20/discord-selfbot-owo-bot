"""The ONE place that defines how this client presents itself to Discord.

Everything that has to agree with each other lives here: User-Agent, Sec-Ch-Ua*,
super-properties (browser / browser_version / os / os_version) and the REST header set.
Edit CHROME_MAJOR to move the whole profile to another Chrome version.

NOTE: Chrome 157 was reported as the current desktop Stable in early November 2026
(secondary sources, not verified against Google's own release page). Bump it if the
real current major differs. The API / gateway version is NOT touched (stays on v9).
"""
import importlib.util

CHROME_MAJOR = "157"
LOCALE = "en-US"
# Value used when the build number cannot be scraped (the fallback in core/bot.py; the settings.json key
# the old settings.json key was removed in p09).  This is the value that was hard-coded in discum before p01.
DEFAULT_BUILD_NUMBER = 117300

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/%s.0.0.0 Safari/537.36" % CHROME_MAJOR
)
SEC_CH_UA = '"Chromium";v="%s", "Google Chrome";v="%s", "Not.A/Brand";v="99"' % (CHROME_MAJOR, CHROME_MAJOR)

PROFILE = {
    "user_agent": USER_AGENT,
    "sec_ch_ua": SEC_CH_UA,
    "sec_ch_ua_platform": '"Windows"',
    "browser": "Chrome",
    "browser_version": "%s.0.0.0" % CHROME_MAJOR,
    "os": "Windows",
    "os_version": "10",
    "locale": LOCALE,
}


def accept_encoding():
    """Only advertise brotli when a decoder is installed (otherwise bodies are unreadable)."""
    enc = "gzip, deflate"
    for mod in ("brotli", "brotlicffi"):
        try:
            if importlib.util.find_spec(mod) is not None:
                return enc + ", br"
        except Exception:
            pass
    return enc


def rest_headers(token=None):
    """Header set equivalent to what discum sends on REST calls (for code outside discum)."""
    headers = {
        "Accept": "*/*",
        "Accept-Encoding": accept_encoding(),
        "Accept-Language": "%s,%s;q=0.9" % (LOCALE, LOCALE.split("-")[0]),
        "Cache-Control": "no-cache",
        "Pragma": "no-cache",
        "Referer": "https://discord.com/channels/@me",
        "Sec-Ch-Ua": PROFILE["sec_ch_ua"],
        "Sec-Ch-Ua-Mobile": "?0",
        "Sec-Ch-Ua-Platform": PROFILE["sec_ch_ua_platform"],
        "Sec-Fetch-Dest": "empty",
        "Sec-Fetch-Mode": "cors",
        "Sec-Fetch-Site": "same-origin",
        "User-Agent": USER_AGENT,
        "X-Discord-Locale": LOCALE,
        "Origin": "https://discord.com",
    }
    if token:
        headers["Authorization"] = token
    return headers
