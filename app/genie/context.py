"""Bonus: IST time-of-day meal slot and cached Open-Meteo city weather context."""
import time
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

from app.config import settings

_IST = timezone(timedelta(hours=5, minutes=30))
_WEATHER_CACHE: dict[tuple[float, float], tuple[float, dict[str, Any]]] = {}
_CACHE_TTL_SECONDS = 900.0  # 15 minutes per ~11km grid cell

_RAIN_CODES = {51, 53, 55, 56, 57, 61, 63, 65, 66, 67, 80, 81, 82, 95, 96, 99}


def get_meal_slot(now_utc: datetime | None = None) -> tuple[str, str]:
    """Return (slot_name, suggestion_hint) based on India Standard Time."""
    now_ist = (now_utc or datetime.now(timezone.utc)).astimezone(_IST)
    hour = now_ist.hour + now_ist.minute / 60.0
    if 6.0 <= hour < 11.0:
        return ("breakfast", "morning tiffin, dosa, idli, or light breakfast")
    if 11.0 <= hour < 15.5:
        return ("lunch", "filling lunch like thalis, biryanis, bowls, or curries")
    if 15.5 <= hour < 19.0:
        return ("evening snack", "evening snacks, chaat, vada pav, rolls, or desserts")
    if 19.0 <= hour < 23.0:
        return ("dinner", "dinner mains, curries, biryanis, or noodles")
    return ("late-night", "quick-ETA comfort food")


def _describe_weather(temp_c: float | None, code: int | None) -> str:
    if code in _RAIN_CODES:
        return f"rainy ({temp_c:.0f}C) - great for hot, spicy comfort food" if temp_c is not None else "rainy - great for hot comfort food"
    if temp_c is not None:
        if temp_c >= 33.0:
            return f"hot ({temp_c:.0f}C) - light meals, salads, or cool desserts fit well"
        if temp_c <= 20.0:
            return f"cool ({temp_c:.0f}C) - warm curries, soups, or biryani fit well"
        return f"pleasant ({temp_c:.0f}C)"
    return ""


async def fetch_city_weather(lat: float | None, lng: float | None) -> str | None:
    """Fetch current temperature/rain from Open-Meteo with 15-min cache and strict 1.2s timeout."""
    if not settings.enable_weather_context or lat is None or lng is None:
        return None
    key = (round(float(lat), 1), round(float(lng), 1))
    now = time.monotonic()
    cached = _WEATHER_CACHE.get(key)
    if cached and (now - cached[0]) < _CACHE_TTL_SECONDS:
        return _describe_weather(cached[1].get("temp_c"), cached[1].get("code")) or None

    url = (
        f"https://api.open-meteo.com/v1/forecast"
        f"?latitude={key[0]}&longitude={key[1]}&current=temperature_2m,weather_code"
    )
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(1.2, connect=0.8)) as http:
            resp = await http.get(url)
        if resp.status_code != 200:
            return None
        cur = (resp.json() or {}).get("current") or {}
        info = {"temp_c": cur.get("temperature_2m"), "code": cur.get("weather_code")}
        _WEATHER_CACHE[key] = (now, info)
        return _describe_weather(info["temp_c"], info["code"]) or None
    except Exception:
        return None


async def build_context_summary(
    city: str | None,
    lat: float | None,
    lng: float | None,
    now_utc: datetime | None = None,
) -> str:
    slot, hint = get_meal_slot(now_utc)
    now_ist = (now_utc or datetime.now(timezone.utc)).astimezone(_IST)
    parts = [f"- Local time (IST): {now_ist.strftime('%I:%M %p')} ({slot} - {hint})"]
    weather = await fetch_city_weather(lat, lng)
    if weather:
        parts.append(f"- Current weather in {city or 'user city'}: {weather}")
    return "\n".join(parts)