"""Wind -> wave -> surf-quality model for fetch-limited wind swell on Lake Erie.

Physics: SPM/CERC deep-water fetch+duration limited wave growth, scaled by WAVE_SCALE to account
for Lake Erie's shallow water (avg depth ~19 m) and imperfect wind input. A decaying residual-swell
state lets waves persist after the wind drops or shifts (the "clean-up" phase surfers wait for).

Everything here is an ESTIMATE meant to rank days/windows, not to predict exact wave heights.
All tunables live in `Tuning` so they can be calibrated against buoys and your own sessions.
"""
from __future__ import annotations
import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Optional

from .config import Spot, fetch_for
from .geo import angdiff, sun_times

G = 9.80665
KT_MS = 0.514444
M_TO_FT = 3.28084


@dataclass
class Tuning:
    wave_scale: float = 0.55        # shallow-lake scaling on SPM Hs (calibrated so 31 kt W for ~12 h at Hamburg ~ 2.0 m, per a Windfinder reading)
    surf_factor: float = 0.80       # nearshore Hs -> typical rideable face height
    swell_tau_h: float = 6.0        # e-folding time of residual swell energy
    dir_exp: float = 0.7            # refraction/obliquity exponent on cos(angle to shore normal)
    go_score: float = 50.0
    marginal_score: float = 35.0
    messy_score: float = 15.0       # big-but-messy tier (experts): surf >= messy_min_ft and score >= this
    messy_min_ft: float = 3.0
    min_surf_ft: float = 1.5
    daylight_pad_min: int = 20      # allow this long before sunrise / after sunset
    wind_scale: float = 1.0         # multiply forecast wind (e.g. 1.1 if grid winds read low over water)
    noaa_weight: float = 0.0        # 0 = NOAA wave guidance is shown/compared only; 0.5 = blend open-water Hs half-and-half with it
    noaa_gap_ft: float = 1.0        # NOAA vs wind-model open-water Hs differ by at least this many ft ...
    noaa_gap_rel: float = 0.4       # ... AND by at least this fraction of the larger one -> flag + one notch lower confidence


@dataclass
class Hour:
    t: datetime                      # aware UTC, top of hour
    wind_kt: float
    wind_dir: float                  # direction wind blows FROM
    gust_kt: float = 0.0
    snow: bool = False
    # filled by the model
    sea_ft: float = 0.0
    swell_ft: float = 0.0
    surf_ft: float = 0.0
    period_s: float = 0.0
    wave_dir: float = 0.0
    score: float = 0.0
    wind_q: float = 0.0
    daylight: bool = True
    tier: str = ""                   # GO / MARGINAL / MESSY / "" (set by run_spot)
    conf: str = "high"               # forecast confidence: high / med / low (lead time + source agreement)
    src: str = ""                    # which forecast source(s) produced the wind: nws, om, nws+om
    spread_kt: float = 0.0           # |difference| between sources' wind speeds
    spread_dir: float = 0.0          # angular difference between sources' wind directions
    flags: list = field(default_factory=list)
    # NOAA/NWS wave guidance (open-water significant wave height at the offshore grid point) - None when not available
    noaa_hs_ft: Optional[float] = None
    noaa_tp_s: Optional[float] = None
    noaa_dir: Optional[float] = None          # direction waves come FROM, if NWS provides it
    open_ft: float = 0.0                      # the wind model's own open-water Hs (before spot direction + surf_factor), for comparison
    noaa_cmp: str = ""                        # "" (no NOAA data) | agree | higher | lower  (NOAA relative to the wind model)


