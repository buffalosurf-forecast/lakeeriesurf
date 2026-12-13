"""NOAA wave guidance + emailed field reports."""
import io, os, sys, unittest
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from unittest import mock
from zoneinfo import ZoneInfo
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from PIL import Image
from surfcast import sources, model, demo, reports, notify, social, crosscheck, vision
from surfcast.config import SPOT_BY_KEY
from surfcast.model import Hour, Tuning

ET = ZoneInfo("America/New_York")
UTC = timezone.utc
HAM = SPOT_BY_KEY["hamburg"]


def steady(n=24, kt=24, dirn=270, noaa=None):
    t0 = datetime(2026, 12, 14, 9, tzinfo=UTC)
    hrs = [Hour(t=t0 + timedelta(hours=i), wind_kt=kt, wind_dir=dirn, gust_kt=kt + 4) for i in range(n)]
    if noaa is not None:
        for h in hrs:
            h.noaa_hs_ft = noaa
    return hrs


class NoaaParseTests(unittest.TestCase):
    def test_wave_layer_metres_to_feet_and_hourly_expansion(self):
        props = {"waveHeight": {"uom": "wmoUnit:m", "values": [{"validTime": "2026-12-14T15:00:00+00:00/PT3H", "value": 1.0}, {"validTime": "2026-12-14T18:00:00+00:00/PT3H", "value": None}]},
                 "wavePeriod": {"uom": "wmoUnit:s", "values": [{"validTime": "2026-12-14T15:00:00+00:00/PT3H", "value": 5}]}}
        w = sources.waves_from_grid(props)
        self.assertEqual(len(w), 3)                                   # None block skipped
        t = datetime(2026, 12, 14, 16, tzinfo=UTC)
        self.assertAlmostEqual(w[t]["hs_ft"], 3.28084, places=3)
        self.assertEqual(w[t]["tp_s"], 5.0)
        self.assertIsNone(w[t]["dir"])

    def test_feet_uom_respected_and_missing_layer_is_empty(self):
        ft = {"waveHeight": {"uom": "wmoUnit:ft", "values": [{"validTime": "2026-12-14T15:00:00+00:00/PT1H", "value": 2.5}]}}
        self.assertEqual(list(sources.waves_from_grid(ft).values())[0]["hs_ft"], 2.5)
        self.assertEqual(sources.waves_from_grid({"windSpeed": {}}), {})
        self.assertEqual(sources.waves_from_grid({"waveHeight": {"values": []}}), {})

    def test_attach_waves(self):
        hrs = steady(4)
        waves = {hrs[1].t: {"hs_ft": 3.0, "tp_s": 5.0, "dir": 280.0}}
        self.assertEqual(sources.attach_waves(hrs, waves), 1)
        self.assertIsNone(hrs[0].noaa_hs_ft)
        self.assertEqual((hrs[1].noaa_hs_ft, hrs[1].noaa_tp_s, hrs[1].noaa_dir), (3.0, 5.0, 280.0))


class NoaaModelTests(unittest.TestCase):
    def test_no_noaa_data_changes_nothing(self):
        a = model.run_spot(HAM, steady())
        self.assertTrue(all(h.noaa_cmp == "" for h in a))
        self.assertTrue(any(h.open_ft > 1 for h in a))

    def test_agree_when_close_and_flag_when_far(self):
        base = model.run_spot(HAM, steady())
        op = base[-1].open_ft
        agree = model.run_spot(HAM, steady(noaa=op))
        self.assertEqual(agree[-1].noaa_cmp, "agree")
        hi = model.run_spot(HAM, steady(noaa=op * 2 + 2))
        self.assertEqual(hi[-1].noaa_cmp, "higher")
        self.assertIn("NOAA waves higher than wind model", hi[-1].flags)
        self.assertEqual(hi[-1].conf, "med")                               # one notch down from high
        lo = model.run_spot(HAM, steady(noaa=0.2))
        self.assertEqual(lo[-1].noaa_cmp, "lower")
        self.assertIn("NOAA waves lower than wind model", lo[-1].flags)

    def test_small_absolute_gap_is_not_a_disagreement(self):
        h = Hour(t=datetime(2026, 12, 14, 9, tzinfo=UTC), wind_kt=5, wind_dir=270, noaa_hs_ft=0.9, open_ft=0.2)
        model.compare_noaa(h, Tuning())
        self.assertEqual(h.noaa_cmp, "agree")                              # 0.7 ft gap < 1 ft

    def test_default_does_not_change_surf_but_weight_blends(self):
        plain = model.run_spot(HAM, steady())
        shown = model.run_spot(HAM, steady(noaa=plain[-1].open_ft * 2))
        self.assertEqual([h.surf_ft for h in plain], [h.surf_ft for h in shown])          # weight 0 = comparison only
        blended = model.run_spot(HAM, steady(noaa=plain[-1].open_ft * 2), Tuning(noaa_weight=0.5))
        self.assertGreater(blended[-1].surf_ft, plain[-1].surf_ft * 1.2)
        self.assertLess(blended[-1].surf_ft, plain[-1].surf_ft * 1.6)
        down = model.run_spot(HAM, steady(noaa=0.1), Tuning(noaa_weight=1.0))
        self.assertLess(down[-1].surf_ft, plain[-1].surf_ft * 0.5)

    def test_blend_cannot_invent_waves_where_model_sees_none(self):
        calm = model.run_spot(HAM, steady(kt=2), Tuning(noaa_weight=1.0))
        calm2 = model.run_spot(HAM, steady(kt=2, noaa=5.0), Tuning(noaa_weight=1.0))
        self.assertEqual([h.surf_ft for h in calm], [h.surf_ft for h in calm2])
        self.assertEqual(calm2[-1].noaa_cmp, "higher")                      # but it IS flagged


