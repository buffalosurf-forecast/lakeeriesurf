"""Live data adapters (stdlib only). All network calls are wrapped so one failure never kills a run.

Sources
  * NWS gridpoint forecast  api.weather.gov  -> hourly wind speed / direction / gust / weather
  * NWS active alerts       api.weather.gov  -> gale warnings, high wind, lake-effect snow, etc.
  * NDBC realtime buoys     ndbc.noaa.gov    -> observed wind / wave height / period / water temp
  * NOAA CO-OPS Buffalo     tidesandcurrents -> observed lake level (seiche / wind setup)

NOTE: v0.1 was written and unit-tested against documented response formats, but could not be run
against the live endpoints from the build sandbox (no internet). First live run may need small fixes.
"""
from __future__ import annotations
import json
import os
import re
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Optional

from .model import Hour

UA = os.environ.get("SURFCAST_CONTACT") or "surfcast-personal-project (set SURFCAST_CONTACT env var to your email)"
KMH_TO_KT = 1 / 1.852
MS_TO_KT = 1 / 0.514444
ALERT_KEYWORDS = ("gale", "high wind", "wind advisory", "small craft", "lake effect", "winter storm",
                  "blizzard", "storm warning", "hazardous seas", "lakeshore flood", "snow squall")


def _get(url: str, timeout: int = 25) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/geo+json, application/json, text/plain"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def get_json(url: str) -> dict:
    return json.loads(_get(url).decode("utf-8"))


# ---------- NWS ----------
def parse_iso_duration(s: str) -> timedelta:
    m = re.fullmatch(r"P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?)?", s)
    if not m:
        raise ValueError(f"bad duration {s!r}")
    d, h, mi = (int(x) if x else 0 for x in m.groups())
    return timedelta(days=d, hours=h, minutes=mi)


def parse_valid_time(vt: str) -> tuple[datetime, timedelta]:
    start_s, dur_s = vt.split("/")
    start = datetime.fromisoformat(start_s.replace("Z", "+00:00")).astimezone(timezone.utc)
    return start, parse_iso_duration(dur_s)


def expand_layer(layer: dict, conv=lambda v: v) -> dict:
    """NWS grid layer -> {hourly datetime(UTC): value}."""
    out = {}
    for item in layer.get("values", []):
        start, dur = parse_valid_time(item["validTime"])
        v = item["value"]
        if v is None:
            continue
        t = start.replace(minute=0, second=0, microsecond=0)
        end = start + dur
        while t < end:
            out[t] = conv(v)
            t += timedelta(hours=1)
    return out


def hours_from_grid(props: dict, start: Optional[datetime] = None) -> list:
    """Build Hour objects from a gridpoint `properties` dict."""
    spd = expand_layer(props.get("windSpeed", {}), lambda v: v * KMH_TO_KT)
    dr = expand_layer(props.get("windDirection", {}))
    gst = expand_layer(props.get("windGust", {}), lambda v: v * KMH_TO_KT)
    wx_layer = props.get("weather", {})
    snow = {}
    for item in wx_layer.get("values", []):
        start_t, dur = parse_valid_time(item["validTime"])
        txt = " ".join(str(c.get("weather", "")) for c in (item.get("value") or []))
        is_snow = "snow" in txt.lower()
        t = start_t.replace(minute=0, second=0, microsecond=0)
        while t < start_t + dur:
            snow[t] = snow.get(t, False) or is_snow
            t += timedelta(hours=1)
    times = sorted(set(spd) & set(dr))
    if start is not None:
        start = start.replace(minute=0, second=0, microsecond=0)
        times = [t for t in times if t >= start]
    out = []
    for t in times:
        s = spd[t]
        out.append(Hour(t=t, wind_kt=s, wind_dir=dr[t], gust_kt=max(gst.get(t, s), s), snow=snow.get(t, False), src="nws"))
    return out


_grid_cache: dict = {}


_pts_cache: dict = {}


def _nws_props(lat: float, lon: float) -> dict:
    """Gridpoint `properties` for a lat/lon (cached: neighbouring spots share grid cells)."""
    key = (round(lat, 4), round(lon, 4))
    if key not in _pts_cache:
        _pts_cache[key] = get_json(f"https://api.weather.gov/points/{lat:.4f},{lon:.4f}")["properties"]["forecastGridData"]
    grid_url = _pts_cache[key]
    if grid_url not in _grid_cache:
        _grid_cache[grid_url] = get_json(grid_url)["properties"]
    return _grid_cache[grid_url]


