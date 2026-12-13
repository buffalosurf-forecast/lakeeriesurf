"""Email digest: a short, phone-friendly summary with a button that opens the full interactive report.

Why a summary + link (not the report in the email body): mail apps strip JavaScript, so the charts/filters only work in a
real browser. The email carries the answer ("when/where"), the link opens the full page, and the full HTML is also
attached as a fallback (opens in a desktop browser; on phones the attachment viewer usually won't run it).

SMTP settings come from environment variables (never put passwords in code):
  SURFCAST_SMTP_HOST (default smtp.gmail.com)  SURFCAST_SMTP_PORT (default 587; 465 = SSL)
  SURFCAST_SMTP_USER  SURFCAST_SMTP_PASS (Gmail/Outlook: an *app password*)  SURFCAST_MAIL_TO  [SURFCAST_MAIL_FROM]
  SURFCAST_REPORT_URL  (where the published report lives)
"""
from __future__ import annotations
import html
import os
import smtplib
from datetime import datetime, timezone
from email.message import EmailMessage
from zoneinfo import ZoneInfo

from .model import RANK

ET = ZoneInfo("America/New_York")
TIER_COL = {"GO": "#2e9e5b", "MARGINAL": "#d99a00", "MESSY": "#c0603a"}
TIER_TXT = {"GO": "GO", "MARGINAL": "Marginal", "MESSY": "Messy (experts)"}


def should_run_now(allowed_hours_et: str, now: datetime = None) -> bool:
    """GitHub cron is UTC-only, so we schedule every possible UTC hour and let this guard pick the ET hours we want."""
    if not allowed_hours_et:
        return True
    now = (now or datetime.now(timezone.utc)).astimezone(ET)
    return now.hour in {int(x) for x in allowed_hours_et.split(",")}


def _fmt(t: datetime) -> str:
    return t.astimezone(ET).strftime("%-I%p").lower()


def highlights(windows: dict, now: datetime = None, n: int = 6) -> list:
    """Upcoming windows, best first (tier, then score; listed spots before hunches on ties). One per region per day so six
    neighbouring beaches that all light up together don't crowd out the other regions. Shown soonest-first."""
    st = {"listed": 0, "community": 1, "hunch": 2}
    flat = [w for ws in windows.values() for w in ws if now is None or w.prime_end > now]
    flat.sort(key=lambda w: (-RANK[w.tier], -w.peak_score, st.get(w.spot.status, 3), w.prime_start))
    seen, out = set(), []
    for w in flat:
        k = (w.prime_start.astimezone(ET).date(), w.spot.region)
        if k in seen:
            continue
        seen.add(k)
        out.append(w)
        if len(out) >= n:
            break
    return sorted(out, key=lambda w: w.prime_start)


def _noaa_text(w) -> str:
    """One short line about NOAA's wave guidance at the peak hour ('' when NWS had none for this spot)."""
    h = next((x for x in w.hours if x.t == w.best_hour), None)
    if h is None or h.noaa_hs_ft is None:
        return ""
    tp = f" @ {h.noaa_tp_s:.0f}s" if h.noaa_tp_s else ""
    how = {"agree": "agrees with the wind model", "higher": f"HIGHER than the wind model (~{h.open_ft:.1f} ft)",
           "lower": f"LOWER than the wind model (~{h.open_ft:.1f} ft)"}.get(h.noaa_cmp, "")
    return f"NOAA open-water waves ~{h.noaa_hs_ft:.1f} ft{tp} - {how}"


def mailto(report_to: str, spot: str = "") -> str:
    """mailto: link that opens a pre-filled report in the reader's mail app. The subject token SURFREPORT is what the
    next run searches for; the labelled lines are what reports.py parses."""
    from urllib.parse import quote
    subj = "SURFREPORT" + (f" {spot}" if spot else "")
    body = f"Spot: {spot}\nWhen: now\nSize: \nConditions: \nNotes: \n\n(attach photos if you have them - delete this line)"
    return f"mailto:{report_to}?subject={quote(subj)}&body={quote(body)}"