# ------------------------------------------------------------- reports
def mk(body, subject="Re: Lake Erie surf Mon 9AM", sender="me@example.com", extra=None, attach=None):
    m = EmailMessage()
    m["From"], m["To"], m["Subject"], m["Date"] = sender, "bot@example.com", subject, "Mon, 07 Dec 2026 14:30:00 +0000"
    for k, v in (extra or {}).items():
        m[k] = v
    m.set_content(body)
    for data, sub in attach or []:
        m.add_attachment(data, maintype="image", subtype=sub, filename="p." + sub)
    return m.as_bytes()


def jpeg(rough=0.5, gps=None, taken=None):
    im = vision.synth_frame(rough, seed=3, label="T")
    ex = Image.Exif()
    if taken:
        ex[0x8769] = {0x9003: taken}
    if gps:
        la, lo = gps
        ex[0x8825] = {1: "N", 2: (float(int(la)), float(int((la % 1) * 60)), ((la % 1) * 60 % 1) * 60), 3: "W", 4: (float(int(-lo)), float(int((-lo % 1) * 60)), ((-lo % 1) * 60 % 1) * 60)}
    b = io.BytesIO()
    im.save(b, "JPEG", exif=ex)
    return b.getvalue()


ALLOWED = {"me@example.com"}


class ReportParseTests(unittest.TestCase):
    def test_plain_language_reply_with_quoted_digest(self):
        raw = mk("Hamburg this morning, waist to chest and glassy at the north end\n\nOn Mon, Dec 7, 2026 at 9:00 AM Bot <bot@example.com> wrote:\n> Lake Erie surf outlook\n> 3-4 ft blah wind 270\n")
        p, why = reports.parse_message(raw, ALLOWED)
        self.assertEqual(p.spots, ["hamburg"])
        self.assertEqual(p.height_ft, (2.0, 4.0))
        self.assertEqual(p.tag, "active")
        self.assertTrue(p.mine)
        self.assertNotIn("blah", p.text)                                   # quoted digest text must not leak into the report
        self.assertEqual(p.t, datetime(2026, 12, 7, 14, 30, tzinfo=UTC))

    def test_labelled_template_lines(self):
        raw = mk("Spot: Presque Isle West\nWhen: now\nSize: 3-4\nConditions: choppy, blown out\nNotes: \n\n(attach photos if you have them - delete this line)", subject="SURFREPORT Presque Isle")
        p, _ = reports.parse_message(raw, ALLOWED)
        self.assertIn("pi_west", p.spots)
        self.assertEqual(p.height_ft, (3.0, 4.0))
        self.assertEqual(p.tag, "blown_out")
        self.assertNotIn("attach", p.text)

    def test_untouched_template_is_empty(self):
        raw = mk("Spot: Hamburg Beach\nWhen: now\nSize: \nConditions: \nNotes: \n\n(attach photos if you have them - delete this line)", subject="SURFREPORT Hamburg Beach")
        p, why = reports.parse_message(raw, ALLOWED)
        self.assertIsNone(p)
        self.assertIn("empty", why)

    def test_flat_report_is_calm(self):
        p, _ = reports.parse_message(mk("Edgewater totally flat, dead calm"), ALLOWED)
        self.assertEqual((p.spots, p.tag), (["edgewater"], "calm"))

    def test_report_without_a_spot_is_kept_but_unplaced(self):
        p, why = reports.parse_message(mk("waist high and clean"), ALLOWED)
        self.assertEqual(p.spots, [])
        self.assertIn("no spot recognised", why)

    def test_security_filters(self):
        p, why = reports.parse_message(mk("Hamburg 3 ft", sender="stranger@evil.test"), ALLOWED)
        self.assertIsNone(p); self.assertIn("sender not allowed", why)
        p, why = reports.parse_message(mk("Hamburg 3 ft", extra={"X-Surfcast": "digest"}), ALLOWED)
        self.assertIsNone(p); self.assertEqual(why, "own digest")
        p, why = reports.parse_message(mk("Hamburg 3 ft", extra={"Authentication-Results": "mx.google.com; dkim=fail header.i=@x; spf=pass"}), ALLOWED)
        self.assertIsNone(p); self.assertIn("authentication", why)
        p, _ = reports.parse_message(mk("Hamburg 3 ft", extra={"Authentication-Results": "mx.google.com; dkim=pass; spf=pass; dmarc=pass"}), ALLOWED)
        self.assertIsNotNone(p)

    def test_height_words(self):
        self.assertEqual(reports.parse_height("", "double overhead"), (10, 14))
        self.assertEqual(reports.parse_height("", "waist to chest"), (2, 4))
        self.assertEqual(reports.parse_height("2", ""), (2.0, 2.0))
        self.assertEqual(reports.parse_height("", "flat"), (0.0, 0.0))
        self.assertIsNone(reports.parse_height("", "nice day"))

    def test_photo_gps_picks_spot_exif_sets_time_and_thumbnail_is_private_by_default(self):
        raw = mk("sloppy but rideable", subject="SURFREPORT", attach=[(jpeg(0.5, gps=(42.748, -78.928), taken="2026:12:07:07:15:00".replace(":07:07", ":07 07")), "jpeg")])
        p, why = reports.parse_message(raw, ALLOWED)
        self.assertEqual(p.spots, ["hamburg"])
        self.assertIn("GPS", why)
        self.assertEqual(p.t, datetime(2026, 12, 7, 7, 15, tzinfo=ET).astimezone(UTC))
        self.assertIn("1 photo", p.photo_note)
        self.assertEqual(p.thumb, "")
        p2, _ = reports.parse_message(raw, ALLOWED, public_photos=True)
        self.assertTrue(p2.thumb.startswith("data:image/jpeg"))

    def test_photo_only_report_and_bad_attachment(self):
        raw = mk("", subject="SURFREPORT Hamburg", attach=[(jpeg(0.7), "jpeg"), (b"not an image", "heic")])
        p, _ = reports.parse_message(raw, ALLOWED)
        self.assertEqual(p.spots, ["hamburg"])
        self.assertEqual(p.text, "(photo only)")
        self.assertIn("1 image(s) unreadable", p.photo_note)
        self.assertIn(p.tag, ("active", "calm", "unknown"))

    def test_allowed_senders_from_env(self):
        env = {"SURFCAST_MAIL_TO": "a@x.com", "SURFCAST_SMTP_USER": "B@x.com", "SURFCAST_REPORT_SENDERS": "c@x.com, d@x.com",
               "SURFCAST_SUBSCRIBERS": '[{"email":"E@x.com"}]'}
        self.assertEqual(reports.allowed_senders(env), {"a@x.com", "b@x.com", "c@x.com", "d@x.com", "e@x.com"})