def fetch_nws_hours(lat: float, lon: float) -> list:
    return hours_from_grid(_nws_props(lat, lon), start=datetime.now(timezone.utc) - timedelta(hours=2))


# ---------- NOAA / NWS wave guidance ----------
# The NWS gridpoint forecast carries a `waveHeight` layer over the Great Lakes. It is the forecaster-reviewed wave guidance
# for that grid cell, produced from NOAA's Great Lakes WAVEWATCH III system (the operational "GLWU" model) - the same
# guidance behind the marine forecast. Stdlib only, no GRIB decoding. Not every cell has it; Canadian waters have no NWS grid.
_LEN_TO_FT = {"m": 3.28084, "ft": 1.0, "cm": 0.0328084, "mm": 0.00328084}


def _uom_tail(layer: dict, default: str) -> str:
    return str(layer.get("uom") or default).split(":")[-1]


def waves_from_grid(props: dict) -> dict:
    """{hour(UTC): {'hs_ft', 'tp_s', 'dir'}} from a gridpoint `properties` dict ({} if the cell has no wave layer)."""
    hl = props.get("waveHeight") or {}
    conv = _LEN_TO_FT.get(_uom_tail(hl, "m"), 3.28084)
    hs = expand_layer(hl, lambda v: float(v) * conv)
    tp = expand_layer(props.get("wavePeriod") or {}, float)
    wd = expand_layer(props.get("waveDirection") or {}, float)
    return {t: {"hs_ft": v, "tp_s": tp.get(t), "dir": wd.get(t)} for t, v in hs.items()}


def fetch_nws_waves(lat: float, lon: float) -> dict:
    return waves_from_grid(_nws_props(lat, lon))


def attach_waves(hours: list, waves: dict) -> int:
    """Copy NOAA wave guidance onto matching Hour objects. Returns how many hours got a value."""
    n = 0
    for h in hours:
        w = waves.get(h.t)
        if w:
            h.noaa_hs_ft, h.noaa_tp_s, h.noaa_dir = w["hs_ft"], w.get("tp_s"), w.get("dir")
            n += 1
    return n


def parse_alerts(doc: dict) -> list:
    out = []
    for f in doc.get("features", []):
        p = f.get("properties", {})
        ev = p.get("event", "")
        if not any(k in ev.lower() for k in ALERT_KEYWORDS):
            continue
        out.append({"event": ev, "headline": p.get("headline", ev),
                    "onset": p.get("onset") or p.get("effective"), "ends": p.get("ends") or p.get("expires"),
                    "severity": p.get("severity", "")})
    return out


def fetch_alerts(lat: float, lon: float) -> list:
    return parse_alerts(get_json(f"https://api.weather.gov/alerts/active?point={lat:.4f},{lon:.4f}"))


# ---------- NDBC ----------
def parse_ndbc_realtime(text: str) -> list:
    lines = [ln for ln in text.splitlines() if ln.strip()]
    hdr = next(ln for ln in lines if ln.startswith("#"))
    cols = hdr.lstrip("#").split()
    rows = []
    for ln in lines:
        if ln.startswith("#"):
            continue
        p = ln.split()
        if len(p) < len(cols):
            continue
        r = dict(zip(cols, p))

        def num(k):
            v = r.get(k)
            return None if v in (None, "MM") else float(v)
        yy, mm, dd, hh, mi = (int(r[k]) for k in ("YY", "MM", "DD", "hh", "mm"))
        wspd, gst, wvht, wtmp = num("WSPD"), num("GST"), num("WVHT"), num("WTMP")
        rows.append({
            "t": datetime(yy, mm, dd, hh, mi, tzinfo=timezone.utc),
            "wdir": num("WDIR"),
            "wspd_kt": None if wspd is None else wspd * MS_TO_KT,
            "gst_kt": None if gst is None else gst * MS_TO_KT,
            "hs_ft": None if wvht is None else wvht * 3.28084,
            "dpd_s": num("DPD"),
            "wtmp_f": None if wtmp is None else wtmp * 9 / 5 + 32,
        })
    rows.sort(key=lambda x: x["t"])
    return rows


def fetch_buoy(station: str, hours: int = 48) -> list:
    rows = parse_ndbc_realtime(_get(f"https://www.ndbc.noaa.gov/data/realtime2/{station}.txt").decode("utf-8", "replace"))
    cut = datetime.now(timezone.utc) - timedelta(hours=hours)
    return [r for r in rows if r["t"] >= cut]