def _line(w, verdicts: dict, mine: dict = None) -> dict:
    st = w.spot.status
    return {"noaa": _noaa_text(w), "report": (mine or {}).get(w.spot.key, ""), "name": w.spot.name,
        "when": f"{w.prime_start.astimezone(ET):%a %-m/%d} {_fmt(w.prime_start)}–{_fmt(w.prime_end)}",
        "spot": w.spot.name + (" (hunch)" if st == "hunch" else ""), "key": w.spot.key, "tier": w.tier,
        "surf": f"~{w.peak_surf_ft:.1f} ft @ {w.peak_period_s:.0f}s", "wind": f"{w.wind_dir:.0f}° {w.wind_kt:.0f} kt (g{w.gust_kt:.0f})",
        "conf": w.conf, "verdict": verdicts.get(w.spot.key, "model-only"),
        "session": f"{_fmt(w.start)}–{_fmt(w.end)}", "flags": w.flags, "ft": w.peak_surf_ft,
    }


def latest_reports(evidence: dict) -> dict:
    """{spot_key: 'Mon 7:40AM: 3–4 ft, active - "text"'} for the newest emailed-in report per spot."""
    out = {}
    for k, v in (evidence or {}).items():
        mine = [p for p in (v or {}).get("posts", []) if p.get("mine")]
        if mine:
            p = mine[-1]
            ft = f"{p['ft'][0]:g}–{p['ft'][1]:g} ft, " if p.get("ft") else ""
            out[k] = f"{p.get('t_et', p['t'])}: {ft}{p['tag']} - “{p['text'][:90]}”"
    return out


