"""Social / press corroboration. Honest scope:

  * Reddit: official Data API needs OAuth (register a script app at reddit.com/prefs/apps) and a descriptive User-Agent.
    Free tier ~100 queries/min per client id. Set REDDIT_CLIENT_ID / REDDIT_CLIENT_SECRET / REDDIT_USER_AGENT.
  * Instagram / Facebook / WhatsApp groups / Strava etc.: NO usable public search API for this. Use `load_manual()` -
    paste/export posts (date, text, link) into a JSON/CSV file and they flow through the same matching + scoring.
  * News (e.g. local TV storm-surf coverage) can be added the same way via the manual file.
Posts are evidence ABOUT the day they were made. Many posts describe a session days earlier, or are photos with no caption -
so a post only ever nudges the verdict; it never overrides the physics/cam signal on its own.
"""
from __future__ import annotations
import base64
import csv
import json
import os
import re
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional

from .config import SPOTS

SUBREDDITS = ["Buffalo", "GreatLakes", "greatlakesurfing", "surfing", "Cleveland", "erie", "WNY"]
QUERY = "(surf OR surfing OR waves OR swell) AND (\"Lake Erie\" OR Hamburg OR Dunkirk OR \"Presque Isle\" OR Edgewater OR \"Sturgeon Point\")"

ALIASES = {
    "woodlawn": ["woodlawn"], "hamburg": ["hamburg beach", "hamburg"], "sturgeon": ["sturgeon point", "sturgeon"],
    "wendt": ["wendt"], "bennett": ["bennett beach", "angola"], "evangola": ["evangola"], "point_breeze": ["point breeze"],
    "sunset_bay": ["sunset bay", "cattaraugus"], "gratiot": ["gratiot", "dunkirk", "wright park"], "lesp": ["lake erie state park", "lesp"],
    "barcelona": ["barcelona harbor", "westfield"], "pi_west": ["presque isle", "pie beach"], "pi_east": ["presque isle"],
    "walnut_creek": ["walnut creek"], "conneaut": ["conneaut"], "walnut_beach": ["walnut beach", "ashtabula"],
    "geneva": ["geneva-on-the-lake", "geneva on the lake", "geneva state park", "saybrook"], "mentor": ["mentor headlands", "mentor"],
    "edgewater": ["edgewater", "pinched loaf"], "lakewood": ["lakewood park", "rocky river"], "point_abino": ["point abino", "crystal beach"],
    "port_colborne": ["port colborne"], "port_maitland": ["port maitland"], "port_stanley": ["port stanley"], "port_burwell": ["port burwell"],
}
ACTIVE_WORDS = ("firing", "pumping", "solid", "good waves", "great waves", "clean waves", "glassy", "got waves", "had waves", "waves were", "surfed", "session", "overhead", "double overhead", "chest high", "head high", "shoulder high")
BLOWN_WORDS = ("blown out", "blowout", "choppy", "messy", "unsurfable", "washing machine")
CALM_WORDS = ("flat", "no waves", "dead calm", "glass", "no swell", "lake is flat", "lake was flat")
_FT = re.compile(r"(\d{1,2})\s*(?:-|–|to)\s*(\d{1,2})\s*(?:ft|foot|feet|')", re.I)
_FT1 = re.compile(r"(\d{1,2})\s*(?:ft|foot|feet)\b", re.I)


@dataclass
class Post:
    t: Optional[datetime]
    source: str
    text: str
    url: str = ""
    author: str = ""
    spots: list = field(default_factory=list)
    tag: str = "unknown"              # active | blown_out | calm | unknown
    height_ft: Optional[tuple] = None
    synthetic: bool = False
    thumb: str = ""                   # data-URI thumbnail of an emailed photo (only filled when SURFCAST_PUBLIC_PHOTOS=1)
    photo_note: str = ""              # what the image check saw, e.g. "1 photo: whitewater 0.11 (uncalibrated)"
    mine: bool = False                # True for field reports you / your subscribers emailed in