class FakeImap:
    last = None
    def __init__(self, host, timeout=None):
        FakeImap.last = self; self.host = host; self.calls = []
    def login(self, u, p): self.calls.append(("login", u))
    def select(self, box, readonly=False): self.calls.append(("select", box, readonly))
    def search(self, charset, *crit): self.calls.append(("search", crit)); return "OK", [b"1 2 3"]
    def fetch(self, i, what): self.calls.append(("fetch", what)); return "OK", [(b"1 (RFC822)", FakeImap.msgs[int(i) - 1]), b")"]
    def logout(self): self.calls.append(("logout",))


class ImapTests(unittest.TestCase):
    def test_load_reports_end_to_end_readonly(self):
        FakeImap.msgs = [mk("Hamburg waist high"), mk("spam", sender="x@evil.test"), mk("digest", extra={"X-Surfcast": "digest"})]
        env = {"SURFCAST_SMTP_USER": "bot@example.com", "SURFCAST_SMTP_PASS": "pw", "SURFCAST_MAIL_TO": "me@example.com"}
        with mock.patch("imaplib.IMAP4_SSL", FakeImap):
            posts, info = reports.load_reports(env, datetime(2026, 12, 8, tzinfo=UTC))
        self.assertEqual(len(posts), 1)
        self.assertIn("1 read", info[0]); self.assertIn("sender not allowed", info[0])
        self.assertNotIn("own digest", info[0])
        calls = FakeImap.last.calls
        self.assertIn(("select", "INBOX", True), calls)                      # read-only: nothing is marked read
        crit = next(c[1] for c in calls if c[0] == "search")
        self.assertEqual(crit[:2], ("SINCE", "05-Dec-2026"))
        self.assertTrue(all(c[1] == "(BODY.PEEK[])" for c in calls if c[0] == "fetch"))
        self.assertEqual(calls[-1], ("logout",))

    def test_mailbox_failure_is_reported_not_raised(self):
        with mock.patch("imaplib.IMAP4_SSL", side_effect=OSError("boom")):
            posts, info = reports.load_reports({"SURFCAST_SMTP_USER": "a", "SURFCAST_SMTP_PASS": "b"})
        self.assertEqual(posts, [])
        self.assertIn("could not read mailbox", info[0])