def build_email(windows: dict, meta: dict, report_url: str, now: datetime = None, evidence: dict = None, n: int = 6, report_to: str = "") -> tuple:
    now_et = (now or datetime.now(timezone.utc)).astimezone(ET)
    verdicts = {k: (v or {}).get("verdict", "model-only") for k, v in (evidence or {}).items()}
    mine = latest_reports(evidence)
    hl = [_line(w, verdicts, mine) for w in highlights(windows, now, n)]
    mode_tag = "[DEMO] " if meta.get("mode") == "demo" else ""
    if hl:
        top = max(hl, key=lambda x: (RANK[x["tier"]], x["ft"]))
        subject = f"{mode_tag}Lake Erie surf {now_et:%a %-I%p}: {top['when']} {top['spot']} {top['surf']} ({TIER_TXT[top['tier']]})"
    else:
        subject = f"{mode_tag}Lake Erie surf {now_et:%a %-I%p}: no rideable daylight windows in the forecast"
    link = report_url or ""
    # ---- plain text ----
    lines = [subject, ""]
    if meta.get("alerts"):
        lines += ["ALERTS: " + "; ".join(meta["alerts"]), ""]
    for x in hl:
        lines.append(f"- {x['when']}  {x['spot']}  {x['tier']}  {x['surf']}  wind {x['wind']}  conf {x['conf']}  evidence: {x['verdict']}")
        if x["noaa"]:
            lines.append(f"    {x['noaa']}")
        if x["report"]:
            lines.append(f"    Your report {x['report']}")
    if not hl:
        lines.append("Nothing rideable (>= 1.5 ft at a usable score) in daylight hours through " + str(meta.get("horizon", "?")))
    lines += ["", "SEEN IT? Reply to this email with a quick note and/or photos (say which beach and roughly how big) and the next run "
              "will weigh it against the model." + (f" Or write to {report_to} with SURFREPORT in the subject." if report_to else ""),
              f"Full interactive report: {link or '(set SURFCAST_REPORT_URL)'}", "",
              f"Generated {meta.get('generated', '')}. Wave heights are wind-based estimates, not observations. Never surf alone; cold water."]
    text = "\n".join(lines)
    # ---- html (inline styles only, single column, no JS) ----
    e = html.escape
    cards = ""
    for x in hl:
        col = TIER_COL.get(x["tier"], "#8a97ad")
        href = e(f"{link}#spot={x['key']}") if link else ""
        flags = "".join(f'<span style="display:inline-block;background:#fdecea;color:#8a1c12;border-radius:5px;padding:0 6px;font-size:11px;margin:2px 3px 0 0">{e(f)}</span>' for f in x["flags"])
        rep = (f'<div style="margin-top:6px"><a href="{e(mailto(report_to, x["name"]))}" style="font-size:12px;color:#2a6fdb;text-decoration:none">✉ Report this spot</a></div>'
               if report_to else "")
        cards += (f'<div style="border:1px solid #dfe6f0;border-left:5px solid {col};border-radius:8px;padding:10px 12px;margin:0 0 10px;background:#ffffff;color:#14213d">'
                  f'<div style="font-size:16px;font-weight:700">{e(x["when"])}</div>'
                  f'<div style="font-size:14px;margin-top:2px">{(f"<a href={chr(34)}{href}{chr(34)} style={chr(34)}color:#2a6fdb;text-decoration:none{chr(34)}>" if href else "")}{e(x["spot"])}{"</a>" if href else ""} '
                  f'<span style="background:{col};color:#fff;border-radius:9px;padding:1px 8px;font-size:11px;font-weight:700">{e(TIER_TXT[x["tier"]])}</span></div>'
                  f'<div style="font-size:13px;color:#33415c;margin-top:4px">{e(x["surf"])} · wind {e(x["wind"])}</div>'
                  + (f'<div style="font-size:12.5px;color:#0b5a7a;margin-top:2px">🌊 {e(x["noaa"])}</div>' if x["noaa"] else "")
                  + (f'<div style="font-size:12.5px;color:#2e6b3a;margin-top:2px">📝 Your report {e(x["report"])}</div>' if x["report"] else "") +
                  f'<div style="font-size:12px;color:#5b6b85;margin-top:2px">confidence {e(x["conf"])} · camera/social/reports: {e(x["verdict"])} · whole session {e(x["session"])}</div>{flags}{rep}</div>')
    if not hl:
        cards = '<div style="padding:12px;border:1px solid #dfe6f0;border-radius:8px;background:#fff;color:#14213d">No rideable daylight windows in the forecast range.</div>'
    alerts = (f'<div style="background:#fff4e5;border:1px solid #f0c27b;color:#6b4300;border-radius:8px;padding:8px 12px;margin:0 0 12px;font-size:13px"><b>Alerts:</b> {e("; ".join(meta["alerts"]))}</div>'
              if meta.get("alerts") else "")
    demo = ('<div style="background:#fff4e5;border:1px solid #f0c27b;color:#6b4300;border-radius:8px;padding:8px 12px;margin:0 0 12px;font-size:13px"><b>DEMO data</b> - synthetic storm replay, not a forecast.</div>'
            if meta.get("mode") == "demo" else "")
    btn = (f'<a href="{e(link)}" style="display:inline-block;background:#2a6fdb;color:#ffffff;text-decoration:none;font-weight:700;padding:12px 20px;border-radius:8px;font-size:15px">Open full report</a>'
           if link else '<div style="color:#b3261e;font-size:13px">Report link not configured (SURFCAST_REPORT_URL).</div>')
    rbtn = (f'<a href="{e(mailto(report_to))}" style="display:inline-block;background:#2e9e5b;color:#ffffff;text-decoration:none;font-weight:700;padding:9px 16px;border-radius:8px;font-size:14px">✉ Send a report</a> '
            if report_to else "")
    rpanel = (f'<div style="border:1px dashed #9db4d6;border-radius:8px;padding:10px 12px;margin:0 0 6px;background:#ffffff;color:#14213d">'
              f'<div style="font-size:14px;font-weight:700">Seen it? Tell the model.</div>'
              f'<div style="font-size:12.5px;color:#33415c;margin:3px 0 8px;line-height:1.45">Just <b>reply to this email</b> with a few words and/or photos - which beach, how big, how clean '
              f'("Hamburg, waist to chest, glassy"). The next run weighs it against the forecast and compares your size with the model\'s.</div>{rbtn}</div>')
    body = (f'<div style="background:#f6f8fb;padding:14px"><div style="max-width:560px;margin:0 auto;font-family:-apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif">'
            f'<div style="font-size:20px;font-weight:700;color:#14213d">Lake Erie surf outlook</div>'
            f'<div style="font-size:12.5px;color:#5b6b85;margin:2px 0 12px">{e(now_et.strftime("%a %b %-d, %-I:%M%p ET"))} · forecast through {e(str(meta.get("horizon", "?")))}</div>'
            f'{demo}{alerts}{cards}{rpanel}<div style="margin:14px 0">{btn}</div>'
            f'<div style="font-size:11.5px;color:#5b6b85;line-height:1.5">Prime window = the tightest hours around the peak. Heights are wind-based estimates, not observations; '
            f'"hunch" spots are unlisted and unverified. The full HTML is attached as a backup (best opened on a laptop). Cold water: 5/4 + hood/boots/gloves, never surf alone.</div>'
            f'</div></div>')
    return subject, text, f"<!DOCTYPE html><html><body style='margin:0'>{body}</body></html>"


