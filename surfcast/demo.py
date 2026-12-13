"""Synthetic scenario for demos/tests: a REPLAY-STYLE storm shaped after the Dec 6-7 2026 warnings
(S gale ahead of a front, W gale behind it, then easing). NOT real observations or a forecast."""
from __future__ import annotations
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from .model import Hour

TZ = ZoneInfo("America/New_York")
ISSUED = datetime(2026, 12, 6, 6, 0, tzinfo=TZ)   # pretend forecast issue time (drives the lead-time confidence in the demo)

# (local "day HH:MM", wind kt, wind-from deg, gust kt)  - keyframes, linearly interpolated
KEYS = [
    ("2026-12-06 06:00", 8, 140, 12), ("2026-12-06 12:00", 14, 170, 20), ("2026-12-06 14:00", 22, 175, 34),
    ("2026-12-06 17:00", 30, 160, 50), ("2026-12-06 22:00", 28, 180, 42), ("2026-12-07 01:00", 25, 200, 36),
    ("2026-12-07 04:00", 28, 235, 40), ("2026-12-07 06:00", 30, 262, 42), ("2026-12-07 10:00", 32, 268, 40),
    ("2026-12-07 14:00", 28, 270, 38), ("2026-12-07 16:00", 24, 268, 32), ("2026-12-07 19:00", 16, 262, 22),
    ("2026-12-07 23:00", 10, 235, 14), ("2026-12-08 06:00", 10, 270, 15), ("2026-12-08 12:00", 18, 235, 26),
    ("2026-12-08 18:00", 20, 235, 25), ("2026-12-09 03:00", 10, 250, 14), ("2026-12-09 12:00", 8, 270, 12),
    ("2026-12-09 23:00", 8, 200, 12),
]


def _lerp_dir(a, b, f):
    d = ((b - a + 180) % 360) - 180
    return (a + d * f) % 360


def build_hours() -> list:
    pts = [(datetime.strptime(k[0], "%Y-%m-%d %H:%M").replace(tzinfo=TZ).astimezone(timezone.utc), *k[1:]) for k in KEYS]
    t, end = pts[0][0], pts[-1][0]
    out = []
    while t <= end:
        for (t0, w0, d0, g0), (t1, w1, d1, g1) in zip(pts, pts[1:]):
            if t0 <= t <= t1:
                f = (t - t0) / (t1 - t0)
                out.append(Hour(t=t, wind_kt=w0 + (w1 - w0) * f, wind_dir=_lerp_dir(d0, d1, f), gust_kt=g0 + (g1 - g0) * f))
                break
        t += timedelta(hours=1)
    return out


def synth_noaa(open_ft: float, t) -> float:
    """SYNTHETIC stand-in for NOAA wave guidance, used only in --demo: tracks the wind model with a gentle wobble, then runs
    much higher through the Dec 7 afternoon so the 'NOAA higher than wind model' flag and confidence drop are visible."""
    import math
    f = 1.0 + 0.15 * math.sin(t.timestamp() / 3600.0 / 5.0)
    if datetime(2026, 12, 7, 17, tzinfo=timezone.utc) <= t <= datetime(2026, 12, 7, 23, tzinfo=timezone.utc):
        f = 1.8
    return round(max(open_ft * f, 0.4), 1)