class IntegrationTests(unittest.TestCase):
    def test_report_height_is_compared_with_model_and_shown_in_email(self):
        hrs = model.run_spot(HAM, steady())
        h = hrs[-1]
        rep = social.make_post(h.t, "Your report", "Hamburg solid", "", "me", False)
        rep.mine, rep.height_ft = True, (6.0, 8.0)
        res = crosscheck.assess(HAM, h, [], [rep])
        self.assertTrue(any("report said 6–8 ft" in n for n in res["notes"]))
        ev = {"hamburg": {"verdict": res["verdict"], "posts": [{"mine": True, "t": "12/07 14:00Z", "t_et": "Mon 9:00AM", "ft": [6, 8], "tag": "active", "text": "Hamburg solid"}]}}
        wins = {"hamburg": model.find_windows(HAM, hrs)}
        subj, text, html_body = notify.build_email(wins, {"mode": "live", "horizon": "x"}, "https://x.test/", hrs[0].t, ev, report_to="bot@example.com")
        self.assertIn("Your report Mon 9:00AM: 6–8 ft", text)
        self.assertIn("mailto:bot@example.com?subject=SURFREPORT", html_body)
        self.assertIn("reply to this email", html_body)

    def test_email_shows_noaa_line_and_no_report_button_without_inbox(self):
        src = steady(noaa=1.0)
        hrs = model.run_spot(HAM, src)
        wins = {"hamburg": model.find_windows(HAM, hrs)}
        self.assertTrue(wins["hamburg"])
        subj, text, html_body = notify.build_email(wins, {"mode": "live", "horizon": "x"}, "https://x.test/", hrs[0].t, {}, report_to="")
        self.assertIn("NOAA open-water waves ~1.0 ft", text)
        self.assertNotIn("mailto:", html_body)

    def test_mailto_roundtrips_through_the_parser(self):
        from urllib.parse import urlsplit, parse_qs
        q = parse_qs(urlsplit(notify.mailto("bot@example.com", "Hamburg Beach")).query)
        body = q["body"][0].replace("Size: ", "Size: 3-4").replace("Conditions: ", "Conditions: glassy")
        p, _ = reports.parse_message(mk(body, subject=q["subject"][0]), ALLOWED)
        self.assertEqual((p.spots, p.height_ft, p.tag), (["hamburg"], (3.0, 4.0), "active"))

    def test_digest_message_is_tagged_so_it_is_not_read_back_as_a_report(self):
        m = notify.make_message("s", "t", "<b>x</b>", "a@b.c", "bot@example.com")
        self.assertEqual(m["X-Surfcast"], "digest")

    def test_demo_still_builds_with_noaa_and_report(self):
        import subprocess
        out = subprocess.run([sys.executable, os.path.join(os.path.dirname(__file__), "..", "run_surfcast.py"), "--demo", "--out", os.path.join(__import__("tempfile").mkdtemp(), "d.html")],
                             capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stderr)


if __name__ == "__main__":
    unittest.main()
