"""Geometry helpers: great-circle math, point-in-polygon, fetch ray-casting, sunrise/sunset."""
from __future__ import annotations
import math
from datetime import date, datetime, timedelta, timezone

R_KM = 6371.0088


def angdiff(a: float, b: float) -> float:
    """Smallest absolute angle between two compass bearings (0-180)."""
    return abs((a - b + 180.0) % 360.0 - 180.0)


def dest(lat: float, lon: float, bearing: float, km: float) -> tuple[float, float]:
    d = km / R_KM
    b = math.radians(bearing)
    la1, lo1 = math.radians(lat), math.radians(lon)
    la2 = math.asin(math.sin(la1) * math.cos(d) + math.cos(la1) * math.sin(d) * math.cos(b))
    lo2 = lo1 + math.atan2(math.sin(b) * math.sin(d) * math.cos(la1),
                           math.cos(d) - math.sin(la1) * math.sin(la2))
    return math.degrees(la2), math.degrees(lo2)


def point_in_poly(lat: float, lon: float, poly: list[tuple[float, float]]) -> bool:
    inside = False
    n = len(poly)
    j = n - 1
    for i in range(n):
        yi, xi = poly[i]
        yj, xj = poly[j]
        if (yi > lat) != (yj > lat):
            x_cross = (xj - xi) * (lat - yi) / (yj - yi) + xi
            if lon < x_cross:
                inside = not inside
        j = i
    return inside


def fetch_km(poly, lat, lon, bearing_from: float, step: float = 2.0, max_km: float = 450.0) -> float:
    """Open-water distance upwind of (lat, lon) along the bearing the wind blows FROM."""
    d = 0.0
    while d < max_km:
        d += step
        la, lo = dest(lat, lon, bearing_from, d)
        if not point_in_poly(la, lo, poly):
            return max(d - step / 2.0, 0.0)
    return max_km


def effective_fetch_km(poly, lat, lon, bearing_from: float, half_width: float = 42.0, step_deg: float = 6.0) -> float:
    """SPM-style effective fetch: cos-weighted average of radials spread +/- half_width degrees.
    A single ray is far too brittle on Lake Erie (a 20 degree wind shift can change it 4x)."""
    num = den = 0.0
    a = -half_width
    while a <= half_width + 1e-9:
        f = fetch_km(poly, lat, lon, (bearing_from + a) % 360.0)
        w = math.cos(math.radians(a))
        num += f * w * w
        den += w
        a += step_deg
    return num / den if den else 0.0


def haversine_km(la1: float, lo1: float, la2: float, lo2: float) -> float:
    p1, p2 = math.radians(la1), math.radians(la2)
    dp, dl = p2 - p1, math.radians(lo2 - lo1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * R_KM * math.asin(math.sqrt(a))


def bearing_deg(la1: float, lo1: float, la2: float, lo2: float) -> float:
    p1, p2, dl = math.radians(la1), math.radians(la2), math.radians(lo2 - lo1)
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return (math.degrees(math.atan2(y, x)) + 360.0) % 360.0


def shore_normal(poly, lat: float, lon: float, probe_km: float = 4.0) -> float:
    """Bearing pointing from the nearest polygon edge out over the water (i.e. the beach 'facing').
    Coarse: the polygon has vertices every 15-30 km, so verify visually and override when needed."""
    kx = 111.32 * math.cos(math.radians(lat))
    ky = 110.57
    px, py = lon * kx, lat * ky
    best = None
    n = len(poly)
    for i in range(n):
        (y1, x1), (y2, x2) = poly[i], poly[(i + 1) % n]
        ax, ay, bx, by = x1 * kx, y1 * ky, x2 * kx, y2 * ky
        dx, dy = bx - ax, by - ay
        L2 = dx * dx + dy * dy
        t = 0.0 if L2 == 0 else max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / L2))
        cx, cy = ax + t * dx, ay + t * dy
        d = math.hypot(px - cx, py - cy)
        if best is None or d < best[0]:
            best = (d, dx, dy)
    _, dx, dy = best
    edge_brg = (math.degrees(math.atan2(dx, dy)) + 360.0) % 360.0
    for cand in ((edge_brg + 90.0) % 360.0, (edge_brg - 90.0) % 360.0):
        la, lo = dest(lat, lon, cand, probe_km)
        if point_in_poly(la, lo, poly):
            return round(cand)
    return round((edge_brg + 90.0) % 360.0)


def sun_times(lat: float, lon: float, d: date) -> tuple[datetime, datetime]:
    """Sunrise/sunset (UTC, aware) via the standard sunrise equation. lon is east-positive."""
    jd = d.toordinal() + 1721425.0
    n = round(jd - 2451545.0)
    j_star = n - lon / 360.0
    m = (357.5291 + 0.98560028 * j_star) % 360.0
    mr = math.radians(m)
    c = 1.9148 * math.sin(mr) + 0.02 * math.sin(2 * mr) + 0.0003 * math.sin(3 * mr)
    lam = math.radians((m + c + 180.0 + 102.9372) % 360.0)
    j_transit = 2451545.0 + j_star + 0.0053 * math.sin(mr) - 0.0069 * math.sin(2 * lam)
    sin_dec = math.sin(lam) * math.sin(math.radians(23.4397))
    cos_dec = math.cos(math.asin(sin_dec))
    phi = math.radians(lat)
    cos_w = (math.sin(math.radians(-0.833)) - math.sin(phi) * sin_dec) / (math.cos(phi) * cos_dec)
    cos_w = max(-1.0, min(1.0, cos_w))
    w0 = math.degrees(math.acos(cos_w))
    epoch = datetime(2000, 1, 1, 12, tzinfo=timezone.utc)
    to_dt = lambda j: epoch + timedelta(days=j - 2451545.0)
    return to_dt(j_transit - w0 / 360.0), to_dt(j_transit + w0 / 360.0)


def compass(deg: float) -> str:
    pts = ["N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE", "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW"]
    return pts[int((deg % 360) / 22.5 + 0.5) % 16]
