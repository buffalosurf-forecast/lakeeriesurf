#!/usr/bin/env python3
"""Lake Erie surf outlook v0.2.

Forecast:
    python run_surfcast.py --demo                         # synthetic storm replay, works offline
    python run_surfcast.py --live                         # NWS + Open-Meteo + NDBC + CO-OPS (needs internet)
    python run_surfcast.py --live --region "NY" --status listed,community --evidence
    python run_surfcast.py --demo --tune wave_scale=0.6 --png --json
Evidence & discovery tools (each works standalone):
    --capture                  archive a still from every camera in cams.local.json (run on a schedule, e.g. every 15-30 min)
    --label CAM TIMESTAMP LBL  label an archived frame: flat | small | surfable | blown_out | big
    --validate                 hindcast known_sessions.json against reanalysis wind (needs internet)
    --scout                    rank unlisted shoreline stretches by wave exposure (geometry only)
    --osm                      list OpenStreetMap surf-tagged / beach / pier features not already in the spot list
Set SURFCAST_CONTACT=you@example.com (NWS/Overpass/Open-Meteo etiquette).
"""
import argparse, json, os, sys
from dataclasses import fields, replace
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from surfcast.config import SPOTS, SPOT_BY_KEY, BUOYS, WATER_LEVEL_STATION, REGIONS, UNPLACED_LISTINGS
from surfcast.model import Tuning, run_spot, find_windows, annotate_confidence
from surfcast import report, cams as camlib, crosscheck, evidence as evmod, social, reports as reportmod

ET = ZoneInfo("America/New_York")
HERE = os.path.dirname(os.path.abspath(__file__))


def parse_tuning(items):
    t = Tuning()
    names = {f.name for f in fields(Tuning)}
    for it in items or []:
        k, v = it.split("=", 1)
        if k not in names:
            sys.exit(f"unknown tuning key {k!r}; options: {', '.join(sorted(names))}")
        cur = getattr(t, k)
        t = replace(t, **{k: int(float(v)) if isinstance(cur, int) and not isinstance(cur, bool) else float(v)})
    return t


def apply_alerts(hours, alerts):
    for a in alerts:
        try:
            on = datetime.fromisoformat(a["onset"]) if a.get("onset") else None
            en = datetime.fromisoformat(a["ends"]) if a.get("ends") else None
        except ValueError:
            continue
        for h in hours:
            if (on is None or h.t >= on.astimezone(timezone.utc)) and (en is None or h.t <= en.astimezone(timezone.utc)):
                if a["event"] not in h.flags:
                    h.flags.append(a["event"])


def pick_spots(a):
    spots = list(SPOTS)
    if a.spots:
        spots = [SPOT_BY_KEY[k] for k in a.spots.split(",")]
    if a.region:
        alias = {"ontario": "on -", "canada": "on -", "ohio": "oh -", "pennsylvania": "pa -", "new york": "ny -"}
        keys = [alias.get(r.strip().lower(), r.strip().lower()) for r in a.region.split(",")]
        spots = [s for s in spots if any(k in s.region.lower() for k in keys)]
    if a.status:
        st = set(a.status.split(","))
        spots = [s for s in spots if s.status in st]
    if not spots:
        sys.exit("no spots match those filters")
    return spots


def load_sessions():
    p = os.path.join(HERE, "known_sessions.json")
    if not os.path.exists(p):
        return []
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def validate(tuning, live=True):
    from surfcast import sources as src
    out = []
    for ses in load_sessions():
        spot = SPOT_BY_KEY[ses["spot"]]
        d0 = datetime.fromisoformat(ses["date"])
        la, lo = spot.grid_pt
        res = {"id": ses["id"], "ok": False, "reason": "not run", "claim": ses["claim"]}
        try:
            hrs = src.fetch_openmeteo_archive(la, lo, (d0 - timedelta(days=2)).strftime("%Y-%m-%d"), (d0 + timedelta(days=2)).strftime("%Y-%m-%d"))
            res = crosscheck.hindcast_session(spot, ses, hrs, tuning)
            res["claim"] = ses["claim"]
        except Exception as e:
            res["reason"] = f"archive fetch failed: {str(e)[:70]}"
        out.append(res)
    return out