def sea_state(u_kt: float, fetch_km: float, duration_h: float) -> tuple[float, float]:
    """Return (Hs_m, Tp_s) for deep-water fetch/duration-limited growth (before wave_scale)."""
    u = u_kt * KT_MS
    if u < 1.5 or fetch_km < 0.5:
        return 0.0, 0.0
    ua = 0.71 * u ** 1.23
    f = fetch_km * 1000.0
    t = max(duration_h, 0.5) * 3600.0
    f_dur = (t * ua ** 0.34 * G ** 0.33 / 77.23) ** (1 / 0.67)
    f_eff = min(f, f_dur)
    hs = min(1.6e-3 * ua * math.sqrt(f_eff / G), 0.2433 * ua ** 2 / G)
    tp = min(0.2857 * (ua / G) * (G * f_eff / ua ** 2) ** (1 / 3), 8.134 * ua / G)
    return hs, tp


def dir_factor(wave_from: float, facing: float, exp: float) -> float:
    th = angdiff(wave_from, facing)
    if th >= 90:
        return 0.0
    return math.cos(math.radians(th)) ** exp


def _interp(x: float, pts: list) -> float:
    if x <= pts[0][0]:
        return pts[0][1]
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        if x <= x1:
            return y0 + (y1 - y0) * (x - x0) / (x1 - x0)
    return pts[-1][1]


SIZE_PTS = [(0, 0), (1.5, 0), (2.5, 0.35), (4, 0.8), (6, 1.0), (9, 1.0), (12, 0.7), (16, 0.4)]
PERIOD_PTS = [(2, 0.0), (3, 0.2), (4, 0.4), (5, 0.65), (6.5, 0.9), (8, 1.0)]


def wind_quality(u_kt: float, gust_kt: float, wind_from: float, facing: float) -> float:
    """0..1. Offshore / light = clean; strong onshore = chop; >~26 kt = blown out."""
    rel = angdiff(wind_from, facing)
    onshore = math.cos(math.radians(rel))           # +1 onshore, -1 offshore
    base = 0.70 - 0.35 * onshore                    # offshore 1.05 (clipped), side .7, onshore .35
    base = min(base, 1.0)
    speed_f = _interp(u_kt, [(0, 1.0), (12, 1.0), (22, 0.7), (32, 0.4), (40, 0.2)])
    q = base * speed_f
    if gust_kt >= 40:
        q *= 0.8
    return max(0.05, min(1.0, q))


def sustained_hours(hours: list, i: int, max_h: int = 24) -> float:
    """How long wind has been roughly steady (direction within 30 deg, speed >= 60%) up to hour i."""
    cur = hours[i]
    n = 1
    for j in range(i - 1, max(-1, i - max_h), -1):
        h = hours[j]
        if angdiff(h.wind_dir, cur.wind_dir) > 30 or h.wind_kt < 0.6 * cur.wind_kt:
            break
        n += 1
    return float(n)


