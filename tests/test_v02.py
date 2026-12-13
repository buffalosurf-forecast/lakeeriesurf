import json, os, sys, tempfile, unittest
from datetime import datetime, timedelta, timezone
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from surfcast import model, sources, vision, social, osm, bathy, cams, crosscheck, evidence, scout, report, geo, demo
from surfcast.config import SPOTS, SPOT_BY_KEY, LAKE_POLY, fetch_for, UNPLACED_LISTINGS

UTC = timezone.utc


def mk(t0, vals, wdir=270):
    return [model.Hour(t0 + timedelta(hours=i), w, wdir, w + 8) for i, w in enumerate(vals)]


class SpotTests(unittest.TestCase):
    def test_counts_and_unique_keys(self):
        self.assertGreaterEqual(len(SPOTS), 20)
        self.assertEqual(len({s.key for s in SPOTS}), len(SPOTS))
        self.assertTrue({"listed", "community", "hunch"} >= {s.status for s in SPOTS})

    def test_every_spot_faces_water_with_fetch(self):
        for s in SPOTS:
            self.assertTrue(geo.point_in_poly(*s.offshore_pt, LAKE_POLY), s.key)
            self.assertGreater(max(sum([fetch_for(s.key, b)]) for b in range(0, 360, 15)), 20, s.key)

    def test_ontario_spots_have_no_nws(self):
        for s in SPOTS:
            if s.region.startswith("ON"):
                self.assertEqual(s.wx, ("om",), s.key)

    def test_south_facing_north_shore_prefers_south_wind(self):
        s = SPOT_BY_KEY["port_stanley"]
        self.assertGreater(fetch_for("port_stanley", 190), fetch_for("port_stanley", 340))

    def test_shore_normal_points_to_water(self):
        n = geo.shore_normal(LAKE_POLY, 42.2, -79.8)
        self.assertTrue(geo.point_in_poly(*geo.dest(42.2, -79.8, n, 4), LAKE_POLY))

    def test_unplaced_listings_documented(self):
        self.assertTrue(any(u["name"] == "Erie Beach" for u in UNPLACED_LISTINGS))


class WindowTests(unittest.TestCase):
    def test_prime_is_tight_and_inside_session(self):
        t0 = datetime(2026, 12, 7, 12, tzinfo=UTC)          # 7am ET
        vals = [18, 22, 26, 30, 31, 31, 31, 30, 30, 28, 22, 14, 10, 8, 6, 5]
        hrs = model.run_spot(SPOT_BY_KEY["hamburg"], mk(t0, vals))
        for h in hrs:
            h.daylight = True
        for h in hrs:
            h.conf = "high"
        wins = model.find_windows(SPOT_BY_KEY["hamburg"], hrs)
        self.assertTrue(wins)
        for w in wins:
            self.assertGreaterEqual(w.prime_start, w.start)
            self.assertLessEqual(w.prime_end, w.end)
            self.assertLessEqual((w.prime_end - w.prime_start).total_seconds() / 3600, 4)
            self.assertTrue(w.prime_start <= w.best_hour < w.prime_end)

    def test_flags_do_not_leak_between_spots(self):
        t0 = datetime(2026, 12, 7, 12, tzinfo=UTC)
        base = mk(t0, [30] * 12)
        a = model.run_spot(SPOT_BY_KEY["gratiot"], base)
        model.run_spot(SPOT_BY_KEY["port_colborne"], base)
        self.assertEqual(base[0].flags, [])

    def test_confidence_lead_and_disagreement(self):
        now = datetime(2026, 12, 7, 12, tzinfo=UTC)
        hrs = mk(now, [15] * 100)
        hrs[5].spread_kt = 9
        model.annotate_confidence(hrs, now)
        self.assertEqual(hrs[0].conf, "high")
        self.assertEqual(hrs[50].conf, "med")
        self.assertEqual(hrs[90].conf, "low")
        self.assertIn("Sources disagree", hrs[5].flags)
        self.assertEqual(hrs[5].conf, "med")


