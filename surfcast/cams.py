"""Visual sources: where to look, how to register a camera, and how to archive stills so you build your own history.

HONEST STATE OF PLAY (from the research pass):
  * Surfline lists most NY/PA/OH Lake Erie spots as "No cam". Don't count on a surf cam for most of them.
  * Great Lakes Surf Radar has a few Lake Erie wave cams, refreshed ~every 3 hours - a 'did it look rough' check, not live.
  * Windfinder reports no webcams near Dunkirk. Buffalo-area public cams are mostly skyline/harbor/traffic - they may
    or may not frame open water. 511NY cameras are road views.
  * NO historical camera archive exists in public. The only way to get 'prior visuals for known surfable periods' is to
    start archiving stills now (capture_all) and label them. Wayback-style archives of live feeds are patchy at best.
  * Each camera's terms of use differ: check before scraping/archiving anything beyond personal use.

So this module ships (a) a directory of places to find cameras, (b) a registry format for the specific cameras YOU
confirm are useful (direct still-image URL + water ROI), and (c) archive + labelling tools. No camera is pre-wired.
"""
from __future__ import annotations
import hashlib
import json
import os
import urllib.request
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from typing import Optional

from . import vision

DIRECTORIES = [
    {"name": "Great Lakes Surf Radar - Erie dashboard", "kind": "surf/wave cams", "url": "https://surfradar.info/publ/dashboards/erie/6",
     "note": "Lists many Lake Erie spots and a few wave cams; per its page, refreshed ~every 3 h."},
    {"name": "Lake Erie Dashboard", "kind": "aggregator", "url": "https://lakeeriedashboard.com/",
     "note": "Claims several webcam sources alongside buoys/weather; confirm which are lake-facing."},
    {"name": "Lake Erie webcam list (lakeeriefish.com)", "kind": "harbor/shore cams", "url": "https://lakeeriefish.com/lake-erie-webcams/",
     "note": "Mostly OH cams (Catawba, Sandusky, Huron...) plus Walnut Creek PA and Westfield NY."},
    {"name": "Lake Erie links (lakerart.com)", "kind": "directory", "url": "https://lakerart.com/links.htm",
     "note": "Link collection; includes webcam links."},
    {"name": "Windfinder - Dunkirk webcams", "kind": "negative result", "url": "https://www.windfinder.com/webcams/dunkirk_lake_erie",
     "note": "States no nearby webcams as of the research pass."},
    {"name": "511NY traffic cameras", "kind": "highway cams", "url": "https://511ny.org/",
     "note": "Road views (e.g. lakeshore stretches of I-190 / NY-5 / Skyway). Only useful where the lake is in frame; check each."},
    {"name": "NOAA GLERL WW3 (modelled waves)", "kind": "model (not a cam)", "url": "https://glerl.noaa.gov/emf/waves/WW3/loww3.html",
     "note": "Cited by r/greatlakesurfing as the go-to Great Lakes wave guidance. Worth wiring in as a THIRD opinion."},
]


@dataclass
class Cam:
    key: str
    name: str
    kind: str                     # surf | harbor | highway | weather | skyline
    spot: str                     # nearest spot key
    still_url: str = ""           # DIRECT image URL (jpg/png). Leave empty if you only have a page/stream.
    page_url: str = ""
    roi: tuple = (0.0, 0.0, 1.0, 1.0)   # water-only crop, fractions of the frame
    bearing: Optional[float] = None     # compass direction the camera looks (helps judge whether it sees the lake)
    max_age_min: int = 60               # frames older than this are 'stale'
    note: str = ""


def load_registry(path: str = "cams.local.json") -> list:
    """User-confirmed cameras. See cams.local.example.json for the format."""
    if not os.path.exists(path):
        return []
    with open(path) as f:
        raw = json.load(f)
    out = []
    for r in raw:
        r = dict(r)
        r["roi"] = tuple(r.get("roi", (0, 0, 1, 1)))
        out.append(Cam(**r))
    return out


def _get(url: str, timeout: int = 20) -> tuple:
    req = urllib.request.Request(url, headers={"User-Agent": os.environ.get("SURFCAST_CONTACT") or "surfcast-personal-project"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read(), dict(r.headers)


def archive_dir(root: str, cam: Cam) -> str:
    d = os.path.join(root, "cams", cam.key)
    os.makedirs(d, exist_ok=True)
    return d


def library_path(root: str, cam: Cam) -> str:
    return os.path.join(archive_dir(root, cam), "library.jsonl")


def read_library(root: str, cam: Cam) -> list:
    p = library_path(root, cam)
    if not os.path.exists(p):
        return []
    with open(p) as f:
        return [json.loads(ln) for ln in f if ln.strip()]


def archive_still(root: str, cam: Cam, data: bytes, headers: dict, now: datetime, model_surf_ft: Optional[float] = None) -> dict:
    """Save a still + its features. Detects duplicate/frozen frames (same hash as the previous capture)."""
    d = archive_dir(root, cam)
    h = hashlib.md5(data).hexdigest()
    lib = read_library(root, cam)
    frozen = bool(lib) and lib[-1].get("md5") == h
    fn = os.path.join(d, now.strftime("%Y%m%dT%H%MZ") + ".jpg")
    with open(fn, "wb") as f:
        f.write(data)
    feats = vision.features(data, cam.roi)
    rec = {"t": now.isoformat(), "file": fn, "md5": h, "features": feats, "frozen": frozen, "label": None,
           "model_surf_ft": model_surf_ft, "last_modified": headers.get("Last-Modified")}
    with open(library_path(root, cam), "a") as f:
        f.write(json.dumps(rec) + "\n")
    return rec


def capture_all(root: str, cams: list, model_surf_lookup=lambda spot_key: None) -> list:
    """Fetch each registered cam's still and archive it. Failures are returned, not raised."""
    now = datetime.now(timezone.utc)
    out = []
    for c in cams:
        if not c.still_url:
            out.append({"cam": c.key, "error": "no still_url configured"})
            continue
        try:
            data, hdr = _get(c.still_url)
            rec = archive_still(root, c, data, hdr, now, model_surf_lookup(c.spot))
            rec["cam"] = c.key
            out.append(rec)
        except Exception as e:
            out.append({"cam": c.key, "error": str(e)[:100]})
    return out


def label_frame(root: str, cam: Cam, t_iso: str, label: str) -> bool:
    """Attach a human label (flat | small | surfable | blown_out | big) to an archived frame."""
    lib = read_library(root, cam)
    hit = False
    for r in lib:
        if r["t"].startswith(t_iso):
            r["label"], hit = label, True
    if hit:
        with open(library_path(root, cam), "w") as f:
            for r in lib:
                f.write(json.dumps(r) + "\n")
    return hit


def latest_assessment(root: str, cam: Cam, now: datetime) -> dict:
    """Newest archived frame + staleness + comparison with this camera's own labelled history."""
    lib = read_library(root, cam)
    if not lib:
        return {"cam": cam.key, "status": "no frames archived yet"}
    last = lib[-1]
    t = datetime.fromisoformat(last["t"])
    age = (now - t).total_seconds() / 60.0
    prior = [e for e in lib[:-1] if e.get("label")]
    nn = vision.nearest(last["features"], prior)
    stale = age > cam.max_age_min or last.get("frozen")
    return {"cam": cam.key, "name": cam.name, "kind": cam.kind, "spot": cam.spot, "t": last["t"], "age_min": round(age),
            "stale": bool(stale), "features": last["features"], "state": vision.sea_state_label(last["features"]),
            "knn": nn, "file": last["file"], "status": "stale/frozen" if stale else "ok"}
