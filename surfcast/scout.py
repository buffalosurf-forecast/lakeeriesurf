"""Exposure screening: which stretches of shoreline see the most wind-wave energy for a given orientation?

This is a *geometry* screen on the coarse shoreline polygon (vertices every 15-30 km), NOT a bathymetric analysis.
It answers: "if a 25 kt wind blew for 12 h from every direction, how much wave energy would reach a beach
at this point and orientation?"  Use it to shortlist places worth checking against real bathymetry (bathy.py),
cams, and a drive-by - never as proof a spot breaks well.
"""
from __future__ import annotations
import math
from .config import LAKE_POLY, SPOTS
from .geo import dest, haversine_km, shore_normal, point_in_poly
from .model import sea_state, dir_factor


def sample_shore(poly=LAKE_POLY, step_km: float = 3.0):
    n = len(poly)
    for i in range(n):
        (la1, lo1), (la2, lo2) = poly[i], poly[(i + 1) % n]
        d = haversine_km(la1, lo1, la2, lo2)
        k = max(1, int(d // step_km))
        for j in range(k):
            f = j / k
            yield la1 + (la2 - la1) * f, lo1 + (lo2 - lo1) * f


def exposure(lat: float, lon: float, face: float, fetch_fn) -> tuple:
    """(energy index, aperture degrees) for a beach at lat/lon facing `face`. fetch_fn(lat, lon, bearing)->km."""
    e, ap = 0.0, 0
    for b in range(0, 360, 15):
        f = fetch_fn(lat, lon, b)
        if f < 5:
            continue
        hs, _ = sea_state(25.0, f, 12.0)
        k = dir_factor(b, face, 0.7)
        e += (hs * k) ** 2
        if f >= 40 and k > 0:
            ap += 15
    return e, ap


def scout(min_sep_km: float = 6.0, top: int = 12, bbox=(41.45, 43.0, -81.95, -78.8), exclude_known: bool = True) -> list:
    from .geo import effective_fetch_km
    cache = {}

    def fetch_fn(la, lo, b):
        # step 1.5 km offshore first so we start in open water
        key = (round(la, 3), round(lo, 3), b)
        if key not in cache:
            cache[key] = effective_fetch_km(LAKE_POLY, la, lo, b, half_width=30.0, step_deg=10.0)
        return cache[key]

    cands = []
    for la, lo in sample_shore():
        if not (bbox[0] <= la <= bbox[1] and bbox[2] <= lo <= bbox[3]):
            continue
        face = shore_normal(LAKE_POLY, la, lo)
        off = dest(la, lo, face, 1.5)
        if not point_in_poly(*off, LAKE_POLY):
            continue
        e, ap = exposure(off[0], off[1], face, fetch_fn)
        cands.append({"lat": round(la, 4), "lon": round(lo, 4), "face": face, "energy": e, "aperture_deg": ap})
    cands.sort(key=lambda c: -c["energy"])
    out = []
    for c in cands:
        if exclude_known and any(haversine_km(c["lat"], c["lon"], s.lat, s.lon) < min_sep_km for s in SPOTS):
            continue
        if any(haversine_km(c["lat"], c["lon"], o["lat"], o["lon"]) < min_sep_km for o in out):
            continue
        out.append(c)
        if len(out) >= top:
            break
    return out


def percentile_of_known() -> dict:
    """Where do the already-listed spots sit in the same screen? (sanity check: listed spots should rank high.)"""
    from .geo import effective_fetch_km
    res = {}
    for s in SPOTS:
        la, lo = s.offshore_pt
        res[s.key] = exposure(la, lo, s.face, lambda a, b, br: effective_fetch_km(LAKE_POLY, a, b, br, half_width=30.0, step_deg=10.0))[0]
    return res
