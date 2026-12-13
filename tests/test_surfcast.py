import sys, unittest, os
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from surfcast import geo, model, sources, demo
from surfcast.config import SPOTS, SPOT_BY_KEY, LAKE_POLY, fetch_for

ET = ZoneInfo("America/New_York")


class GeoTests(unittest.TestCase):
    def test_sun_times_buffalo_december(self):
        r, s = geo.sun_times(42.75, -78.9, date(2026, 12, 7))
        self.assertLess(abs((r.astimezone(ET).hour * 60 + r.astimezone(ET).minute) - (7 * 60 + 33)), 8)
        self.assertLess(abs((s.astimezone(ET).hour * 60 + s.astimezone(ET).minute) - (16 * 60 + 42)), 8)

    def test_spots_offshore_points_in_lake(self):
        for s in SPOTS:
            self.assertTrue(geo.point_in_poly(*s.offshore_pt, LAKE_POLY), s.key)

    def test_fetch_directional_sense(self):
        # Hamburg: offshore (ESE) fetch tiny; WSW fetch long
        self.assertLess(fetch_for("hamburg", 126), 15)
        self.assertGreater(fetch_for("hamburg", 255), 80)

    def test_angdiff(self):
        self.assertEqual(geo.angdiff(350, 10), 20)


class ModelTests(unittest.TestCase):
    def test_growth_monotonic_and_calibration(self):
        h20, _ = model.sea_state(20, 110, 12)
        h30, _ = model.sea_state(30, 110, 12)
        self.assertGreater(h30, h20)
        hs31, tp = model.sea_state(31, fetch_for("hamburg", 265), 12)
        self.assertAlmostEqual(hs31 * model.Tuning().wave_scale, 2.0, delta=0.4)  # Windfinder ref ~2 m
        self.assertEqual(model.sea_state(0.5, 100, 6), (0.0, 0.0))

    def test_duration_limits_growth(self):
        self.assertLess(model.sea_state(25, 150, 2)[0], model.sea_state(25, 150, 12)[0])

    def test_wind_quality_prefers_offshore_and_light(self):
        facing = 308
        off = model.wind_quality(10, 14, 128, facing)
        on = model.wind_quality(10, 14, 308, facing)
        self.assertGreater(off, on)
        self.assertGreater(model.wind_quality(8, 10, 270, facing), model.wind_quality(30, 36, 270, facing))

    def test_swell_persists_after_wind_drops(self):
        t0 = datetime(2026, 12, 7, 12, tzinfo=timezone.utc)
        hrs = [model.Hour(t0 + timedelta(hours=i), 30 if i < 10 else 3, 260, 38) for i in range(20)]
        out = model.run_spot(SPOT_BY_KEY["hamburg"], hrs)
        self.assertGreater(out[12].surf_ft, 0.4 * out[9].surf_ft)
        self.assertGreater(out[12].swell_ft, out[12].sea_ft)

    def test_offshore_wind_makes_no_surf(self):
        t0 = datetime(2026, 12, 7, 12, tzinfo=timezone.utc)
        hrs = [model.Hour(t0 + timedelta(hours=i), 25, 130, 30) for i in range(12)]
        out = model.run_spot(SPOT_BY_KEY["hamburg"], hrs)
        self.assertLess(max(h.surf_ft for h in out), 0.5)

    def test_demo_replay_finds_messy_window_dec7(self):
        hrs = demo.build_hours()
        sp = SPOT_BY_KEY["hamburg"]
        out = model.run_spot(sp, hrs)
        wins = model.find_windows(sp, out)
        self.assertTrue(wins)
        w = wins[0]
        self.assertEqual(w.start.astimezone(ET).date(), date(2026, 12, 7))
        self.assertGreaterEqual(w.peak_surf_ft, 3.5)
        self.assertTrue(all(h.daylight for h in out if w.start <= h.t < w.end))


class SourceParseTests(unittest.TestCase):
    def test_iso_duration(self):
        self.assertEqual(sources.parse_iso_duration("PT3H"), timedelta(hours=3))
        self.assertEqual(sources.parse_iso_duration("P1DT6H"), timedelta(days=1, hours=6))

    def test_grid_parse(self):
        props = {
            "windSpeed": {"values": [{"validTime": "2026-12-14T15:00:00+00:00/PT3H", "value": 37.0}]},
            "windDirection": {"values": [{"validTime": "2026-12-14T15:00:00+00:00/PT3H", "value": 250}]},
            "windGust": {"values": [{"validTime": "2026-12-14T15:00:00+00:00/PT2H", "value": 55.6}]},
            "weather": {"values": [{"validTime": "2026-12-14T16:00:00+00:00/PT2H", "value": [{"weather": "snow_showers"}]}]},
        }
        hrs = sources.hours_from_grid(props)
        self.assertEqual(len(hrs), 3)
        self.assertAlmostEqual(hrs[0].wind_kt, 20.0, delta=0.1)
        self.assertAlmostEqual(hrs[0].gust_kt, 30.0, delta=0.1)
        self.assertTrue(hrs[1].snow and not hrs[0].snow)
        self.assertEqual(hrs[2].gust_kt, hrs[2].wind_kt)  # no gust layer -> equal to wind

    def test_ndbc_parse(self):
        txt = ("#YY  MM DD hh mm WDIR WSPD GST  WVHT   DPD   APD MWD   PRES  ATMP  WTMP  DEWP  VIS PTDY  TIDE\n"
               "#yr  mo dy hr mn degT m/s  m/s     m   sec   sec degT   hPa  degC  degC  degC  nmi  hPa    ft\n"
               "2026 12 10 14 00 260 12.0 15.4  2.1   7.0   5.5 270 1002.0   3.0   9.5   MM   MM   MM    MM\n"
               "2026 12 10 13 00 255 MM MM MM MM MM MM 1001.0 MM MM MM MM MM MM\n")
        rows = sources.parse_ndbc_realtime(txt)
        self.assertEqual(len(rows), 2)
        self.assertLess(rows[0]["t"], rows[1]["t"])
        last = rows[-1]
        self.assertAlmostEqual(last["wspd_kt"], 12.0 / 0.514444, delta=0.01)
        self.assertAlmostEqual(last["hs_ft"], 2.1 * 3.28084, delta=0.01)
        self.assertIsNone(rows[0]["hs_ft"])

    def test_alert_filter(self):
        doc = {"features": [{"properties": {"event": "Gale Warning", "headline": "g", "onset": "2026-12-17T10:00:00-05:00", "ends": "2026-12-18T04:00:00-05:00"}},
                            {"properties": {"event": "Frost Advisory"}}]}
        self.assertEqual([a["event"] for a in sources.parse_alerts(doc)], ["Gale Warning"])

    def test_coops_parse(self):
        doc = {"data": [{"t": "2026-12-10 12:00", "v": "573.21"}, {"t": "bad", "v": "x"}]}
        self.assertEqual(len(sources.parse_coops_levels(doc)), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