def run_spot(spot: Spot, hours: list, tuning: Tuning = Tuning()) -> list:
    """Fill model fields on each Hour for one spot (returns new list of Hour copies)."""
    import copy
    out = [copy.copy(h) for h in hours]
    for h in out:
        h.flags = list(h.flags)      # copy.copy is shallow: don't let spot-specific flags leak across spots
    sw_e, sw_t, sw_dir = 0.0, 0.0, 0.0       # residual swell state (energy = Hs^2 in m^2)
    decay = math.exp(-1.0 / tuning.swell_tau_h)
    for i, h in enumerate(out):
        u = h.wind_kt * tuning.wind_scale
        gust = h.gust_kt * tuning.wind_scale
        dur = sustained_hours(out, i)
        f = fetch_for(spot.key, h.wind_dir)
        hs, tp = sea_state(u, f, dur)
        hs *= tuning.wave_scale
        k_ws = dir_factor(h.wind_dir, spot.face, tuning.dir_exp)
        sea_spot = hs * k_ws
        # residual swell carried from previous hour
        sw_e *= decay
        open_m = math.sqrt(max(hs * hs, sw_e))            # open-water Hs the wind model sees (comparable with NOAA's number)
        h.open_ft = open_m * M_TO_FT
        k_sw = dir_factor(sw_dir, spot.face, tuning.dir_exp)
        swell_spot = math.sqrt(sw_e) * k_sw
        hs_spot = math.sqrt(sea_spot ** 2 + swell_spot ** 2)
        if h.noaa_hs_ft is not None and tuning.noaa_weight > 0 and open_m > 0.15:
            # opt-in blend: rescale the spot wave height toward NOAA's open-water Hs. It can only rescale waves the wind
            # model already sees; where the model sees none, the disagreement is flagged below instead of inventing waves.
            w = min(max(tuning.noaa_weight, 0.0), 1.0)
            hs_spot *= min(max(((1 - w) * open_m + w * h.noaa_hs_ft / M_TO_FT) / open_m, 0.3), 2.0)
        # update swell state with the strongest of residual / current sea
        if hs * hs >= sw_e:
            sw_e, sw_t, sw_dir = hs * hs, tp, h.wind_dir
        # dominant period seen at the spot
        if sea_spot >= swell_spot:
            period, wdir = tp, h.wind_dir
        else:
            period, wdir = sw_t, sw_dir
        h.sea_ft = sea_spot * M_TO_FT
        h.swell_ft = swell_spot * M_TO_FT
        h.surf_ft = hs_spot * M_TO_FT * tuning.surf_factor
        h.period_s = period
        h.wave_dir = wdir
        h.wind_q = wind_quality(u, gust, h.wind_dir, spot.face)
        size_s = _interp(h.surf_ft, SIZE_PTS)
        per_s = _interp(period, PERIOD_PTS) if period else 0.0
        h.score = round(100.0 * size_s * (0.45 + 0.55 * per_s) * h.wind_q, 1)
    mark_daylight(spot, out, tuning)
    for h in out:
        h.tier = tier_of(h, tuning)
    for h in out:
        compare_noaa(h, tuning)
    for h in out:
        if h.gust_kt >= 40:
            h.flags.append("Gusts >= 40 kt")
        if h.snow:
            h.flags.append("Snow in forecast")
        if h.surf_ft >= 10:
            h.flags.append("Very large surf")
    return out


def compare_noaa(h: "Hour", tuning: Tuning) -> None:
    """Compare NOAA's open-water Hs with the wind model's. A big gap flags the hour and lowers confidence one notch,
    because two independent estimates that disagree mean the real answer is less certain than either alone."""
    h.noaa_cmp = ""
    if h.noaa_hs_ft is None:
        return
    gap = h.noaa_hs_ft - h.open_ft
    big = abs(gap) >= tuning.noaa_gap_ft and abs(gap) >= tuning.noaa_gap_rel * max(h.noaa_hs_ft, h.open_ft)
    h.noaa_cmp = ("higher" if gap > 0 else "lower") if big else "agree"
    if big:
        flag = "NOAA waves higher than wind model" if gap > 0 else "NOAA waves lower than wind model"
        if flag not in h.flags:
            h.flags.append(flag)
        h.conf = {"high": "med", "med": "low"}.get(h.conf, h.conf)


def mark_daylight(spot: Spot, hours: list, tuning: Tuning) -> None:
    from zoneinfo import ZoneInfo
    tz = ZoneInfo("America/New_York")
    cache = {}
    pad = timedelta(minutes=tuning.daylight_pad_min)
    for h in hours:
        d = h.t.astimezone(tz).date()
        if d not in cache:
            cache[d] = sun_times(spot.lat, spot.lon, d)
        rise, sset = cache[d]
        h.daylight = (rise - pad) <= h.t + timedelta(minutes=30) <= (sset + pad)


RANK = {"GO": 3, "MARGINAL": 2, "MESSY": 1, "": 0}