class SourceTests(unittest.TestCase):
    DOC = {"hourly": {"time": ["2026-12-07T12:00", "2026-12-07T13:00"], "wind_speed_10m": [20.0, None],
                      "wind_direction_10m": [265, 270], "wind_gusts_10m": [28.0, 30.0], "snowfall": [0, 0.4]}}

    def test_parse_openmeteo_skips_missing(self):
        out = sources.parse_openmeteo(self.DOC)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0].t, datetime(2026, 12, 7, 12, tzinfo=UTC))
        self.assertEqual(out[0].gust_kt, 28.0)

    def test_merge_averages_and_records_spread(self):
        t = datetime(2026, 12, 7, 12, tzinfo=UTC)
        a = [model.Hour(t, 20, 350, 25)]
        b = [model.Hour(t, 10, 10, 15), model.Hour(t + timedelta(hours=1), 12, 90, 15)]
        m = sources.merge_hours(a, b)
        self.assertEqual(len(m), 2)
        self.assertAlmostEqual(m[0].wind_kt, 15)
        self.assertLess(geo.angdiff(m[0].wind_dir, 0), 1.0)      # vector mean across north, not 180
        self.assertAlmostEqual(m[0].spread_kt, 10)
        self.assertAlmostEqual(m[0].spread_dir, 20)


class VisionTests(unittest.TestCase):
    def test_whitewater_monotonic_in_roughness(self):
        ws = [vision.features(vision.synth_frame(r, seed=3), vision.SYNTH_ROI)["whitewater"] for r in (0.0, 0.05, 0.2, 0.5)]
        self.assertEqual(ws, sorted(ws))
        self.assertLess(ws[0], 0.01)
        self.assertGreater(ws[-1], 0.15)

    def test_dark_frame_flagged(self):
        from PIL import Image
        f = vision.features(Image.new("RGB", (100, 80), (5, 5, 8)))
        self.assertIn("dark", f["quality"])
        self.assertEqual(vision.sea_state_label(f), "unusable")

    def test_nearest_needs_two_classes_then_votes(self):
        mk_e = lambda r, lab, s: {"features": vision.features(vision.synth_frame(r, seed=s), vision.SYNTH_ROI), "label": lab, "t": str(s)}
        lib = [mk_e(0.0, "flat", 1), mk_e(0.02, "flat", 2)]
        f = vision.features(vision.synth_frame(0.5, seed=9), vision.SYNTH_ROI)
        self.assertFalse(vision.nearest(f, lib)["ok"])
        lib += [mk_e(0.5, "surfable", 3), mk_e(0.6, "surfable", 4)]
        self.assertEqual(vision.nearest(f, lib)["label"], "surfable")


class CamArchiveTests(unittest.TestCase):
    def test_archive_flags_frozen_frame(self):
        import io
        c = cams.Cam("t", "t", "surf", "hamburg", roi=vision.SYNTH_ROI)
        buf = io.BytesIO(); vision.synth_frame(0.3, seed=1).save(buf, "JPEG")
        data, now = buf.getvalue(), datetime.now(UTC)
        with tempfile.TemporaryDirectory() as d:
            r1 = cams.archive_still(d, c, data, {}, now)
            r2 = cams.archive_still(d, c, data, {}, now + timedelta(minutes=15))
            self.assertFalse(r1["frozen"]); self.assertTrue(r2["frozen"])
            a = cams.latest_assessment(d, c, now + timedelta(minutes=16))
            self.assertEqual(a["status"], "stale/frozen")

    def test_registry_roundtrip(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "c.json")
            with open(p, "w") as f:
                json.dump([{"key": "k", "name": "n", "kind": "harbor", "spot": "hamburg", "roi": [0, .4, 1, 1]}], f)
            self.assertEqual(cams.load_registry(p)[0].roi, (0, .4, 1, 1))
            self.assertEqual(cams.load_registry(os.path.join(d, "none.json")), [])


