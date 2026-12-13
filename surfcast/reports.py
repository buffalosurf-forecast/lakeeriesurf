"""Field reports by email: plain-language notes and photos you (or people on your subscriber list) send in.

How it works (no server, nothing to host):
  1. Each digest email has a "Send a report" button (and you can simply Reply). Either way it lands in the mailbox the
     digest is sent from (SURFCAST_SMTP_USER) with a subject containing SURFREPORT or "Lake Erie surf".
  2. Every scheduled run reads the last few days of such mail over IMAP (same app password as sending), turns each message
     into a `social.Post` flagged `mine=True`, and feeds it to the normal evidence pipeline: it can corroborate or contradict
     the model for that spot/time, and any size you give is compared with the model's estimate (calibration signal).
  3. The mailbox IS the storage: runs are stateless, so a report is picked up for ~3 days, then ages out. Nothing is deleted
     or marked read. Only messages matching the subject filter are fetched at all.

Honest limits
  * Only senders on the allow-list count: SURFCAST_REPORT_SENDERS + SURFCAST_MAIL_TO + subscriber emails + the SMTP user.
    Mail whose Authentication-Results show dkim/spf/dmarc FAIL is rejected. A forged "From" is still conceivable, which is why a
    report only ever nudges the verdict (it never overrides the physics) and is labelled as a report.
  * Text is read by keyword rules (the same ones used for posts) - there is no AI model in the loop. Size can be a number
    ("3-4 ft") or surfer words ("waist to chest").
  * Photos are NOT understood. Pillow measures whitewater/contrast (uncalibrated), reads EXIF time + GPS (to guess the spot),
    and that is it. Phone photos of a beach are not a camera with a fixed view, so the photo signal is only used when your text
    gives none. Photos are not published unless SURFCAST_PUBLIC_PHOTOS=1 (the report page is public).
"""
from __future__ import annotations
import email
import html as htmllib
import imaplib
import io
import math
import os
import re
from datetime import datetime, timedelta, timezone
from email import policy
from email.utils import parseaddr, parsedate_to_datetime
from zoneinfo import ZoneInfo

from . import social, vision
from .config import SPOTS
from .geo import haversine_km

ET = ZoneInfo("America/New_York")
SUBJECT_TOKENS = ("SURFREPORT", "Lake Erie surf")
MAX_MSGS, MAX_BYTES, MAX_PHOTOS = 25, 15_000_000, 3
_MON = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")

# surfer words -> approximate face height in feet (deliberately coarse)
BODY_FT = [("double overhead", (10, 14)), ("overhead", (6, 8)), ("head high", (4, 6)), ("head-high", (4, 6)), ("shoulder", (3, 4)),
           ("chest", (3, 4)), ("waist", (2, 3)), ("thigh", (1.5, 2.5)), ("knee", (1, 2)), ("ankle", (0.5, 1)), ("flat", (0, 0))]
KEYS = ("spot", "when", "size", "conditions", "wind", "notes", "report")
_NUM = r"(\d+(?:\.\d+)?)"
_RANGE = re.compile(_NUM + r"\s*(?:-|–|to)\s*" + _NUM)
_ONE = re.compile(_NUM)


def allowed_senders(env=os.environ) -> set:
    out = set()
    for var in ("SURFCAST_REPORT_SENDERS", "SURFCAST_MAIL_TO", "SURFCAST_SMTP_USER"):
        out |= {x.strip().lower() for x in re.split(r"[,; ]+", env.get(var) or "") if "@" in x}
    try:
        from .notify import load_subscribers
        out |= {s.email.lower() for s in load_subscribers(env)}
    except Exception:
        pass
    return out


def _imap_date(d: datetime) -> str:
    return f"{d.day:02d}-{_MON[d.month - 1]}-{d.year}"          # IMAP wants English month names whatever the locale


def fetch_raw(env=os.environ, days: int = 3, now: datetime = None) -> list:
    """Raw RFC822 bytes of recent candidate messages (read-only; nothing is marked read or deleted)."""
    user, pw = env.get("SURFCAST_SMTP_USER"), env.get("SURFCAST_SMTP_PASS")
    if not (user and pw):
        raise RuntimeError("no mailbox credentials (SURFCAST_SMTP_USER / SURFCAST_SMTP_PASS)")
    since = _imap_date((now or datetime.now(timezone.utc)) - timedelta(days=days))
    out = []
    box = imaplib.IMAP4_SSL(env.get("SURFCAST_IMAP_HOST") or "imap.gmail.com", timeout=30)
    try:
        box.login(user, pw)
        box.select("INBOX", readonly=True)
        crit = ["SINCE", since, "OR", "SUBJECT", SUBJECT_TOKENS[0], "SUBJECT", f'"{SUBJECT_TOKENS[1]}"']
        typ, data = box.search(None, *crit)
        ids = (data[0] or b"").split()[-MAX_MSGS:]
        for i in reversed(ids):
            typ, parts = box.fetch(i, "(BODY.PEEK[])")
            for p in parts:
                if isinstance(p, tuple) and len(p[1]) <= MAX_BYTES:
                    out.append(p[1])
    finally:
        try:
            box.logout()
        except Exception:
            pass
    return out


