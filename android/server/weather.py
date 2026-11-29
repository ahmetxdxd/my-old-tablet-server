"""Weather from Open-Meteo (no account or key needed)."""

import json
import os
import threading
import time
import urllib.parse
import urllib.request

from common import ValidationError, read_file
from config import load_config, save_config

WEATHER_TTL = 15 * 60
WMO_LABELS = [
    ((0,), "Clear"), ((1,), "Mostly clear"), ((2,), "Partly cloudy"),
    ((3,), "Overcast"), ((45, 48), "Fog"), ((51, 53, 55, 56, 57), "Drizzle"),
    ((61, 63, 65, 66, 67), "Rain"), ((71, 73, 75, 77), "Snow"),
    ((80, 81, 82), "Showers"), ((85, 86), "Snow showers"),
    ((95, 96, 99), "Thunderstorm"),
]
_cache = {"time": 0, "key": None, "data": None}
_air_cache = {"time": 0, "key": None, "data": None}
AIR_TTL = 30 * 60


def settings():
    """Units and refresh interval from the Weather tool's settings."""
    tool = load_config().get("tools", {}).get("weather", {})
    units = tool.get("units") if tool.get("units") in ("metric", "imperial") else "metric"
    interval = tool.get("interval") if isinstance(tool.get("interval"), int) else WEATHER_TTL // 60
    return units, max(5, min(180, interval)) * 60
_lock = threading.Lock()


def system_zone():
    return os.environ.get("TABLET_ZONE") or read_file("/etc/timezone") or "UTC"


def language():
    return load_config().get("language") or "en"


def weather_label(code):
    for codes, label in WMO_LABELS:
        if code in codes:
            return label
    return ""


def fetch_json(url, timeout=12):
    req = urllib.request.Request(url, headers={"User-Agent": "my-tablet-server"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode())


def geocode(name):
    query = urllib.parse.urlencode({"name": name, "count": 1, "language": language(), "format": "json"})
    results = fetch_json("https://geocoding-api.open-meteo.com/v1/search?" + query).get("results") or []
    if not results:
        raise ValidationError(f"no place called '{name}' was found")
    hit = results[0]
    return {"name": hit.get("name", name), "lat": hit["latitude"], "lon": hit["longitude"]}


def forget_place():
    _cache["key"] = None


def weather_location():
    cfg = load_config()
    if cfg.get("location"):
        return cfg["location"]
    zone = system_zone()
    if "/" not in zone:
        return None
    location = geocode(zone.rsplit("/", 1)[1].replace("_", " "))  # first guess: the timezone's city
    cfg = load_config()
    cfg["location"] = location
    save_config(cfg)
    return location


def get_weather():
    """Current conditions and a short forecast. A stale copy beats nothing when offline."""
    with _lock:
        try:
            place = weather_location()
        except (OSError, ValueError, KeyError):
            place = None
        if not place:
            return _cache["data"] or {"error": "Set your city under Settings."}
        units, ttl = settings()
        key = (place["lat"], place["lon"], units)
        if _cache["key"] == key and time.time() - _cache["time"] < ttl:
            return _cache["data"]
        params = {
            "latitude": place["lat"], "longitude": place["lon"], "timezone": "auto", "forecast_days": 5,
            "current": "temperature_2m,apparent_temperature,relative_humidity_2m,weather_code,wind_speed_10m,is_day",
            "daily": "weather_code,temperature_2m_max,temperature_2m_min,sunrise,sunset",
        }
        if units == "imperial":
            params.update(temperature_unit="fahrenheit", wind_speed_unit="mph")
        query = urllib.parse.urlencode(params)
        try:
            raw = fetch_json("https://api.open-meteo.com/v1/forecast?" + query)
            now, daily = raw["current"], raw["daily"]
            data = {
                "place": place["name"], "updated": time.time(), "units": units,
                "sunrise": (daily.get("sunrise") or [None])[0], "sunset": (daily.get("sunset") or [None])[0],
                "current": {"temp": now["temperature_2m"], "feels": now["apparent_temperature"],
                            "humidity": now["relative_humidity_2m"], "wind": now["wind_speed_10m"],
                            "code": now["weather_code"], "label": weather_label(now["weather_code"]),
                            "day": bool(now["is_day"])},
                "days": [{"date": d, "code": c, "label": weather_label(c), "max": hi, "min": lo} for d, c, hi, lo in
                         zip(daily["time"], daily["weather_code"], daily["temperature_2m_max"],
                             daily["temperature_2m_min"])],
            }
        except (OSError, ValueError, KeyError, TypeError) as exc:
            if _cache["key"] == key and _cache["data"]:
                return dict(_cache["data"], stale=True)
            return {"place": place["name"], "error": f"Weather service unreachable ({type(exc).__name__})."}
        _cache.update(time=time.time(), key=key, data=data)
        return data


def get_air():
    """European AQI and particles for the weather location (Open-Meteo air quality, no key)."""
    try:
        place = weather_location()
    except (OSError, ValueError, KeyError):
        place = None
    if not place:
        return {"error": "Set your city in the Weather settings."}
    key = (place["lat"], place["lon"])
    if _air_cache["key"] == key and time.time() - _air_cache["time"] < AIR_TTL:
        return _air_cache["data"]
    query = urllib.parse.urlencode({"latitude": place["lat"], "longitude": place["lon"],
                                    "current": "european_aqi,pm2_5,pm10,ozone"})
    try:
        now = fetch_json("https://air-quality-api.open-meteo.com/v1/air-quality?" + query)["current"]
        aqi = now.get("european_aqi")
        data = {"place": place["name"], "aqi": aqi, "pm2_5": now.get("pm2_5"), "pm10": now.get("pm10"),
                "ozone": now.get("ozone"), "label": aqi_label(aqi), "updated": time.time()}
    except (OSError, ValueError, KeyError, TypeError) as exc:
        if _air_cache["data"]:
            return dict(_air_cache["data"], stale=True)
        return {"place": place["name"], "error": f"Air quality service unreachable ({type(exc).__name__})."}
    _air_cache.update(time=time.time(), key=key, data=data)
    return data


def aqi_label(aqi):
    if not isinstance(aqi, (int, float)):
        return ""
    for limit, label in ((20, "Good"), (40, "Fair"), (60, "Moderate"), (80, "Poor"), (100, "Very poor")):
        if aqi <= limit:
            return label
    return "Extremely poor"