# ---------- CO-OPS ----------
def parse_coops_levels(doc: dict) -> list:
    out = []
    for d in doc.get("data", []):
        try:
            out.append({"t": datetime.strptime(d["t"], "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc), "v": float(d["v"])})
        except (KeyError, ValueError):
            continue
    return out


def fetch_water_level(station: str, hours: int = 72) -> list:
    q = urllib.parse.urlencode({"station": station, "product": "water_level", "datum": "IGLD", "units": "english",
                                "time_zone": "gmt", "format": "json", "range": hours, "application": "surfcast"})
    return parse_coops_levels(get_json(f"https://api.tidesandcurrents.noaa.gov/api/prod/datagetter?{q}"))


# ---------- Open-Meteo (second wind source; also the ONLY source for Ontario spots - NWS has no Canadian grid) ----------
OM_VARS = "wind_speed_10m,wind_direction_10m,wind_gusts_10m,snowfall"


def parse_openmeteo(doc: dict, start: Optional[datetime] = None) -> list:
    """Open-Meteo hourly block (requested with timezone=UTC, wind_speed_unit=kn) -> Hour list. Works for forecast + archive."""
    h = doc.get("hourly") or {}
    out = []
    for i, ts in enumerate(h.get("time", [])):
        t = datetime.fromisoformat(ts).replace(tzinfo=timezone.utc)
        if start is not None and t < start:
            continue
        spd, d, g = h["wind_speed_10m"][i], h["wind_direction_10m"][i], (h.get("wind_gusts_10m") or [None] * (i + 1))[i]
        if spd is None or d is None:
            continue
        sn = (h.get("snowfall") or [0] * (i + 1))[i] or 0
        out.append(Hour(t=t, wind_kt=float(spd), wind_dir=float(d), gust_kt=max(float(g if g is not None else spd), float(spd)),
                        snow=sn > 0, src="om"))
    return out


def fetch_openmeteo_hours(lat: float, lon: float, days: int = 10) -> list:
    q = urllib.parse.urlencode({"latitude": f"{lat:.4f}", "longitude": f"{lon:.4f}", "hourly": OM_VARS,
                                "wind_speed_unit": "kn", "timezone": "UTC", "forecast_days": days})
    return parse_openmeteo(get_json(f"https://api.open-meteo.com/v1/forecast?{q}"),
                           start=datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0) - timedelta(hours=2))


def fetch_openmeteo_archive(lat: float, lon: float, start_day: str, end_day: str) -> list:
    """Historical hourly wind (ERA5-based reanalysis) for hindcasting known surf days. Dates are YYYY-MM-DD."""
    q = urllib.parse.urlencode({"latitude": f"{lat:.4f}", "longitude": f"{lon:.4f}", "start_date": start_day, "end_date": end_day,
                                "hourly": OM_VARS, "wind_speed_unit": "kn", "timezone": "UTC"})
    return parse_openmeteo(get_json(f"https://archive-api.open-meteo.com/v1/archive?{q}"))


def _vec_mean_dir(d1: float, d2: float) -> float:
    import math
    x = math.cos(math.radians(d1)) + math.cos(math.radians(d2))
    y = math.sin(math.radians(d1)) + math.sin(math.radians(d2))
    return (math.degrees(math.atan2(y, x)) + 360.0) % 360.0


def merge_hours(a: list, b: list) -> list:
    """Blend two hourly wind forecasts. Overlap -> mean speed / vector-mean direction, and record the disagreement
    (used later for confidence). Hours only one source covers pass through unchanged."""
    from .geo import angdiff
    bm = {h.t: h for h in b}
    am = {h.t: h for h in a}
    out = []
    for t in sorted(set(am) | set(bm)):
        x, y = am.get(t), bm.get(t)
        if x and y:
            out.append(Hour(t=t, wind_kt=(x.wind_kt + y.wind_kt) / 2, wind_dir=_vec_mean_dir(x.wind_dir, y.wind_dir),
                            gust_kt=max((x.gust_kt + y.gust_kt) / 2, (x.wind_kt + y.wind_kt) / 2), snow=x.snow or y.snow,
                            src="nws+om", spread_kt=abs(x.wind_kt - y.wind_kt), spread_dir=angdiff(x.wind_dir, y.wind_dir)))
        else:
            h = x or y
            out.append(Hour(t=t, wind_kt=h.wind_kt, wind_dir=h.wind_dir, gust_kt=h.gust_kt, snow=h.snow, src=h.src or "nws"))
    return out
