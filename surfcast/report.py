"""Self-contained interactive HTML report (ECharts via CDN) + optional matplotlib PNG fallback."""
from __future__ import annotations
import json
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from .geo import compass

TZ = ZoneInfo("America/New_York")


def _lab(t: datetime) -> str:
    return t.astimezone(TZ).strftime("%a %m/%d %H:%M")


def _hm(t: datetime) -> str:
    return t.astimezone(TZ).strftime("%-I:%M%p").lower().replace(":00", "")


def build_payload(results: dict, windows: dict, meta: dict, evidence: dict = None, extras: dict = None) -> dict:
    from datetime import timedelta
    evidence = evidence or {}
    spots = []
    for key, (spot, hours) in results.items():
        labels = [_lab(h.t) for h in hours]
        nights, run = [], None
        for i, h in enumerate(hours):
            if not h.daylight and run is None:
                run = i
            if h.daylight and run is not None:
                nights.append([labels[run], labels[i - 1]]); run = None
        if run is not None:
            nights.append([labels[run], labels[-1]])
        prime = set()
        for w in windows[key]:
            t = w.prime_start
            while t < w.prime_end:
                prime.add(t); t += timedelta(hours=1)
        spots.append({
            "key": key, "name": spot.name, "note": spot.note, "facing": spot.face, "region": spot.region, "status": spot.status,
            "sources": list(spot.sources), "km": spot.km_from_buffalo, "lat": spot.lat, "lon": spot.lon,
            "links": [list(l) for l in spot.links],
            "labels": labels,
            "surf": [round(h.surf_ft, 1) for h in hours],
            "noaa": [None if h.noaa_hs_ft is None else round(h.noaa_hs_ft, 1) for h in hours],      # NOAA open-water Hs (ft)
            "open": [round(h.open_ft, 1) for h in hours],                                           # wind model's open-water Hs (ft)
            "ncmp": [h.noaa_cmp for h in hours],
            "period": [round(h.period_s, 1) for h in hours],
            "wind": [round(h.wind_kt, 1) for h in hours],
            "gust": [round(h.gust_kt, 1) for h in hours],
            "dir": [round(h.wind_dir) for h in hours],
            "compass": [compass(h.wind_dir) for h in hours],
            "score": [round(h.score) for h in hours],
            "tier": [h.tier for h in hours],
            "day": [1 if h.daylight else 0 for h in hours],
            "conf": [h.conf for h in hours],
            "prime": [1 if h.t in prime else 0 for h in hours],
            "snow": [h.snow for h in hours],
            "flags": [h.flags for h in hours],
            "nights": nights,
            "evidence": evidence.get(key),
            "windows": [{
                "from": _lab(w.start), "to": _lab(w.end - timedelta(hours=1)),
                "start": _hm(w.start), "end": _hm(w.end),
                "p_start": _hm(w.prime_start), "p_end": _hm(w.prime_end), "p_hours": int((w.prime_end - w.prime_start).total_seconds() // 3600),
                "best": _hm(w.best_hour), "conf": w.conf, "n_hours": len(w.hours),
                "day": w.start.astimezone(TZ).strftime("%a %m/%d"),
                "tier": w.tier, "score": round(w.peak_score), "surf": round(w.peak_surf_ft, 1),
                "period": round(w.peak_period_s, 1), "wind": round(w.wind_kt), "dir": compass(w.wind_dir),
                "gust": round(w.gust_kt), "flags": w.flags, "t0": w.prime_start.timestamp(),
                "verdict": (evidence.get(key) or {}).get("verdict", "model-only"),
                "noaa": next((None if h.noaa_hs_ft is None else round(h.noaa_hs_ft, 1) for h in w.hours if h.t == w.best_hour), None),
                "ncmp": next((h.noaa_cmp for h in w.hours if h.t == w.best_hour), ""),
            } for w in windows[key]],
        })
    return {"meta": meta, "spots": spots, "extras": extras or {}}


def render_html(payload: dict) -> str:
    import os
    with open(os.path.join(os.path.dirname(__file__), "template.html"), encoding="utf-8") as f:
        tpl = f.read()
    return tpl.replace("__PAYLOAD__", json.dumps(payload, separators=(",", ":")).replace("</", "<\\/"))


def write_html(path: str, payload: dict) -> None:
    with open(path, "w", encoding="utf-8") as f:
        f.write(render_html(payload))


def write_png(path: str, spot, hours, wins) -> None:
    """Static fallback / QA chart. Requires matplotlib."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import matplotlib.dates as mdates
    t = [h.t.astimezone(TZ) for h in hours]
    fig, ax = plt.subplots(3, 1, figsize=(11, 8), sharex=True, gridspec_kw={"height_ratios": [3, 2, 2]})
    cols = {"GO": "#2e9e5b", "MARGINAL": "#e0a000", "MESSY": "#c0603a"}
    from datetime import timedelta as _td
    for a in ax:
        for i, h in enumerate(hours):
            if not h.daylight:
                a.axvspan(t[i] - __import__("datetime").timedelta(minutes=30), t[i] + __import__("datetime").timedelta(minutes=30), color="#000", alpha=0.06, lw=0)
        for w in wins:
            a.axvspan(w.start.astimezone(TZ), w.end.astimezone(TZ), color=cols[w.tier], alpha=0.18, lw=0)
    ax[0].fill_between(t, [h.surf_ft for h in hours], color="#2a6fdb", alpha=0.35)
    ax[0].plot(t, [h.surf_ft for h in hours], color="#2a6fdb")
    ax[0].set_ylabel("Est. surf (ft)"); ax[0].set_title(f"{spot.name} - estimated surf, wind, score (shaded = windows, grey = night)")
    ax[1].plot(t, [h.wind_kt for h in hours], color="#222", label="wind kt")
    ax[1].plot(t, [h.gust_kt for h in hours], color="#222", ls="--", lw=0.8, label="gust")
    for i in range(0, len(hours), 3):
        ax[1].annotate(compass(hours[i].wind_dir), (t[i], hours[i].wind_kt), fontsize=6, ha="center", va="bottom")
    ax[1].axhline(20, color="#c33", lw=0.6, ls=":"); ax[1].set_ylabel("Wind (kt)"); ax[1].legend(loc="upper right", fontsize=7)
    ax[2].bar(t, [h.score for h in hours], width=0.03, color="#555")
    ax[2].axhline(35, color="#e0a000", lw=0.8); ax[2].axhline(50, color="#2e9e5b", lw=0.8); ax[2].set_ylabel("Score")
    ax[2].xaxis.set_major_formatter(mdates.DateFormatter("%a %-I%p", tz=TZ)); ax[2].xaxis.set_major_locator(mdates.HourLocator(byhour=[0,12], tz=TZ))
    fig.tight_layout(); fig.savefig(path, dpi=110); plt.close(fig)