def annotate_confidence(hours: list, now: datetime) -> None:
    """Lead-time + source-agreement confidence per hour. Wind-only forecasts degrade fast on a lake with short fetch."""
    for h in hours:
        lead = (h.t - now).total_seconds() / 3600.0
        c = 0 if lead <= 36 else 1 if lead <= 72 else 2
        if h.wind_kt >= 8 and (h.spread_kt >= max(5.0, 0.3 * h.wind_kt) or h.spread_dir >= 45):
            c += 1
            if "Sources disagree" not in h.flags:
                h.flags.append("Sources disagree")
        h.conf = ("high", "med", "low")[min(c, 2)]


@dataclass
class Window:
    spot: Spot
    start: datetime                  # whole rideable run (session)
    end: datetime
    peak_score: float
    peak_surf_ft: float
    peak_period_s: float
    wind_kt: float
    wind_dir: float
    gust_kt: float
    tier: str
    flags: list
    best_hour: datetime = None       # peak hour (top of hour, UTC)
    prime_start: datetime = None     # tight 'go now' sub-window around the peak
    prime_end: datetime = None
    conf: str = "high"               # worst confidence among the prime hours
    hours: list = field(default_factory=list)   # every Hour in the run


def tier_of(h: "Hour", tuning: Tuning) -> str:
    if h.surf_ft < tuning.min_surf_ft:
        return ""
    if h.score >= tuning.go_score:
        return "GO"
    if h.score >= tuning.marginal_score:
        return "MARGINAL"
    if h.surf_ft >= tuning.messy_min_ft and h.score >= tuning.messy_score:
        return "MESSY"
    return ""


def prime_hours(run: list, pk_idx: int, frac: float = 0.85, max_len: int = 4) -> tuple:
    """Contiguous hours around the peak that hold >= `frac` of the peak score and the peak's tier (or better).
    Capped at `max_len` hours so a long plateau still yields a tight 'be there' window."""
    pk = run[pk_idx]
    ok = lambda h: h.score >= frac * pk.score and RANK[h.tier] >= RANK[pk.tier]
    lo = hi = pk_idx
    while len(run[lo:hi + 1]) < max_len:
        left = run[lo - 1] if lo > 0 and ok(run[lo - 1]) else None
        right = run[hi + 1] if hi + 1 < len(run) and ok(run[hi + 1]) else None
        if not left and not right:
            break
        if left and (not right or left.score >= right.score):
            lo -= 1
        else:
            hi += 1
    return lo, hi


def find_windows(spot: Spot, hours: list, tuning: Tuning = Tuning(), daylight_only: bool = True) -> list:
    """Sessions = contiguous rideable hours. Each session carries (a) its best hour and (b) a tight PRIME window
    (<= 4 h around the peak, >= 85% of peak score) so the answer to 'when?' is an hour range, not a half-day blob."""
    wins, cur = [], []

    def flush():
        if not cur:
            return
        idx = max(range(len(cur)), key=lambda i: (RANK[cur[i].tier], cur[i].score))
        pk = cur[idx]
        lo, hi = prime_hours(cur, idx)
        order = ["high", "med", "low"]
        conf = max((h.conf for h in cur[lo:hi + 1]), key=order.index)
        flags = sorted({f for x in cur for f in x.flags})
        wins.append(Window(spot, cur[0].t, cur[-1].t + timedelta(hours=1), pk.score, pk.surf_ft,
                           pk.period_s, pk.wind_kt, pk.wind_dir, pk.gust_kt, pk.tier, flags,
                           best_hour=pk.t, prime_start=cur[lo].t, prime_end=cur[hi].t + timedelta(hours=1),
                           conf=conf, hours=list(cur)))

    last_t = None
    for h in hours:
        ok = bool(h.tier) and (h.daylight or not daylight_only)
        if ok and last_t is not None and (h.t - last_t) > timedelta(hours=1) and cur:
            flush(); cur.clear()
        if ok:
            cur.append(h); last_t = h.t
        else:
            if cur:
                flush(); cur.clear()
            last_t = None
    flush()
    return wins