# ---------------------------------------------------------------- text
def _plain_body(msg) -> str:
    part = msg.get_body(preferencelist=("plain", "html"))
    if part is None:
        return ""
    txt = part.get_content()
    if part.get_content_type() == "text/html":
        txt = re.sub(r"(?is)<(script|style).*?</\1>", " ", txt)
        txt = re.sub(r"(?i)<br\s*/?>|</p>|</div>", "\n", txt)
        txt = htmllib.unescape(re.sub(r"<[^>]+>", " ", txt))
    return txt


def strip_quotes(text: str) -> str:
    """Keep only what the person just wrote: drop quoted replies, 'On … wrote:' trailers, signatures."""
    keep = []
    for ln in text.replace("\r", "").split("\n"):
        s = ln.strip()
        if re.match(r"^On .{5,120}wrote:?$", s) or re.match(r"^-{2,}\s*(Original|Forwarded)", s, re.I) or re.match(r"^From:\s.+@", s) \
                or s in ("--", "-- ") or s.lower().startswith("sent from my"):
            break
        if s.startswith(">"):
            continue
        keep.append(ln)
    return "\n".join(keep).strip()


def parse_fields(text: str) -> tuple:
    """-> (fields dict from 'Key: value' lines, free text made of the remaining lines + the values)."""
    fields, free = {}, []
    for ln in text.split("\n"):
        m = re.match(r"^\s*(" + "|".join(KEYS) + r")(?:\s*\([^)]*\))?\s*[:=-]\s*(.*)$", ln, re.I)
        if m:
            v = m.group(2).strip()
            if v and not v.startswith("(") :
                fields[m.group(1).lower()] = v
        elif ln.strip() and not ln.strip().startswith("(attach"):
            free.append(ln.strip())
    return fields, " ".join(free + [v for k, v in fields.items() if k not in ("spot", "when")])      # "When: now" is not content


def parse_height(size_text: str, text: str):
    """Numeric size first (the Size: line, assumed feet), then 'x-y ft' in free text, then surfer words."""
    for src in (size_text or "", ):
        m = _RANGE.search(src)
        if m:
            a, b = sorted((float(m.group(1)), float(m.group(2))))
            return (a, b)
        m = _ONE.search(src)
        if m:
            return (float(m.group(1)),) * 2
    tag, h = social.extract_signal(text)
    if h:
        return h
    tl = (size_text + " " + text).lower()
    spans = []
    for word, rng in BODY_FT:                       # "waist to chest" -> span both words; consume each match so "double overhead" isn't also "overhead"
        if word in tl:
            tl = tl.replace(word, " ")
            spans.append(rng)
    real = [r for r in spans if r != (0, 0)]
    if real:
        return (min(r[0] for r in real), max(r[1] for r in real))
    return (0.0, 0.0) if spans else None


# ---------------------------------------------------------------- photos
def _exif_info(im):
    """-> (datetime or None [naive local], (lat, lon) or None)."""
    try:
        ex = im.getexif()
        ifd = ex.get_ifd(0x8769)
        raw = ifd.get(0x9003) or ex.get(0x0132)
        dt = datetime.strptime(str(raw), "%Y:%m:%d %H:%M:%S") if raw else None
    except Exception:
        dt = None
    gps = None
    try:
        g = im.getexif().get_ifd(0x8825)
        if g and 2 in g and 4 in g:
            def deg(v):
                d, m, s = (float(x) for x in v)
                return d + m / 60 + s / 3600
            lat, lon = deg(g[2]) * (-1 if g.get(1) == "S" else 1), deg(g[4]) * (-1 if g.get(3) == "W" else 1)
            if abs(lat) <= 90 and abs(lon) <= 180:
                gps = (lat, lon)
    except Exception:
        gps = None
    return dt, gps


def nearest_spot(lat: float, lon: float, within_km: float = 4.0):
    best = min(SPOTS, key=lambda s: haversine_km(lat, lon, s.lat, s.lon))
    return best.key if haversine_km(lat, lon, best.lat, best.lon) <= within_km else None


