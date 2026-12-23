"""What changes from country to country: message and phone costs, currency, and local time."""

from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import phonenumbers
from phonenumbers import timezone as phone_timezone

from .db import option

COUNTRIES = phonenumbers.SUPPORTED_REGIONS
USD_RATE = 90  # rupees for one US dollar; the owner can change it
# US dollars per WhatsApp message (marketing, utility and replies), from published copies of
# Meta's 1 October 2026 rates. Check Meta's own rate card before launching in a country.
WHATSAPP = {
    "IN": (0.0118, 0.0014), "US": (0.025, 0.0034), "CA": (0.025, 0.0034), "GB": (0.0635, 0.022),
    "DE": (0.1365, 0.055), "FR": (0.0859, 0.03), "ES": (0.0707, 0.02), "IT": (0.0795, 0.03),
    "AE": (0.0576, 0.0157), "SA": (0.0576, 0.0107), "BR": (0.0625, 0.0068), "MX": (0.0397, 0.0085),
    "ID": (0.0411, 0.025),
}  # fmt: skip
# US dollars per minute to a mobile, on top of India's cost. Rough: use your phone provider's rates.
PHONE = {"IN": 0, "US": 0.014, "CA": 0.014, "GB": 0.05, "DE": 0.045, "AU": 0.085, "BR": 0.066, "AE": 0.28}
REPLIES = 10  # in a typical AI chat
MARKUP = 2  # what clients pay for each rupee of extra country cost


def country_of(phone: str) -> str | None:
    try:
        return phonenumbers.region_code_for_number(phonenumbers.parse(phone))
    except phonenumbers.NumberParseException:
        return None


def usd_rate() -> float:
    return option("usd_rate", USD_RATE)


def extra_cost(task: str, country: str | None) -> int:
    """Paise a task costs us beyond India. An unlisted country counts as the dearest one."""
    if task == "call":
        usd = PHONE.get(country, max(PHONE.values()))
    else:
        column = 0 if task == "marketing" else 1
        there = WHATSAPP[country][column] if country in WHATSAPP else max(r[column] for r in WHATSAPP.values())
        usd = (there - WHATSAPP["IN"][column]) * (REPLIES if task == "chat" else 1)
    return round(usd * usd_rate() * 100)


def zones(phone: str, fallback: ZoneInfo) -> list[ZoneInfo]:
    found = []
    try:
        for name in phone_timezone.time_zones_for_number(phonenumbers.parse(phone)):
            found.append(ZoneInfo(name))
    except (phonenumbers.NumberParseException, KeyError, ValueError):
        pass
    return found or [fallback]


def next_time(phone: str, opens: int, closes: int, fallback: ZoneInfo, now: int) -> int | None:
    """None if it's calling hours now where this phone is from, or when it next is."""

    def allowed(at: datetime, where) -> bool:
        return all(opens <= at.astimezone(z).hour < closes for z in where)

    here = zones(phone, fallback)
    start = datetime.fromtimestamp(now, fallback)
    for where in (here, [fallback]):  # a country can be too wide for one shared time
        if allowed(start, where):
            return None
        quarter = start.replace(minute=start.minute // 15 * 15, second=0, microsecond=0)
        for step in range(1, 2 * 96):
            at = datetime.fromtimestamp(quarter.timestamp() + step * 900, fallback)
            if allowed(at, where):
                return int(at.timestamp())
    return now + int(timedelta(days=1).total_seconds())
