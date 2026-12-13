import os, re, sys, tempfile, unittest
from datetime import datetime, timedelta, timezone
from unittest import mock
from zoneinfo import ZoneInfo
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from surfcast import notify, model, demo
from surfcast.config import SPOT_BY_KEY

ET = ZoneInfo("America/New_York")
META = {"mode": "live", "generated": "x", "horizon": "Sun 8PM ET", "alerts": ["Gale Warning (to 12-08T09:00)"]}


def wins(keys=("hamburg", "lesp", "gratiot", "edgewater")):
    return {k: model.find_windows(SPOT_BY_KEY[k], model.run_spot(SPOT_BY_KEY[k], demo.build_hours())) for k in keys}


class GuardTests(unittest.TestCase):
    def test_guard(self):
        t = datetime(2026, 12, 10, 14, 7, tzinfo=timezone.utc)      # 9:07 ET (EST)
        self.assertTrue(notify.should_run_now("22,5,9,12,15", t))
        self.assertFalse(notify.should_run_now("22,5,12,15", t))
        self.assertTrue(notify.should_run_now("", t))

    def test_workflow_cron_hits_each_target_hour_exactly_once_in_both_seasons(self):
        with open(os.path.join(os.path.dirname(__file__), "..", ".github", "workflows", "surfcast.yml")) as f:
            yml = f.read()
        hours = [int(x) for x in re.search(r'cron: "\d+ ([\d,]+) \* \* \*"', yml).group(1).split(",")]
        target = {22, 5, 9, 12, 15}
        self.assertIn("22,5,9,12,15", yml)
        for day in (datetime(2026, 1, 15), datetime(2026, 7, 15)):         # EST and EDT
            fired = [datetime(day.year, day.month, day.day, h, 7, tzinfo=timezone.utc).astimezone(ET).hour for h in hours]
            fired_ok = [h for h in fired if h in target]
            self.assertEqual(sorted(fired_ok), sorted(target), day)


class EmailTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 7, 12, tzinfo=timezone.utc)
        self.w = wins()

    def test_highlights_one_per_region_day_and_capped(self):
        hl = notify.highlights(self.w, None, n=6)
        keys = {(w.prime_start.astimezone(ET).date(), w.spot.region) for w in hl}
        self.assertEqual(len(keys), len(hl))
        self.assertLessEqual(len(hl), 6)
        self.assertEqual(hl, sorted(hl, key=lambda w: w.prime_start))

    def test_past_windows_excluded(self):
        far = datetime(2027, 1, 1, tzinfo=timezone.utc)
        self.assertEqual(notify.highlights(self.w, far), [])
        s, t, h = notify.build_email(self.w, META, "https://x/y/", far)
        self.assertIn("no rideable", s); self.assertIn("No rideable", h)

    def test_email_contents_and_links(self):
        s, t, h = notify.build_email(self.w, META, "https://u.example/surf/", self.now)
        self.assertTrue(s.startswith("Lake Erie surf"))
        self.assertIn("https://u.example/surf/#spot=", h)
        self.assertIn("Open full report", h)
        self.assertIn("Gale Warning", h); self.assertIn("Gale Warning", t)
        self.assertNotIn("<script", h.lower())

    def test_demo_is_labelled(self):
        s, t, h = notify.build_email(self.w, dict(META, mode="demo"), "https://x/", self.now)
        self.assertTrue(s.startswith("[DEMO]")); self.assertIn("DEMO data", h)

    def test_message_has_html_alt_and_attachment(self):
        with tempfile.NamedTemporaryFile("w", suffix=".html", delete=False) as f:
            f.write("<html>report</html>"); p = f.name
        m = notify.make_message("subj", "text", "<b>h</b>", "a@b.c", "d@e.f", p)
        kinds = [part.get_content_type() for part in m.walk()]
        self.assertIn("text/plain", kinds); self.assertIn("text/html", kinds)
        self.assertEqual([x.get_filename() for x in m.iter_attachments()], ["lake_erie_surf_report.html"])
        os.unlink(p)

    def test_send_uses_starttls_and_requires_creds(self):
        m = notify.make_message("s", "t", "<b>h</b>", "a@b.c", "d@e.f")
        with self.assertRaises(RuntimeError):
            notify.send(m, {})
        with mock.patch("smtplib.SMTP") as smtp:
            notify.send(m, {"SURFCAST_SMTP_USER": "u", "SURFCAST_SMTP_PASS": "p"})
            inst = smtp.return_value.__enter__.return_value
            inst.starttls.assert_called_once(); inst.login.assert_called_with("u", "p"); inst.send_message.assert_called_once()

    def test_deep_link_handler_in_template(self):
        with open(os.path.join(os.path.dirname(__file__), "..", "surfcast", "template.html"), encoding="utf-8") as f:
            t = f.read()
        self.assertIn("spot=([a-z_]+)", t)


