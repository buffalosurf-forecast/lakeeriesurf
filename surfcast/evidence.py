"""Assemble per-spot evidence (cams + posts + model) for the report. Works on real archives or a clearly-synthetic demo."""
from __future__ import annotations
import json
import os
import tempfile
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from . import cams as camlib, crosscheck, social, vision
from .model import Tuning


def hour_at(hours: list, now: datetime):
    t = now.replace(minute=0, second=0, microsecond=0)
    return min(hours, key=lambda h: abs((h.t - t).total_seconds()))


def build(results: dict, now: datetime, root: str, cams: list, posts: list, tuning: Tuning = Tuning()) -> dict:
    """results: {spot_key: (spot, hours)}. Returns {spot_key: evidence dict}."""
    ev = {}
    by_spot = {}
    for c in cams:
        by_spot.setdefault(c.spot, []).append(c)
    for key, (spot, hours) in results.items():
        h = hour_at(hours, now)
        assess_cams = []
        cam_cards = []
        for c in by_spot.get(key, []):
            a = camlib.latest_assessment(root, c, now)
            assess_cams.append(a)
            thumb = vision.thumbnail_b64(a["file"]) if a.get("file") and os.path.exists(a["file"]) else ""
            cam_cards.append({"name": c.name, "kind": c.kind, "t": a.get("t"), "age_min": a.get("age_min"), "status": a.get("status"),
                              "state": a.get("state"), "whitewater": (a.get("features") or {}).get("whitewater"),
                              "quality": (a.get("features") or {}).get("quality"), "knn": (a.get("knn") or {}).get("label") if (a.get("knn") or {}).get("ok") else None,
                              "knn_note": (a.get("knn") or {}).get("reason", ""), "thumb": thumb, "page": c.page_url})
        sp_posts = social.posts_for_spot(posts, key, now)
        res = crosscheck.assess(spot, h, assess_cams, sp_posts, tuning)
        res["cams"] = cam_cards
        res["posts"] = [{"t": p.t.astimezone(timezone.utc).strftime("%m/%d %H:%MZ"), "source": p.source, "text": p.text[:160], "url": p.url, "tag": p.tag,
                         "ft": p.height_ft, "synthetic": p.synthetic,
                         "thumb": p.thumb, "photo": p.photo_note, "mine": p.mine,
                         "t_et": p.t.astimezone(ZoneInfo("America/New_York")).strftime("%a %-I:%M%p")} for p in sp_posts]
        res["as_of"] = h.t.isoformat()
        ev[key] = res
    return ev


def demo_inputs(results: dict, now: datetime) -> tuple:
    """SYNTHETIC cams + posts built from the demo forecast so the pipeline/UI can be exercised end-to-end.
    By construction these 'agree' with the model - except one cam that is deliberately set to disagree."""
    root = tempfile.mkdtemp(prefix="surfcast_demo_")
    demo_cams = [camlib.Cam("demo_hamburg", "SYNTHETIC cam - Hamburg", "surf", "hamburg", roi=vision.SYNTH_ROI, max_age_min=90),
                 camlib.Cam("demo_lesp", "SYNTHETIC cam - Lake Erie SP (forced to disagree)", "harbor", "lesp", roi=vision.SYNTH_ROI, max_age_min=90)]
    demo_cams = [c for c in demo_cams if c.spot in results]
    for c in demo_cams:
        spot, hours = results[c.spot]
        now_h = hour_at(hours, now)
        # labelled 'history' for this cam: 3 calm + 3 surfable frames (synthetic)
        for i, (rough, lab) in enumerate([(0.0, "flat"), (0.03, "flat"), (0.02, "flat"), (0.45, "surfable"), (0.6, "surfable"), (0.5, "surfable")]):
            im = vision.synth_frame(rough, seed=10 + i)
            p = os.path.join(camlib.archive_dir(root, c), f"hist{i}.jpg")
            im.save(p, quality=90)
            rec = {"t": (now - timedelta(days=30 - i)).isoformat(), "file": p, "md5": f"h{i}", "features": vision.features(im, c.roi),
                   "frozen": False, "label": lab, "model_surf_ft": None}
            with open(camlib.library_path(root, c), "a") as f:
                f.write(json.dumps(rec) + "\n")
        rough = 0.02 if c.key == "demo_lesp" else min(0.9, max(0.0, now_h.surf_ft / 6.0))
        im = vision.synth_frame(rough, seed=99, label="SYNTHETIC")
        p = os.path.join(camlib.archive_dir(root, c), "now.jpg")
        im.save(p, quality=90)
        rec = {"t": (now - timedelta(minutes=12)).isoformat(), "file": p, "md5": "now" + c.key, "features": vision.features(im, c.roi),
               "frozen": False, "label": None, "model_surf_ft": now_h.surf_ft}
        with open(camlib.library_path(root, c), "a") as f:
            f.write(json.dumps(rec) + "\n")
    posts = [] if "hamburg" not in results else [social.make_post(now - timedelta(hours=3), "SYNTHETIC post (not real)", "Hamburg is pumping this morning, solid 3-4 ft sets, anyone out?", "", "demo", True)]
    if "hamburg" in results:     # a SYNTHETIC emailed-in report, to show how reports render and get compared with the model
        r = social.make_post(now - timedelta(hours=1), "SYNTHETIC your report (not real)", "Hamburg north end, waist to chest, sloppy but rideable", "", "demo", True)
        r.mine, r.height_ft, r.tag, r.photo_note = True, (2.0, 4.0), "active", "1 photo: whitewater 0.14 → active (uncalibrated; SYNTHETIC)"
        posts.append(r)
    return root, demo_cams, posts