def main():
    ap = argparse.ArgumentParser(description="Lake Erie surf outlook")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--demo", action="store_true")
    g.add_argument("--live", action="store_true")
    ap.add_argument("--spots", help="comma list of spot keys: " + ",".join(s.key for s in SPOTS))
    ap.add_argument("--region", help="substring(s) of region names, e.g. 'NY,PA' or 'Ontario'. Regions: " + " | ".join(REGIONS))
    ap.add_argument("--status", help="listed,community,hunch (comma list)")
    ap.add_argument("--out", default="surf_outlook.html")
    ap.add_argument("--png", action="store_true")
    ap.add_argument("--json", action="store_true", help="also write *_windows.json (includes prime windows + hourly rows)")
    ap.add_argument("--tune", action="append")
    ap.add_argument("--evidence", action="store_true", help="live: attach camera + social evidence (demo always shows synthetic evidence)")
    ap.add_argument("--evidence-dir", default=os.path.join(HERE, "evidence"))
    ap.add_argument("--posts", default=os.path.join(HERE, "posts.manual.json"))
    ap.add_argument("--no-reports", action="store_true", help="don't read emailed-in field reports from the mailbox")
    ap.add_argument("--capture", action="store_true")
    ap.add_argument("--label", nargs=3, metavar=("CAM", "TIMESTAMP_PREFIX", "LABEL"))
    ap.add_argument("--validate", action="store_true")
    ap.add_argument("--scout", action="store_true")
    ap.add_argument("--osm", action="store_true")
    ap.add_argument("--notify", action="store_true", help="email the digest (needs SURFCAST_SMTP_* / SURFCAST_MAIL_TO env vars)")
    ap.add_argument("--notify-preview", metavar="PATH", help="write the email HTML to PATH and print its text instead of sending")
    ap.add_argument("--report-url", default=os.environ.get("SURFCAST_REPORT_URL", ""), help="public URL of the published report (put in the email button)")
    ap.add_argument("--only-at-et", help="run only if the current Eastern hour is in this list, e.g. 22,5,9,12,15 (for UTC-only schedulers)")
    ap.add_argument("--quiet-if-none", action="store_true", help="skip the email when there are no rideable windows")
    ap.add_argument("--no-attach", action="store_true", help="don't attach the full HTML to the email")
    a = ap.parse_args()
    tuning = parse_tuning(a.tune)
    from surfcast import notify
    if a.only_at_et and not notify.should_run_now(a.only_at_et):
        print(f"skipping: current Eastern hour not in {a.only_at_et}")
        return

    # ---------- utility modes ----------
    if a.scout:
        from surfcast import scout
        for c in scout.scout(top=12):
            print(f"{c['lat']:.4f},{c['lon']:.4f}  faces {c['face']:3d}°  energy {c['energy']:5.1f}  aperture {c['aperture_deg']}°")
        return
    if a.osm:
        from surfcast import osm
        for f in osm.new_candidates(osm.fetch()):
            print(f"{f['kind']:17s} {f['name']:40s} {f['lat']:.4f},{f['lon']:.4f}  osm:{f['osm']}")
        return
    if a.capture:
        reg = camlib.load_registry(os.path.join(HERE, "cams.local.json"))
        if not reg:
            sys.exit("no cameras registered: copy cams.local.example.json to cams.local.json and fill in direct still-image URLs")
        for r in camlib.capture_all(a.evidence_dir, reg):
            print(r.get("cam"), r.get("error") or f"saved; whitewater={r['features']['whitewater']} quality={r['features']['quality']} frozen={r['frozen']}")
        return
    if a.label:
        reg = {c.key: c for c in camlib.load_registry(os.path.join(HERE, "cams.local.json"))}
        cam, ts, lab = a.label
        if cam not in reg:
            sys.exit(f"unknown camera {cam!r}")
        print("labelled" if camlib.label_frame(a.evidence_dir, reg[cam], ts, lab) else "no frame matched that timestamp prefix")
        return
    if a.validate:
        res = validate(tuning)
        for r in res:
            print(r)
        print(crosscheck.suggest_wave_scale(res, tuning.wave_scale) or "need >= 3 'active' sessions with data to suggest a wave_scale change")
        return
    if not (a.demo or a.live):
        ap.error("choose --demo or --live (or one of the tool flags)")

    # ---------- forecast ----------
    spots = pick_spots(a)
    errors, alerts_all, obs, level = [], [], [], None
    wave_spots, wave_missing, report_info = [], [], []
    now_utc = datetime.now(timezone.utc)
    if a.demo:
        from surfcast.demo import build_hours, ISSUED
        from surfcast.demo import synth_noaa
        base = {s.key: build_hours() for s in spots}
        for s in spots:                                   # SYNTHETIC NOAA wave guidance, so the comparison UI has something to show
            for h, m in zip(base[s.key], run_spot(s, base[s.key], tuning)):
                h.noaa_hs_ft = synth_noaa(m.open_ft, h.t)
        ref_now = ISSUED
        ev_now = datetime(2026, 12, 7, 10, 0, tzinfo=ET)
        banner = ("<b>DEMO DATA.</b> Synthetic replay shaped after the Dec 6–7 storm warnings (S gale ahead of a front, W gale behind it). "
                  "Not observations, not a forecast. The NOAA wave numbers, camera frames, post and emailed-in report under 'Evidence' are <b>synthetic</b> too - they exist to exercise the pipeline "
                  "(the Hamburg ones agree by construction; the Lake Erie SP cam is forced to disagree to show a contradiction).")
        mode = "demo"
    else:
        from surfcast import sources as src
        base = {}
        for s in spots:
            nws = om = []
            if "nws" in s.wx:
                try:
                    lat, lon = s.grid_pt
                    nws = src.fetch_nws_hours(lat, lon)
                    try:
                        for al in src.fetch_alerts(lat, lon):
                            if al not in alerts_all:
                                alerts_all.append(al)
                    except Exception as e:
                        errors.append(f"alerts {s.key}: {str(e)[:60]}")
                except Exception as e:
                    errors.append(f"NWS {s.key}: {str(e)[:70]}")
            if "om" in s.wx or not nws:
                try:
                    la, lo = s.grid_pt
                    om = src.fetch_openmeteo_hours(la, lo)
                except Exception as e:
                    errors.append(f"Open-Meteo {s.key}: {str(e)[:70]}")
            hrs = src.merge_hours(nws, om) if (nws and om) else (nws or om)
            if hrs and "nws" in s.wx:                      # NOAA wave guidance from the same NWS grid (US waters only)
                try:
                    n_w = src.attach_waves(hrs, src.fetch_nws_waves(*s.grid_pt))
                except Exception as e:
                    n_w = 0
                    errors.append(f"NOAA waves {s.key}: {str(e)[:60]}")
                (wave_spots if n_w else wave_missing).append(s.name)
            if hrs:
                base[s.key] = hrs
        if wave_missing and not wave_spots:
            errors.append("NOAA waves: the NWS grid returned no wave-height layer at any offshore point, so the wave comparison is off this run")
        elif wave_missing:
            errors.append(f"NOAA waves missing for {len(wave_missing)} US spot(s): " + ", ".join(wave_missing[:4]) + ("…" if len(wave_missing) > 4 else ""))
        if not base:
            sys.exit("No forecast data could be loaded:\n  " + "\n  ".join(errors))
        spots = [s for s in spots if s.key in base]
        ref_now = ev_now = now_utc
        ids = sorted({b for s in spots for b in s.buoys} | set(BUOYS))
        for b in ids:
            try:
                rows = src.fetch_buoy(b)
                if rows:
                    r = rows[-1]
                    f = lambda v, u, d=0: "–" if v is None else f"{v:.{d}f}{u}"
                    obs.append({"id": b, "name": BUOYS.get(b, ""), "t": r["t"].strftime("%m/%d %H:%MZ"),
                                "wind": f"{f(r['wspd_kt'],' kt')} @ {f(r['wdir'],'°')} g{f(r['gst_kt'],'')}",
                                "wave": f"{f(r['hs_ft'],' ft',1)} @ {f(r['dpd_s'],' s',0)}", "wtmp": f(r["wtmp_f"], "°F")})
            except Exception as e:
                errors.append(f"buoy {b}: {str(e)[:60]}")
        try:
            lv = src.fetch_water_level(WATER_LEVEL_STATION)
            if lv:
                vals = [x["v"] for x in lv]
                mean = sum(vals) / len(vals)
                level = f"{vals[-1]-mean:+.2f} ft vs 72-h mean (latest {lv[-1]['t']:%m/%d %H:%MZ}); big swings = wind setup/seiche"
        except Exception as e:
            errors.append(f"water level: {str(e)[:60]}")
        banner = ("<b>LIVE DATA.</b> NWS + Open-Meteo wind → wave/score model, cross-checked against NOAA/NWS wave guidance where the NWS grid has it. "
                  "Verify against buoys and the NWS marine forecast before you go.")
        mode = "live"

    results, windows = {}, {}
    for s in spots:
        annotate_confidence(base[s.key], ref_now)
        hrs = run_spot(s, base[s.key], tuning)
        apply_alerts(hrs, alerts_all)
        results[s.key] = (s, hrs)
        windows[s.key] = find_windows(s, hrs, tuning)

    # ---------- evidence ----------
    ev = {}
    if a.demo:
        root, dcams, dposts = evmod.demo_inputs(results, ev_now)
        ev = evmod.build(results, ev_now, root, dcams, dposts, tuning)
    elif a.evidence:
        reg = camlib.load_registry(os.path.join(HERE, "cams.local.json"))
        posts = social.load_manual(a.posts)
        try:
            posts += social.fetch_reddit()
        except Exception as e:
            errors.append(f"reddit: {str(e)[:80]}")
        if not a.no_reports and os.environ.get("SURFCAST_SMTP_USER") and os.environ.get("SURFCAST_SMTP_PASS"):
            rp, report_info = reportmod.load_reports(os.environ, now_utc)
            posts += rp
            errors += [x for x in report_info if "could not read" in x]
        ev = evmod.build(results, ev_now, a.evidence_dir, reg, posts, tuning)

    # ---------- extras ----------
    from surfcast import scout as scoutmod
    leads = load_sessions()
    calib = None
    if a.live:
        res = {r["id"]: r for r in validate(tuning)}
        for l in leads:
            l["result"] = res.get(l["id"])
        calib = crosscheck.suggest_wave_scale(list(res.values()), tuning.wave_scale)
    last = max(h.t for _, hs in results.values() for h in hs)
    first = min(h.t for _, hs in results.values() for h in hs)
    n_cams = len(camlib.load_registry(os.path.join(HERE, "cams.local.json")))
    extras = {
        "cam_directory": camlib.DIRECTORIES,
        "leads": leads, "calib": calib,
        "scout": scoutmod.scout(top=8),
        "scout_note": "Geometry-only screen on a coarse shoreline polygon. It does NOT reproduce where people surf today (Hamburg/Woodlawn rank low on it), so treat these as places to look at on a map/cam/bathymetry, not as spots.",
        "unplaced": UNPLACED_LISTINGS,
        "status": [
            ["Hourly prime windows", "live", "≤4 h window around the peak hour + whole-session range + per-hour strip/heatmap."],
            ["NOAA wave guidance", ("synthetic demo values" if a.demo else f"{len(wave_spots)} of {len(wave_spots) + len(wave_missing)} US spots"),
             "Open-water significant wave height from the NWS gridpoint forecast (forecaster-reviewed NOAA Great Lakes WAVEWATCH III guidance). Shown next to the wind model; "
             "a big gap flags the hour and lowers confidence. Not blended into the score unless you run --tune noaa_weight=0.5. Ontario spots have no NWS grid."],
            ["Field reports (email)", ("synthetic demo report" if a.demo else (report_info[0] if report_info else "off (needs mailbox credentials and --evidence)")),
             "Reply to a digest (or use its Send a report button) with a note and/or photos. Text is read by keyword rules; photos give an uncalibrated whitewater reading and EXIF time/GPS only - no AI vision."],
            ["Forecast wind sources", "live (untested on live endpoints)" if a.live else "demo", "NWS (US) + Open-Meteo blended; Ontario spots use Open-Meteo only. Disagreement and lead time lower the confidence flag."],
            ["Spot coverage", f"{len(SPOTS)} spots", "Surfline + Surf-Forecast listings, community/open-source names, and flagged hunches. Coordinates are approximate; 'Erie Beach' (Surf-Forecast) is still unplaced."],
            ["Bathymetry / nautical charts", "hook only", "bathy.py reads a NOAA ImageServer (SURFCAST_BATHY_URL) or a local grid; NOT run yet (no internet in the build sandbox). Not for navigation."],
            ["Cameras", f"{n_cams} registered" if a.live else "synthetic demo only", "No camera is pre-wired: Surfline shows 'No cam' at most NY/PA/OH spots. Register direct still URLs in cams.local.json."],
            ["Historical camera frames", "start archiving now", "No public archive exists. --capture saves frames + features; --label marks which ones were surfable."],
            ["Reddit", "needs your API keys", "OAuth required; free tier ~100 queries/min. Reddit posts are matched to spots and time."],
            ["Instagram / Facebook / WhatsApp", "manual import only", "No public search API for this. Paste posts into posts.manual.json."],
            ["Hindcast of known surfable days", "needs internet", "--validate runs the model on Open-Meteo reanalysis wind for dates in known_sessions.json."],
        ],
    }
    meta = {"mode": mode, "banner": banner, "generated": datetime.now(ET).strftime("%a %m/%d %-I:%M%p ET"),
            "horizon": last.astimezone(ET).strftime("%a %m/%d %-I%p ET"), "obs": obs, "level": level, "errors": errors,
            "alerts": [f"{x['event']} (to {x['ends'][5:16] if x.get('ends') else '?'})" for x in alerts_all]}
    payload = report.build_payload(results, windows, meta, ev, extras)
    report.write_html(a.out, payload)
    print(f"wrote {a.out}  ({len(results)} spots)")
    if a.png:
        base_name = os.path.splitext(a.out)[0]
        for k, (s, hrs) in results.items():
            report.write_png(f"{base_name}_{k}.png", s, hrs, windows[k])
            print(f"wrote {base_name}_{k}.png")
    if a.json:
        out = []
        for ws in windows.values():
            for w in ws:
                out.append({"spot": w.spot.key, "status": w.spot.status, "session_start": w.start.isoformat(), "session_end": w.end.isoformat(),
                            "prime_start": w.prime_start.isoformat(), "prime_end": w.prime_end.isoformat(), "best_hour": w.best_hour.isoformat(),
                            "tier": w.tier, "score": w.peak_score, "surf_ft": round(w.peak_surf_ft, 1), "period_s": round(w.peak_period_s, 1),
                            "wind_kt": round(w.wind_kt), "wind_dir": round(w.wind_dir), "conf": w.conf, "flags": w.flags,
                            "hourly": [{"t": h.t.isoformat(), "tier": h.tier, "surf_ft": round(h.surf_ft, 1), "score": round(h.score), "conf": h.conf} for h in w.hours]})
        with open(os.path.splitext(a.out)[0] + "_windows.json", "w") as f:
            json.dump(out, f, indent=2)
    if a.notify or a.notify_preview:
        ref = now_utc if a.live else ev_now.astimezone(timezone.utc)
        subs = notify.load_subscribers(os.environ, os.path.join(HERE, "subscribers.json"))
        if not subs:                                      # single-recipient mode (SURFCAST_MAIL_TO)
            subs = [notify.Subscriber(email=os.environ.get("SURFCAST_MAIL_TO") or "you@example.com", quiet_if_none=a.quiet_if_none)]
        sender = os.environ.get("SURFCAST_MAIL_FROM") or os.environ.get("SURFCAST_SMTP_USER") or ""
        report_to = os.environ.get("SURFCAST_REPORT_INBOX") or os.environ.get("SURFCAST_SMTP_USER") or ("reports@example.com" if (a.notify_preview or a.demo) else "")
        sent = failed = skipped = 0
        for sub in subs:
            if a.live and not notify.wants_now(sub, ref):
                skipped += 1
                continue
            mine = notify.personalize(windows, sub)
            if sub.quiet_if_none and not any(mine.values()):
                skipped += 1
                continue
            subj, text, html_body = notify.build_email(mine, meta, a.report_url, ref, ev, report_to=report_to)
            if a.notify_preview:
                with open(a.notify_preview, "w", encoding="utf-8") as f:
                    f.write(html_body)
                print(f"EMAIL PREVIEW (as {sub.name or sub.email})\n" + text + f"\n(html preview written to {a.notify_preview})")
                break
            try:
                notify.send(notify.make_message(subj, text, html_body, sub.email, sender, None if a.no_attach else a.out))
                sent += 1
            except Exception as e:                        # one bad address must not block the others
                failed += 1
                errors.append(f"email to {sub.email}: {str(e)[:60]}")
        if not a.notify_preview:
            print(f"emails: {sent} sent, {skipped} skipped, {failed} failed")
            if failed and not sent:
                sys.exit(1)
    n = 0
    for k, ws in windows.items():
        for w in ws:
            n += 1
            if n <= 25:
                print(f"  {k:13s} {w.start.astimezone(ET):%a %m/%d} PRIME {w.prime_start.astimezone(ET):%-I%p}–{w.prime_end.astimezone(ET):%-I%p}"
                      f"  {w.tier:8s} ~{w.peak_surf_ft:.1f} ft  {w.conf:4s}  (session {w.start.astimezone(ET):%-I%p}–{w.end.astimezone(ET):%-I%p})")
    if n > 25:
        print(f"  ... {n-25} more windows (see the HTML / --json)")
    if errors:
        print("notes:", *errors, sep="\n  ")


if __name__ == "__main__":
    main()
