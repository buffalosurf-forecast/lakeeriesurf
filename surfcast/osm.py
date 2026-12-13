"""OpenStreetMap candidates (open data, ODbL - credit "(c) OpenStreetMap contributors").

Pulls anything tagged sport=surfing, surf shops/schools, and named beaches/piers/breakwaters on Lake Erie, then
drops anything within `min_km` of an existing spot. Most results will be shops (a hint a place is *used*), not breaks.
"""
from __future__ import annotations
import json
import urllib.parse
import urllib.request

from .config import SPOTS
from .geo import haversine_km

BBOX = (41.35, -83.60, 43.00, -78.80)   # S, W, N, E
QUERY = """[out:json][timeout:60];
(
  nwr["sport"~"surf"]({s},{w},{n},{e});
  nwr["shop"="surf"]({s},{w},{n},{e});
  nwr["amenity"="surf_school"]({s},{w},{n},{e});
  nwr["natural"="beach"]["name"]({s},{w},{n},{e});
  nwr["man_made"~"pier|breakwater|groyne"]["name"]({s},{w},{n},{e});
);
out center tags 400;"""


def build_query(bbox=BBOX) -> str:
    s, w, n, e = bbox
    return QUERY.format(s=s, w=w, n=n, e=e)


def parse_overpass(doc: dict) -> list:
    out = []
    for el in doc.get("elements", []):
        tags = el.get("tags", {})
        la = el.get("lat") or (el.get("center") or {}).get("lat")
        lo = el.get("lon") or (el.get("center") or {}).get("lon")
        if la is None or lo is None:
            continue
        kind = ("surf-tagged" if "surf" in tags.get("sport", "") else "surf shop/school" if tags.get("shop") == "surf" or tags.get("amenity") == "surf_school"
                else "beach" if tags.get("natural") == "beach" else tags.get("man_made", "other"))
        out.append({"name": tags.get("name", "(unnamed)"), "lat": la, "lon": lo, "kind": kind, "osm": f"{el.get('type')}/{el.get('id')}"})
    return out


def fetch(bbox=BBOX) -> list:
    req = urllib.request.Request("https://overpass-api.de/api/interpreter", data=urllib.parse.urlencode({"data": build_query(bbox)}).encode(),
                                 headers={"User-Agent": "surfcast-personal-project"})
    with urllib.request.urlopen(req, timeout=90) as r:
        return parse_overpass(json.loads(r.read()))


def new_candidates(found: list, min_km: float = 3.0) -> list:
    out = []
    for f in found:
        if any(haversine_km(f["lat"], f["lon"], s.lat, s.lon) < min_km for s in SPOTS):
            continue
        out.append(f)
    prio = {"surf-tagged": 0, "surf shop/school": 1, "beach": 2}
    return sorted(out, key=lambda f: (prio.get(f["kind"], 9), f["name"]))