def analyse_photos(msg, public: bool = False) -> dict:
    out = {"n": 0, "skipped": 0, "state": None, "ww": None, "quality": None, "thumb": "", "t": None, "spot": None}
    for part in msg.iter_attachments():
        if part.get_content_maintype() != "image":
            continue
        if out["n"] >= MAX_PHOTOS:
            out["skipped"] += 1
            continue
        try:
            from PIL import ImageOps
            raw = vision.Image.open(io.BytesIO(part.get_content()))
            dt, gps = _exif_info(raw)
            im = ImageOps.exif_transpose(raw).convert("RGB")      # phones store rotation in EXIF
        except Exception:
            out["skipped"] += 1                      # e.g. HEIC without a decoder, corrupt file
            continue
        f = vision.features(im, roi=(0.0, 0.25, 1.0, 1.0))      # skip the top quarter (sky) - a guess, not a calibrated ROI
        out["n"] += 1
        if out["state"] is None:
            out.update(state=vision.sea_state_label(f), ww=f["whitewater"], quality=f["quality"], t=dt, spot=nearest_spot(*gps) if gps else None)
            if public:
                out["thumb"] = vision.thumbnail_b64(im)
    return out


# ---------------------------------------------------------------- one message -> one Post
def parse_message(raw: bytes, allowed: set = None, now: datetime = None, public_photos: bool = False):
    """-> (Post | None, reason_if_skipped)."""
    msg = email.message_from_bytes(raw, policy=policy.default)
    if msg["X-Surfcast"]:
        return None, "own digest"
    sender = parseaddr(str(msg["From"] or ""))[1].lower()
    if allowed is not None and sender not in allowed:
        return None, f"sender not allowed ({sender or 'unknown'})"
    auth = " ".join(str(h) for h in msg.get_all("Authentication-Results") or []).lower()
    if re.search(r"\b(dkim|spf|dmarc)=fail\b", auth):
        return None, "failed sender authentication"
    try:
        t = parsedate_to_datetime(str(msg["Date"])).astimezone(timezone.utc)
    except Exception:
        t = now or datetime.now(timezone.utc)
    subject = str(msg["Subject"] or "")
    body = strip_quotes(_plain_body(msg))
    fields, free = parse_fields(body)
    photos = analyse_photos(msg, public_photos)
    if not free.strip() and not photos["n"]:
        return None, "empty (no text or readable photo)"
    # photo time (EXIF, assumed Eastern) wins if it is plausibly earlier than the email
    if photos["t"]:
        pt = photos["t"].replace(tzinfo=ET).astimezone(timezone.utc)
        if t - timedelta(days=3) <= pt <= t + timedelta(minutes=5):
            t = pt
    spot_text = fields.get("spot", "")
    spots = social.match_spots(spot_text) or social.match_spots(subject) or social.match_spots(free)
    spot_src = "text"
    if not spots and photos["spot"]:
        spots, spot_src = [photos["spot"]], "photo GPS"
    tag, h = social.extract_signal(free)
    height = parse_height(fields.get("size", ""), free)
    if height and not h:
        h = height
    if tag == "unknown":
        if h and h[1] >= 1.5:
            tag = "active"
        elif h and h[1] < 1.0:
            tag = "calm"
        elif photos["state"] in ("calm", "active"):     # photo only breaks a tie when the words said nothing
            tag = photos["state"]
    note = ""
    if photos["n"]:
        note = f"{photos['n']} photo{'s' if photos['n'] > 1 else ''}: whitewater {photos['ww']:.2f} → {photos['state']} (uncalibrated; quality {photos['quality']})"
    if photos["skipped"]:
        note += (" · " if note else "") + f"{photos['skipped']} image(s) unreadable/skipped"
    text = (free or "(photo only)")[:400]
    p = social.Post(t, "Your report", text, "", sender, spots, tag, h, False, photos["thumb"], note, True)
    return p, ("" if spots else "no spot recognised - say which beach, e.g. 'Spot: Hamburg'") + ("" if not spots or spot_src == "text" else f"spot guessed from {spot_src}")


def load_reports(env=os.environ, now: datetime = None, days: int = 3) -> tuple:
    """-> (posts, info lines). Never raises: problems come back as info lines."""
    info, posts = [], []
    try:
        raws = fetch_raw(env, days, now)
    except Exception as e:
        return [], [f"reports: could not read mailbox ({str(e)[:70]})"]
    allowed = allowed_senders(env)
    public = (env.get("SURFCAST_PUBLIC_PHOTOS") or "") == "1"
    skipped = {}
    for raw in raws:
        try:
            p, why = parse_message(raw, allowed, now, public)
        except Exception as e:
            skipped["unreadable"] = skipped.get("unreadable", 0) + 1
            continue
        if p is None:
            key = why.split(" (")[0]
            skipped[key] = skipped.get(key, 0) + 1
            continue
        posts.append(p)
        if why:
            info.append(f"report {p.t.astimezone(ET):%m/%d %-I:%M%p}: {why}")
    msg = f"reports: {len(posts)} read from the inbox"
    real_skips = {k: v for k, v in skipped.items() if k != "own digest"}
    if real_skips:
        msg += " · ignored " + ", ".join(f"{v}× {k}" for k, v in real_skips.items())
    return posts, [msg] + info
