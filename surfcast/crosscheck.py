"""Fuse model + camera + social evidence into a verdict, and hindcast known sessions to test the model.

Categories are deliberately coarse (calm / active) because that is what a still image or a caption can support:
  model  active = estimated surf >= min_surf_ft   |  calm otherwise
  cam    active = whitewater fraction high         |  calm = low   ('small' counts as calm unless model also small)
  social tag active/blown_out -> active            |  calm -> calm  (unknown ignored)
Verdicts: corroborated / contradicted / mixed / model-only (no usable evidence).
"""
from __future__ import annotations
from datetime import datetime, timedelta, timezone
from statistics import median
from typing import Optional

from .model import Hour, Tuning, run_spot


def model_cat(h: Hour, tuning: Tuning) -> str:
    return "active" if h.surf_ft >= tuning.min_surf_ft else "calm"


def cam_cat(a: dict) -> Optional[str]:
    if not a or a.get("status") != "ok":
        return None
    knn = a.get("knn") or {}
    if knn.get("ok"):
        return "active" if knn["label"] in ("surfable", "blown_out", "big", "active") else "calm"
    return {"calm": "calm", "small": "calm", "active": "active"}.get(a.get("state"))


def assess(spot, hour: Hour, cam_assessments: list, posts: list, tuning: Tuning = Tuning()) -> dict:
    m = model_cat(hour, tuning)
    sig, reasons = [], []
    for a in cam_assessments:
        c = cam_cat(a)
        if c is None:
            reasons.append(f"cam {a.get('name', a.get('cam'))}: {a.get('status', 'unusable')}")
            continue
        how = "matches labelled history" if (a.get("knn") or {}).get("ok") else "uncalibrated whitewater threshold"
        sig.append(("cam", c, f"cam {a.get('name', a['cam'])} looks {c} ({how}; whitewater {a['features']['whitewater']:.2f}, {a['age_min']} min old)"))
    for p in posts:
        if p.tag == "unknown":
            continue
        c = "calm" if p.tag == "calm" else "active"
        sig.append(("social", c, f"{p.source} {p.t.astimezone(timezone.utc):%m/%d %H:%MZ}: \"{p.text[:90].strip()}\" -> {p.tag}" + (" [SYNTHETIC]" if p.synthetic else "")))
    for p in posts:                   # reported size vs the model's face height = the most direct calibration signal there is
        if p.height_ft and p.mine:
            mid = (p.height_ft[0] + p.height_ft[1]) / 2
            ratio = f"{mid / hour.surf_ft:.1f}x" if hour.surf_ft >= 0.3 else "model saw almost nothing"
            reasons.append(f"report said {p.height_ft[0]:g}–{p.height_ft[1]:g} ft vs model ~{hour.surf_ft:.1f} ft ({ratio})")
    agree = [s for s in sig if s[1] == m]
    dis = [s for s in sig if s[1] != m]
    if not sig:
        verdict = "model-only"
    elif agree and not dis:
        verdict = "corroborated"
    elif dis and not agree:
        verdict = "contradicted"
    else:
        verdict = "mixed"
    return {"verdict": verdict, "model": m, "model_surf_ft": round(hour.surf_ft, 1),
            "agree": [s[2] for s in agree], "disagree": [s[2] for s in dis], "notes": reasons}


def hindcast_session(spot, session: dict, hours: list, tuning: Tuning = Tuning()) -> dict:
    """session = {'date': 'YYYY-MM-DD', 'claim': 'active'|'calm', ...}; hours = observed/reanalysis wind Hours covering date +/- 1 day."""
    out = run_spot(spot, hours, tuning)
    d0 = datetime.fromisoformat(session["date"]).replace(tzinfo=hours[0].t.tzinfo)
    win = [h for h in out if d0 - timedelta(hours=6) <= h.t <= d0 + timedelta(hours=30) and h.daylight]
    if not win:
        return {"id": session.get("id"), "ok": False, "reason": "no daylight hours in range"}
    pk = max(win, key=lambda h: h.surf_ft)
    cat = model_cat(pk, tuning)
    return {"id": session.get("id"), "ok": True, "peak_surf_ft": round(pk.surf_ft, 1), "peak_t": pk.t.isoformat(), "tier": pk.tier or "-",
            "model": cat, "claim": session["claim"], "agree": cat == session["claim"]}


def suggest_wave_scale(results: list, current: float, target_ft: float = 2.5) -> Optional[dict]:
    """If >= 3 sessions claimed 'active' and the model's peak is systematically low/high vs a nominal rideable size, nudge wave_scale."""
    act = [r for r in results if r.get("ok") and r["claim"] == "active" and r["peak_surf_ft"] > 0.1]
    if len(act) < 3:
        return None
    ratio = median(target_ft / r["peak_surf_ft"] for r in act)
    new = max(0.7 * current, min(1.5 * current, current * ratio))
    return {"n": len(act), "median_peak_ft": round(median(r["peak_surf_ft"] for r in act), 1), "suggested_wave_scale": round(new, 2),
            "caveat": "Crude: assumes known-surfable days were ~2.5 ft face. Replace target_ft with what you actually rode."}