if __name__ == "__main__":
    unittest.main()


class SubscriberTests(unittest.TestCase):
    def test_load_from_env_skips_bad_rows_and_ignores_unknown_keys(self):
        raw = '[{"email":"a@x.com","name":"A","regions":["NY"],"bogus":1},{"email":"nope"},{"name":"no email"}]'
        subs = notify.load_subscribers({"SURFCAST_SUBSCRIBERS": raw})
        self.assertEqual([s.email for s in subs], ["a@x.com"])
        self.assertEqual(notify.load_subscribers({}), [])

    def test_personalize_filters(self):
        w = wins(("hamburg", "lesp", "pi_west", "sunset_bay"))
        ny = notify.personalize(w, notify.Subscriber("a@x.com", regions=["New York"]))
        self.assertTrue(all(SPOT_BY_KEY[k].region.startswith("NY") for k, v in ny.items() if v))
        pa = notify.personalize(w, notify.Subscriber("a@x.com", regions=["PA"]))
        self.assertTrue(pa["pi_west"] and not pa["hamburg"])
        nohunch = notify.personalize(w, notify.Subscriber("a@x.com", include_hunches=False))
        self.assertEqual(nohunch["sunset_bay"], [])
        go_only = notify.personalize(w, notify.Subscriber("a@x.com", min_tier="GO"))
        self.assertFalse(any(go_only.values()))                      # demo storm is all MESSY
        only = notify.personalize(w, notify.Subscriber("a@x.com", spots=["lesp"]))
        self.assertTrue(only["lesp"] and not only["hamburg"])

    def test_wants_now_by_hour(self):
        t = datetime(2026, 12, 10, 14, 7, tzinfo=timezone.utc)       # 9 ET
        self.assertTrue(notify.wants_now(notify.Subscriber("a@x.com", hours=[5, 9]), t))
        self.assertFalse(notify.wants_now(notify.Subscriber("a@x.com", hours=[5, 12]), t))
        self.assertTrue(notify.wants_now(notify.Subscriber("a@x.com"), t))

    def test_cli_sends_one_message_per_subscriber_without_exposing_addresses(self):
        import subprocess, json as _j
        env = dict(os.environ, SURFCAST_SUBSCRIBERS=_j.dumps([{"email": "a@x.com"}, {"email": "b@x.com", "regions": ["Ontario"], "quiet_if_none": True}]))
        # preview mode only prints the first subscriber; use the library path for the multi-send check
        sent = []
        with mock.patch("surfcast.notify.send", side_effect=lambda m, *a, **k: sent.append(m["To"])):
            import importlib.util
            spec = importlib.util.spec_from_file_location("rs", os.path.join(os.path.dirname(__file__), "..", "run_surfcast.py"))
            rs = importlib.util.module_from_spec(spec); spec.loader.exec_module(rs)
            with mock.patch.dict(os.environ, env), mock.patch("sys.argv", ["x", "--demo", "--notify", "--out", os.path.join(tempfile.gettempdir(), "t.html")]):
                rs.main()
        self.assertEqual(sent, ["a@x.com"])                          # b is Ontario-only + quiet and the demo has no Ontario window


class EmptyEnvTests(unittest.TestCase):
    def test_empty_string_env_vars_fall_back_to_defaults(self):
        """GitHub Actions passes unset variables/secrets as empty strings, not as missing."""
        m = notify.make_message("s", "t", "<b>h</b>", "a@b.c", "d@e.f")
        with mock.patch("smtplib.SMTP") as smtp:
            notify.send(m, {"SURFCAST_SMTP_USER": "u", "SURFCAST_SMTP_PASS": "p", "SURFCAST_SMTP_HOST": "", "SURFCAST_SMTP_PORT": ""})
            smtp.assert_called_with("smtp.gmail.com", 587, timeout=30)
        self.assertEqual(notify.load_subscribers({"SURFCAST_SUBSCRIBERS": ""}), [])