def make_message(subject: str, text: str, html_body: str, to: str, sender: str, attachment_path: str = None) -> EmailMessage:
    m = EmailMessage()
    m["Subject"], m["From"], m["To"] = subject, sender, to
    m["X-Surfcast"] = "digest"          # lets the report reader skip our own digests when they show up in the inbox
    m.set_content(text)
    m.add_alternative(html_body, subtype="html")
    if attachment_path and os.path.exists(attachment_path):
        with open(attachment_path, "rb") as f:
            m.add_attachment(f.read(), maintype="text", subtype="html", filename="lake_erie_surf_report.html")
    return m


def send(msg: EmailMessage, env=os.environ) -> None:
    host, port = env.get("SURFCAST_SMTP_HOST") or "smtp.gmail.com", int(env.get("SURFCAST_SMTP_PORT") or "587")   # `or`: GitHub passes unset vars as ""
    user, pw = env.get("SURFCAST_SMTP_USER"), env.get("SURFCAST_SMTP_PASS")
    if not (user and pw):
        raise RuntimeError("set SURFCAST_SMTP_USER and SURFCAST_SMTP_PASS (use an app password)")
    if port == 465:
        with smtplib.SMTP_SSL(host, port, timeout=30) as s:
            s.login(user, pw); s.send_message(msg)
    else:
        with smtplib.SMTP(host, port, timeout=30) as s:
            s.starttls(); s.login(user, pw); s.send_message(msg)


# ---------------------------------------------------------------- subscribers
import json
from dataclasses import dataclass, field

REGION_ALIAS = {"ontario": "on -", "canada": "on -", "ohio": "oh -", "pennsylvania": "pa -", "new york": "ny -"}


@dataclass
class Subscriber:
    email: str
    name: str = ""
    regions: list = field(default_factory=list)      # substrings of region names, e.g. ["NY", "PA"]; empty = all
    spots: list = field(default_factory=list)        # optional spot keys; empty = all (within regions)
    min_tier: str = "MESSY"                          # MESSY (any) | MARGINAL | GO
    include_hunches: bool = True
    hours: list = field(default_factory=list)        # ET hours this person wants (subset of the schedule); empty = every run
    quiet_if_none: bool = False                      # skip the email when nothing matches *their* filters


def load_subscribers(env=os.environ, path: str = "") -> list:
    """Subscribers come from the SURFCAST_SUBSCRIBERS env var (JSON list) or a local JSON file. Keep the list in a
    secret/private file - do NOT commit other people's email addresses to a public repo."""
    raw = env.get("SURFCAST_SUBSCRIBERS", "")
    if not raw and path and os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            raw = f.read()
    if not raw.strip():
        return []
    out = []
    for r in json.loads(raw):
        if not r.get("email") or "@" not in r["email"]:
            continue
        out.append(Subscriber(**{k: v for k, v in r.items() if k in Subscriber.__dataclass_fields__}))
    return out


def wants_now(sub: Subscriber, now: datetime = None) -> bool:
    return not sub.hours or (now or datetime.now(timezone.utc)).astimezone(ET).hour in set(sub.hours)


def personalize(windows: dict, sub: Subscriber) -> dict:
    keys = [REGION_ALIAS.get(r.strip().lower(), r.strip().lower()) for r in sub.regions]
    need = RANK.get(sub.min_tier, 1)
    out = {}
    for k, ws in windows.items():
        keep = []
        for w in ws:
            s = w.spot
            if keys and not any(x in s.region.lower() for x in keys):
                continue
            if sub.spots and s.key not in sub.spots:
                continue
            if not sub.include_hunches and s.status == "hunch":
                continue
            if RANK[w.tier] < need:
                continue
            keep.append(w)
        out[k] = keep
    return out