def extract_signal(text: str) -> tuple:
    tl = text.lower()
    h = None
    m = _FT.search(text)
    if m:
        h = (float(m.group(1)), float(m.group(2)))
    else:
        m = _FT1.search(text)
        if m:
            h = (float(m.group(1)), float(m.group(1)))
    if any(w in tl for w in BLOWN_WORDS):
        tag = "blown_out"
    elif any(w in tl for w in CALM_WORDS) and not any(w in tl for w in ACTIVE_WORDS):
        tag = "calm"
    elif any(w in tl for w in ACTIVE_WORDS) or (h and h[1] >= 2):
        tag = "active"
    else:
        tag = "unknown"
    return tag, h


def match_spots(text: str) -> list:
    tl = text.lower()
    hits = [k for k, al in ALIASES.items() if any(a in tl for a in al)]
    if "pi_west" in hits and "pi_east" in hits:      # ambiguous alias: both Presque Isle halves
        pass
    return hits


def make_post(t, source, text, url="", author="", synthetic=False) -> Post:
    tag, h = extract_signal(text)
    return Post(t, source, text, url, author, match_spots(text), tag, h, synthetic)


def parse_reddit_listing(doc: dict) -> list:
    out = []
    for ch in (doc.get("data") or {}).get("children", []):
        d = ch.get("data", {})
        text = (d.get("title", "") + "\n" + d.get("selftext", "")).strip()
        t = datetime.fromtimestamp(d["created_utc"], tz=timezone.utc) if d.get("created_utc") else None
        url = "https://www.reddit.com" + d["permalink"] if d.get("permalink") else d.get("url", "")
        out.append(make_post(t, f"reddit r/{d.get('subreddit', '?')}", text, url, d.get("author", "")))
    return out


def reddit_token() -> str:
    cid, sec = os.environ.get("REDDIT_CLIENT_ID"), os.environ.get("REDDIT_CLIENT_SECRET")
    if not (cid and sec):
        raise RuntimeError("set REDDIT_CLIENT_ID and REDDIT_CLIENT_SECRET (script app from reddit.com/prefs/apps)")
    ua = os.environ.get("REDDIT_USER_AGENT") or "python:surfcast:v0.2 (by /u/YOUR_USERNAME)"
    req = urllib.request.Request("https://www.reddit.com/api/v1/access_token", data=b"grant_type=client_credentials",
                                 headers={"Authorization": "Basic " + base64.b64encode(f"{cid}:{sec}".encode()).decode(), "User-Agent": ua})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read())["access_token"]


def fetch_reddit(window: str = "week", subs=SUBREDDITS, query: str = QUERY) -> list:
    tok = reddit_token()
    ua = os.environ.get("REDDIT_USER_AGENT") or "python:surfcast:v0.2 (by /u/YOUR_USERNAME)"
    out = []
    for sub in subs:
        q = urllib.parse.urlencode({"q": query, "restrict_sr": 1, "sort": "new", "t": window, "limit": 50})
        req = urllib.request.Request(f"https://oauth.reddit.com/r/{sub}/search?{q}", headers={"Authorization": "bearer " + tok, "User-Agent": ua})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                out += parse_reddit_listing(json.loads(r.read()))
        except Exception:
            continue
    return out


def load_manual(path: str) -> list:
    """JSON list or CSV with columns: date (ISO), source, text, url. Use for Instagram/Facebook/WhatsApp/news you copy in."""
    if not os.path.exists(path):
        return []
    with open(path, newline="") as fh:
        rows = json.load(fh) if path.endswith(".json") else list(csv.DictReader(fh))
    out = []
    for r in rows:
        try:
            t = datetime.fromisoformat(r["date"].replace("Z", "+00:00"))
            if t.tzinfo is None:
                t = t.replace(tzinfo=timezone.utc)
        except Exception:
            t = None
        out.append(make_post(t, r.get("source", "manual"), r.get("text", ""), r.get("url", ""), r.get("author", ""), bool(r.get("synthetic"))))
    return out


def posts_for_spot(posts: list, spot_key: str, around: datetime, hours: float = 36.0) -> list:
    out = []
    for p in posts:
        if spot_key not in p.spots or p.t is None:
            continue
        if abs((p.t - around).total_seconds()) <= hours * 3600:
            out.append(p)
    return sorted(out, key=lambda p: p.t)
