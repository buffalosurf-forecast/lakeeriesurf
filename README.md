# Lake Erie surf outlook - v0.2

Wind forecast -> fetch/duration-limited wave estimate -> hourly surf score for **25 spots**, with camera / social / history
cross-checks. Estimates rank hours and spots; they do not replace buoys, Surfline, or your eyes.

```
python run_surfcast.py --demo                                  # offline synthetic storm replay
python run_surfcast.py --live --evidence                       # NWS + Open-Meteo (+ cams/posts you've registered)
python run_surfcast.py --live --region "NY,Ontario" --status listed,hunch --json
python run_surfcast.py --scout | --osm | --validate            # discovery / hindcast tools
python run_surfcast.py --capture                               # archive stills from cams.local.json (cron it)
python run_surfcast.py --label CAMKEY 2026-12-07T10 surfable   # label an archived frame
python -m unittest discover -s tests                           # 83 tests
```

## Email + scheduling
`--notify` emails a phone-friendly digest with an **Open full report** button (spots deep-link to `#spot=<key>`); see **SETUP.md**
for the GitHub Actions workflow (10PM/5AM/9AM/12PM/3PM ET) or cron. `--notify-preview FILE` shows the email without sending.

## What changed in v0.3 - NOAA wave guidance + field reports
1. **NOAA/NWS wave guidance** (`sources.fetch_nws_waves`). The NWS gridpoint forecast already carries a `waveHeight` layer over the Great Lakes
   (forecaster-reviewed output of NOAA's Great Lakes WAVEWATCH III system). It is read from the same offshore grid cell used for wind, so there
   are no new dependencies and no GRIB decoding. It is an **open-water significant height**, so it is plotted next to the wind model's own
   open-water height (`Hour.open_ft`), not against the beach-face estimate. A gap of >= 1 ft **and** >= 40% flags the hour ("NOAA waves higher/lower
   than wind model") and drops confidence one notch. The score is unchanged by default; `--tune noaa_weight=0.5` blends the open-water height toward
   NOAA's (it can only rescale waves the wind model already sees). Ontario spots have no NWS grid, so no NOAA waves there.
   Not used: GLERL's experimental WW3 (NetCDF on a THREDDS server, 3-day rolling window, research-grade) and the NOMADS GRIB files (need GRIB decoders).
2. **Field reports by email** (`surfcast/reports.py`). Reply to a digest, or tap **Send a report** / **Report this spot** in it, with a few words and/or photos.
   Each scheduled run reads the last 3 days of matching mail over IMAP (read-only), turns each into a post flagged as yours, and compares the size you give
   with the model's. See the module docstring and SETUP.md for the limits (keyword parsing, photo analysis is only whitewater/EXIF, sender allow-list).
   `--no-reports` turns it off.

## What changed in v0.2
1. **Hourly windows.** Each window now has a **prime window** (<= 4 h around the peak hour, >= 85% of peak score), the best hour,
   and the surrounding session. The report adds an hour-by-hour strip per spot and a spots x hours heatmap. Each hour carries a
   confidence flag (lead time + NWS/Open-Meteo disagreement).
2. **25 spots** (was 5), tagged `listed` (Surfline / Surf-Forecast), `community` (Great Lakes Surf Radar, Reddit, press) or `hunch`
   (not on any listing; unverified). Ontario spots use Open-Meteo wind only (NWS has no Canadian grid).
3. **Evidence layer** (cams, posts, hindcast, bathymetry, OSM, exposure screen) - see below for what is real vs. a hook.
4. Bug fix: spot-specific flags no longer leak between spots.

## Evidence layer - honest status
| Piece | State |
|---|---|
| Camera registry, still archiving, frozen-frame + night/fog detection, whitewater features, nearest-labelled-frame comparison | Implemented + unit-tested on synthetic frames. **No camera is pre-wired.** Put direct still-image URLs in `cams.local.json` (see example). |
| "Compare with prior visuals from surfable periods" | Works only against frames **you archive and label** (`--capture`, `--label`). No public historical camera archive was found. |
| NOAA wave guidance | Parsing, comparison and email/report display are unit-tested on fixtures + a synthetic demo. **Never run against the live NWS API from the build sandbox**; whether a given offshore grid cell carries `waveHeight` is something only a live run can tell (the report's "Data issues" line says so). |
| Emailed field reports | IMAP search/fetch, parsing, allow-list, auth-header check, photo EXIF/GPS - tested with mocked IMAP and generated messages. **Not run against a real Gmail inbox yet.** |
| Reddit | Implemented (OAuth client-credentials); needs `REDDIT_CLIENT_ID/SECRET/USER_AGENT`. Not run live. |
| Instagram / Facebook / WhatsApp | No public search API. Paste into `posts.manual.json`. |
| Hindcast of known surfable days | `--validate` runs the model on Open-Meteo reanalysis wind for `known_sessions.json`. Seeded with 2 press/Reddit **leads**, not verified sessions. Add your own. |
| Bathymetry / charts | `bathy.py` reads a NOAA ImageServer (`SURFCAST_BATHY_URL`) or local grid and reports slope/bar. **Never run on real data yet.** NOAA bathymetry is "not for navigation"; nautical charts aren't a surf product. |
| Exposure screen (`--scout`) | Geometry only on a coarse polygon; doesn't reproduce known spot rankings (Hamburg/Woodlawn rank low) - a hunch generator, nothing more. |
| OpenStreetMap candidates (`--osm`) | Implemented (Overpass); not run live. |

Nothing that touches the internet was run against live endpoints from the build sandbox; those paths are tested with fixtures
and mocks only. Expect small fixes on first live run.

## Files
`surfcast/` config (spots, polygon) · model · sources (NWS, Open-Meteo, NDBC, CO-OPS) · cams · vision · social · crosscheck · evidence ·
bathy · scout · osm · report + template.html · demo. `known_sessions.json`, `cams.local.example.json`, `posts.manual.example.json`.

## Tuning / calibration
`--tune wave_scale=0.6 --tune go_score=45`. Best calibration data = your own sessions: date, spot, what you rode.