class SocialTests(unittest.TestCase):
    def test_signal_extraction(self):
        self.assertEqual(social.extract_signal("Hamburg was firing, 3-4 ft sets")[0], "active")
        self.assertEqual(social.extract_signal("3-4 ft")[1], (3.0, 4.0))
        self.assertEqual(social.extract_signal("totally blown out, choppy")[0], "blown_out")
        self.assertEqual(social.extract_signal("lake is flat today")[0], "calm")
        self.assertEqual(social.extract_signal("nice sunset")[0], "unknown")

    def test_spot_matching(self):
        self.assertIn("sturgeon", social.match_spots("sturgeon point north end"))
        self.assertIn("edgewater", social.match_spots("Edgewater Park Cleveland"))

    def test_reddit_listing_parse(self):
        doc = {"data": {"children": [{"data": {"title": "Surfing Hamburg", "selftext": "waves 2-3 ft", "created_utc": 1700000000,
                                               "permalink": "/r/Buffalo/comments/x/y/", "subreddit": "Buffalo", "author": "u"}}]}}
        p = social.parse_reddit_listing(doc)[0]
        self.assertEqual(p.source, "reddit r/Buffalo"); self.assertIn("hamburg", p.spots); self.assertTrue(p.url.startswith("https://www.reddit.com/r/Buffalo"))

    def test_manual_import(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "p.json")
            with open(p, "w") as f:
                json.dump([{"date": "2026-12-07T09:00:00-05:00", "source": "instagram", "text": "Evangola solid 3 ft", "url": "u"}], f)
            ps = social.load_manual(p)
            self.assertEqual(ps[0].tag, "active")
            around = datetime(2026, 12, 7, 15, tzinfo=UTC)
            self.assertEqual(len(social.posts_for_spot(ps, "evangola", around)), 1)
            self.assertEqual(len(social.posts_for_spot(ps, "hamburg", around)), 0)


class OSMBathyTests(unittest.TestCase):
    def test_overpass_parse_and_dedupe(self):
        doc = {"elements": [{"type": "node", "id": 1, "lat": 42.748, "lon": -78.928, "tags": {"name": "Hamburg Beach", "natural": "beach"}},
                            {"type": "way", "id": 2, "center": {"lat": 42.30, "lon": -79.7}, "tags": {"name": "Some Pier", "man_made": "pier"}},
                            {"type": "node", "id": 3, "tags": {"name": "no coords"}}]}
        f = osm.parse_overpass(doc)
        self.assertEqual(len(f), 2)
        new = osm.new_candidates(f)
        self.assertEqual([x["name"] for x in new], ["Some Pier"])
        self.assertIn('"sport"~"surf"', osm.build_query())

    def test_imageserver_parse(self):
        self.assertEqual(bathy.ImageServerSampler.parse({"value": "-12.5"}), 12.5)
        self.assertIsNone(bathy.ImageServerSampler.parse({"value": "NoData"}))
        self.assertIsNone(bathy.ImageServerSampler.parse({"value": "3"}))

    def test_profile_read(self):
        shoal = lambda d: 1.2 * d + 0.5 - (1.5 if 0.7 <= d <= 1.0 else 0)
        r = bathy.read_profile([(d / 4, shoal(d / 4)) for d in range(25)])
        self.assertIn("bar", r.label)
        self.assertIn("steep", bathy.read_profile([(d / 4, 30 * d / 4 + .5) for d in range(25)]).label)
        self.assertEqual(bathy.read_profile([(0, None)] * 10).label, "insufficient data")

    def test_csv_sampler(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "g.csv")
            with open(p, "w") as f:
                f.write("42.0,-80.0,-10\n42.0,-80.01,-12\n")
            s = bathy.CSVGridSampler(p)
            self.assertEqual(s.depth_m(42.0, -80.0), 10)
            self.assertIsNone(s.depth_m(43.0, -80.0))


