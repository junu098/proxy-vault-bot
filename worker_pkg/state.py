"""Shared scraper worker state, constants, logging, and cached settings."""

from typing import Optional

from config import DATA_DIR, setup_logging, utc_hour_key, utc_today_str
from storage_pkg import get_db

MAX_PROXIES_PER_COUNTRY = 100_000
MAX_ELITE_PER_COUNTRY = 50
OWNER_BATCH_SIZE = 1000
FLUSH_EVERY_ALIVE = 40
FLUSH_EVERY_CHECKED = 200

TMP_DELIVER_DIR = DATA_DIR / "tmp_deliver"
OWNER_BATCH_DIR = DATA_DIR / "owner_batches"

USER_DAILY_TOTAL_LIMIT = 1000
USER_DAILY_ELITE_RES_LIMIT = 3
VALID_AUTH_MODES = ("dm", "channel", "both", "off")

DEFAULT_WELCOME = (
    "⚡ <b>Proxy Vault</b>\n\n"
    "Freshly verified HTTP, HTTPS, SOCKS4 &amp; SOCKS5 proxies—sorted by anonymity, speed, and IP reputation.\n\n"
    "Choose an option below to get started:"
)

DEFAULT_SETTINGS = {
    "welcome": DEFAULT_WELCOME,
    "max_total": MAX_PROXIES_PER_COUNTRY,
    "max_elite": MAX_ELITE_PER_COUNTRY,
    "auth_notify_mode": "both",
    "auth_only_alive": True,
}

STATE = {
    "date": utc_today_str(),
    "done_for_day": False,
    "paused": False,
    "summary_sent_date": None,
    "pending_summary_date": None,
    "hour_key": utc_hour_key(),
    "hour_scraped": 0,
    "last_sweep_checked": 0,
    "last_sweep_alive": 0,
    "owner_batch": [],
    "owner_batch_num": 1,
}

COUNTRY_NAMES = {
    "US": "United States", "GB": "United Kingdom", "UK": "United Kingdom", "DE": "Germany",
    "FR": "France", "NL": "Netherlands", "CA": "Canada", "AU": "Australia", "IN": "India",
    "SG": "Singapore", "JP": "Japan", "KR": "South Korea", "BR": "Brazil", "RU": "Russia",
    "UA": "Ukraine", "PL": "Poland", "IT": "Italy", "ES": "Spain", "SE": "Sweden",
    "CH": "Switzerland", "NO": "Norway", "FI": "Finland", "DK": "Denmark", "BE": "Belgium",
    "AT": "Austria", "CZ": "Czechia", "RO": "Romania", "BG": "Bulgaria", "HU": "Hungary",
    "TR": "Turkey", "AE": "United Arab Emirates", "SA": "Saudi Arabia", "IL": "Israel",
    "ZA": "South Africa", "EG": "Egypt", "NG": "Nigeria", "KE": "Kenya", "ID": "Indonesia",
    "TH": "Thailand", "VN": "Vietnam", "MY": "Malaysia", "PH": "Philippines", "HK": "Hong Kong",
    "TW": "Taiwan", "CN": "China", "MX": "Mexico", "AR": "Argentina", "CL": "Chile",
    "CO": "Colombia", "PE": "Peru", "NZ": "New Zealand", "IE": "Ireland", "PT": "Portugal",
    "GR": "Greece", "KZ": "Kazakhstan", "PK": "Pakistan", "BD": "Bangladesh", "XX": "Unknown",
}

_logger = setup_logging()
_settings_cache: Optional[dict] = None


def log(msg: str):
    _logger.info(msg)


def _today() -> str:
    return utc_today_str()


def load_settings() -> dict:
    global _settings_cache
    if _settings_cache is not None:
        return dict(_settings_cache)
    merged = dict(DEFAULT_SETTINGS)
    try:
        merged.update(get_db().get_all_settings())
    except Exception:
        pass
    _settings_cache = merged
    return dict(_settings_cache)


def _update_setting(key: str, value):
    global _settings_cache
    if _settings_cache is None:
        load_settings()
    _settings_cache[key] = value
    get_db().set_setting(key, value)


def get_welcome() -> str:
    return str(load_settings().get("welcome", DEFAULT_WELCOME))


def set_welcome(text: str):
    _update_setting("welcome", text)


def get_max_limits() -> tuple[int, int]:
    s = load_settings()
    return int(s.get("max_total", MAX_PROXIES_PER_COUNTRY)), int(s.get("max_elite", MAX_ELITE_PER_COUNTRY))


def set_max_limits(max_total: int, max_elite: int):
    _update_setting("max_total", int(max_total))
    _update_setting("max_elite", int(max_elite))


def get_auth_notify_mode() -> str:
    mode = str(load_settings().get("auth_notify_mode", "both")).lower()
    return mode if mode in VALID_AUTH_MODES else "both"


def set_auth_notify_mode(mode: str):
    m = mode.lower().strip()
    if m in VALID_AUTH_MODES:
        _update_setting("auth_notify_mode", m)


def get_auth_only_alive() -> bool:
    return bool(load_settings().get("auth_only_alive", True))


def set_auth_only_alive(enabled: bool):
    _update_setting("auth_only_alive", bool(enabled))