class ScoutTests(unittest.TestCase):
    def test_scout_returns_separated_unlisted(self):
        out = scout.scout(top=5)
        self.assertEqual(len(out), 5)
        for c in out:
            for s in SPOTS:
                self.assertGreaterEqual(geo.haversine_km(c["lat"], c["lon"], s.lat, s.lon), 6.0)


class CrossCheckTests(unittest.TestCase):
    def _hour(self, ft):
        h = model.Hour(datetime(2026, 12, 7, 15, tzinfo=UTC), 20, 270, 25); h.surf_ft = ft; return h

    def test_verdicts(self):
        sp = SPOT_BY_KEY["hamburg"]
        p_act = social.make_post(datetime(2026, 12, 7, 14, tzinfo=UTC), "x", "Hamburg firing 3 ft")
        p_flat = social.make_post(datetime(2026, 12, 7, 14, tzinfo=UTC), "x", "Hamburg flat")
        self.assertEqual(crosscheck.assess(sp, self._hour(4), [], [p_act])["verdict"], "corroborated")
        self.assertEqual(crosscheck.assess(sp, self._hour(4), [], [p_flat])["verdict"], "contradicted")
        self.assertEqual(crosscheck.assess(sp, self._hour(4), [], [p_act, p_flat])["verdict"], "mixed")
        self.assertEqual(crosscheck.assess(sp, self._hour(4), [], [])["verdict"], "model-only")

    def test_stale_cam_is_not_evidence(self):
        a = {"cam": "c", "status": "stale/frozen", "features": {"whitewater": .3}, "age_min": 999}
        r = crosscheck.assess(SPOT_BY_KEY["hamburg"], self._hour(4), [a], [])
        self.assertEqual(r["verdict"], "model-only"); self.assertTrue(r["notes"])

    def test_hindcast_and_calibration(self):
        t0 = datetime(2026, 12, 6, 0, tzinfo=UTC)
        hrs = mk(t0, [8] * 24 + [28] * 20 + [8] * 12, wdir=260)
        res = crosscheck.hindcast_session(SPOT_BY_KEY["hamburg"], {"id": "s", "date": "2026-12-07", "claim": "active"}, hrs)
        self.assertTrue(res["ok"]); self.assertTrue(res["agree"])
        self.assertIsNone(crosscheck.suggest_wave_scale([res], 0.55))
        many = [dict(res, peak_surf_ft=1.0)] * 3
        self.assertGreater(crosscheck.suggest_wave_scale(many, 0.55)["suggested_wave_scale"], 0.55)


class EndToEndTests(unittest.TestCase):
    def test_demo_evidence_and_payload(self):
        from zoneinfo import ZoneInfo
        ET = ZoneInfo("America/New_York")
        now = datetime(2026, 12, 7, 10, tzinfo=ET)
        res = {k: (SPOT_BY_KEY[k], model.run_spot(SPOT_BY_KEY[k], demo.build_hours())) for k in ("hamburg", "lesp", "edgewater")}
        root, dc, dp = evidence.demo_inputs(res, now)
        ev = evidence.build(res, now, root, dc, dp)
        self.assertEqual(ev["hamburg"]["verdict"], "corroborated")
        self.assertEqual(ev["lesp"]["verdict"], "contradicted")
        self.assertEqual(ev["edgewater"]["verdict"], "model-only")
        wins = {k: model.find_windows(s, h) for k, (s, h) in res.items()}
        payload = report.build_payload(res, wins, {"mode": "demo", "banner": "", "generated": "", "horizon": "", "obs": [], "level": None, "errors": [], "alerts": []}, ev, {})
        html = report.render_html(payload)
        json.dumps(payload)
        self.assertIn("hourly-strip", html); self.assertNotIn("__PAYLOAD__", html)


if __name__ == "__main__":
    unittest.main()
