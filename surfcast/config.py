"""Spots, buoys, and a coarse Lake Erie outline used for fetch estimation.

!! Coordinates and `facing` bearings are approximate - verify and tune them against your own
   sessions. `facing` = compass bearing the beach looks toward (the direction of open water).
   Wind coming FROM the facing direction is onshore; from the opposite direction is offshore.
   If `facing` is None it is derived from the coarse shoreline polygon (shore normal) - treat as a first guess.

Spot `status`
  listed     - appears on Surfline and/or Surf-Forecast (see `sources`)
  community  - named in open/community sources (Great Lakes Surf Radar, Reddit, local press) but not on those two
  hunch      - NOT found in any surf listing; proposed from shoreline geometry / general geography. Unverified.
"""
from __future__ import annotations
from dataclasses import dataclass
from functools import lru_cache
from .geo import dest, effective_fetch_km, point_in_poly, shore_normal, haversine_km

# Coarse shoreline polygon (lat, lon). Long Point + its bay are treated as land. Islands ignored.
LAKE_POLY = [
    (42.880, -78.895),   # Buffalo harbor
    (42.795, -78.846),   # Woodlawn
    (42.748, -78.928),   # HAMBURG BEACH
    (42.686, -79.037),   # STURGEON POINT
    (42.627, -79.085),   # Evangola
    (42.545, -79.175),   # Silver Creek
    (42.493, -79.336),   # Dunkirk
    (42.410, -79.480),   # LAKE ERIE STATE PARK
    (42.335, -79.600),   # Barcelona
    (42.270, -79.710),   # Ripley
    (42.225, -79.830),   # North East PA
    (42.200, -79.950),   # Harborcreek
    (42.172, -80.070),   # PRESQUE ISLE EAST
    (42.165, -80.150),   # PRESQUE ISLE WEST
    (42.070, -80.350),
    (41.975, -80.540),   # Conneaut
    (41.905, -80.790),   # Ashtabula
    (41.765, -81.280),   # Fairport Harbor
    (41.510, -81.700),   # Cleveland
    (41.475, -82.180),   # Lorain
    (41.430, -82.360),   # Vermilion
    (41.460, -82.700),   # Sandusky
    (41.545, -82.710),   # Marblehead
    (41.510, -82.930),   # Port Clinton
    (41.610, -83.170),
    (41.690, -83.440),   # Toledo / Maumee Bay
    (41.960, -83.260),   # Stony Point
    (42.050, -83.150),   # Detroit River mouth
    (42.100, -83.110),   # Amherstburg
    (42.040, -82.930),   # Colchester
    (42.030, -82.730),   # Kingsville
    (42.040, -82.600),   # Leamington
    (41.910, -82.520),   # Point Pelee
    (42.000, -82.450),
    (42.090, -82.460),   # Wheatley
    (42.255, -81.900),   # Rondeau
    (42.660, -81.210),   # Port Stanley
    (42.640, -80.800),   # Port Burwell
    (42.620, -80.450),   # Long Point (spit start)
    (42.570, -80.300),
    (42.550, -80.050),   # Long Point tip
    (42.800, -80.070),   # Nanticoke
    (42.820, -79.930),   # Selkirk
    (42.850, -79.575),   # Port Maitland
    (42.875, -79.250),   # Port Colborne
    (42.835, -79.067),   # Point Abino (headland)
    (42.866, -79.040),   # Crystal Beach
    (42.895, -78.935),   # Fort Erie
]

LINKS_SURFRADAR = ("Great Lakes Surf Radar (Erie)", "https://surfradar.info/publ/dashboards/erie/6")
_SL = "https://www.surfline.com/surf-report/"
_SF = "https://www.surf-forecast.com/breaks/"
REGIONS = ["NY - Buffalo/Southtowns", "NY - Chautauqua", "PA - Erie", "OH - Northeast", "ON - North shore"]


@dataclass(frozen=True)
class Spot:
    key: str
    name: str
    lat: float
    lon: float
    facing: float | None = None
    region: str = ""
    status: str = "listed"            # listed | community | hunch
    sources: tuple = ()               # where the spot comes from, e.g. ("Surfline", "Surf-Forecast")
    wx: tuple = ("nws", "om")         # forecast sources to use (Canada has no NWS grid)
    buoys: tuple = ()
    links: tuple = ()                 # ((label, url), ...) for manual cross-checks
    note: str = ""

    @property
    def face(self) -> float:
        return self.facing if self.facing is not None else _auto_face(self.key)

    @property
    def offshore_pt(self) -> tuple[float, float]:
        """First open-water point seaward of the spot, +1.5 km (start point for fetch ray-casting)."""
        f = self.face
        if point_in_poly(self.lat, self.lon, LAKE_POLY):
            return dest(self.lat, self.lon, f, 1.5)
        d = 0.0
        while d < 15.0:
            d += 0.25
            la, lo = dest(self.lat, self.lon, f, d)
            if point_in_poly(la, lo, LAKE_POLY):
                return dest(la, lo, f, 1.5)
        return dest(self.lat, self.lon, f, 3.0)

    @property
    def grid_pt(self) -> tuple[float, float]:
        """Point used to sample gridded wind (over water, a few km offshore)."""
        return dest(self.lat, self.lon, self.face, 6.0)

    @property
    def km_from_buffalo(self) -> float:
        return round(haversine_km(42.886, -78.878, self.lat, self.lon))


@lru_cache(maxsize=None)
def _auto_face(key: str) -> float:
    s = SPOT_BY_KEY[key]
    return float(shore_normal(LAKE_POLY, s.lat, s.lon))


SPOTS = [
    # ---------------- NY - Buffalo / Southtowns ----------------
    Spot("woodlawn", "Woodlawn Beach", 42.7945, -78.8470, None, REGIONS[0], "listed",
         ("Surfline", "Great Lakes Surf Radar"), buoys=("45142",),
         links=(LINKS_SURFRADAR,), note="Surfline lists a (no-cam) spot here. Closest listed spot to Buffalo."),
    Spot("hamburg", "Hamburg Beach", 42.748, -78.928, 308, REGIONS[0], "listed",
         ("Surfline", "Great Lakes Surf Radar", "Reddit/local press"), buoys=("45142",),
         links=(("Surfline", _SL + "hamburg-beach/584204204e65fad6a770951e"),
                ("Windfinder", "https://www.windfinder.com/weatherforecast/lake_erie_hamburg_beach")),
         note="Surfline lists ESE as offshore here. North end is the usual surf spot."),
    Spot("sturgeon", "Sturgeon Point", 42.686, -79.037, 305, REGIONS[0], "community",
         ("Reddit/local press", "Great Lakes Surf Radar"), buoys=("45142",),
         links=(("Windfinder", "https://www.windfinder.com/weatherforecast/lake_erie_hamburg_beach"),),
         note="Locals say north end; slightly less rocky than Hamburg."),
    Spot("wendt", "Wendt Beach", 42.662, -79.052, None, REGIONS[0], "listed", ("Surfline",), buoys=("45142",),
         note="Surfline lists a (no-cam) spot. Between Sturgeon Pt and Bennett Beach."),
    Spot("bennett", "Bennett Beach (Angola)", 42.646, -79.066, None, REGIONS[0], "listed", ("Surfline",), buoys=("45142",),
         note="Surfline lists a (no-cam) spot."),
    Spot("evangola", "Evangola State Park", 42.627, -79.085, None, REGIONS[0], "listed", ("Surfline", "Great Lakes Surf Radar"),
         buoys=("45142",), links=(("Surfline", _SL + "evangola/584204204e65fad6a7709521"),),
         note="Park beach faces NW/WNW - takes the long W-SW fetch."),
    Spot("point_breeze", "Point Breeze", 42.603, -79.105, None, REGIONS[0], "listed", ("Surfline",), buoys=("45142",),
         note="Surfline lists a (no-cam) spot. Creek-mouth shoreline near Irving."),
    Spot("sunset_bay", "Sunset Bay / Cattaraugus Creek mouth", 42.5727, -79.1397, None, REGIONS[0], "hunch",
         ("model/geography hunch",), buoys=("45142",),
         note="HUNCH: creek-mouth deltas build shoals/bars that can organise wind swell; not on Surfline/Surf-Forecast. "
              "Verify with NOAA bathymetry (see bathy.py) and a visit. Cattaraugus Creek is a Seneca Nation / public-access mix - check access."),
    Spot("gratiot", "Point Gratiot / Dunkirk (Wright Park)", 42.502, -79.352, 285, REGIONS[1], "listed",
         ("Surfline", "Surf-Forecast", "Great Lakes Surf Radar"), buoys=("45167",),
         links=(("Surf-Forecast (Dunkirk)", _SF + "Dunkirk"),),
         note="Surfline 'Gratiot Point' + Surf-Forecast 'Dunkirk' / 'Wright Park Beach Point' treated as one area. Faces roughly W."),
    Spot("lesp", "Lake Erie State Park", 42.410, -79.480, 320, REGIONS[1], "listed",
         ("Surfline", "Great Lakes Surf Radar"), buoys=("45167",),
         links=(("Surfline", _SL + "lake-erie-state-park/584204204e65fad6a7709523"),),
         note="Farther southwest; takes more of the long SW/WSW fetch."),
    Spot("barcelona", "Barcelona Harbor (Westfield)", 42.335, -79.600, None, REGIONS[1], "hunch",
         ("model/geography hunch",), buoys=("45167",),
         note="HUNCH: harbor breakwater on an open NW-facing shore. Not on Surfline/Surf-Forecast. Pier/breakwater safety applies."),
    # ---------------- PA - Erie ----------------
    Spot("pi_west", "Presque Isle - West beaches", 42.165, -80.150, 315, REGIONS[2], "listed",
         ("Surfline", "Surf-Forecast (Erie)", "Surf Captain"), buoys=("45167",),
         links=(("Surf Captain", "https://surfcaptain.com/forecast/presque-isle-west-pennsylvania"),
                ("Surfline", _SL + "presque-isle-state-park/584204204e65fad6a7709525"),
                ("Surf-Forecast (Erie)", _SF + "Erie")),
         note="Check current park rules: surfing was authorized only at Beach 1 and east end of Beach 10 (2022)."),
    Spot("pi_east", "Presque Isle - North/East beaches", 42.172, -80.070, 20, REGIONS[2], "listed",
         ("Surf Captain", "Surf-Forecast (Erie)"), buoys=("45167",),
         links=(("Surf Captain", "https://surfcaptain.com/forecast/presque-isle-east-pennsylvania"),
                ("Surf-Forecast (Erie)", _SF + "Erie")),
         note="Faces NNE; S/SSW wind is offshore here."),
    Spot("walnut_creek", "Walnut Creek / Fairview shore", 42.110, -80.265, None, REGIONS[2], "hunch",
         ("model/geography hunch", "Lake Erie fish-cam list (Walnut Creek PA cam)"), buoys=("45167",),
         note="HUNCH: open sandy shore west of Presque Isle that sees the same W-NW fetch with less crowding/regulation. "
              "A Walnut Creek PA cam appears in a public Lake Erie cam list - possible visual check."),
    # ---------------- OH - Northeast ----------------
    Spot("conneaut", "Conneaut Harbor / Township Park", 41.975, -80.540, None, REGIONS[3], "hunch",
         ("model/geography hunch",), buoys=("45167",),
         note="HUNCH: breakwater/pier + beach on a N-facing shore. Not on Surfline/Surf-Forecast."),
    Spot("walnut_beach", "Ashtabula - Walnut Beach", 41.905, -80.790, None, REGIONS[3], "community",
         ("Great Lakes Surf Radar",), buoys=("45167",), links=(LINKS_SURFRADAR,),
         note="Listed in the Great Lakes Surf Radar spot directory."),
    Spot("geneva", "Geneva-on-the-Lake / Saybrook", 41.859, -80.950, None, REGIONS[3], "listed",
         ("Surf-Forecast (Surfers Point Campground, Saybrook)", "Great Lakes Surf Radar"), buoys=("45167",),
         links=(("Surf-Forecast (Surfers Point Campground)", _SF + "Surfers-Point-Campground"),),
         note="Surf-Forecast's 'Surfers Point Campground' (NE Ohio, ~71 km from Youngstown airport per that page) and 'Saybrook' "
              "are placed here approximately - exact coordinates unverified."),
    Spot("mentor", "Mentor Headlands", 41.710, -81.370, None, REGIONS[3], "listed",
         ("Surf-Forecast", "Great Lakes Surf Radar"), buoys=("45167",),
         links=(("Surf-Forecast", _SF + "Mentor"),), note="Surf-Forecast 'Mentor'. Placed at the Headlands area (approx.)."),
    Spot("edgewater", "Edgewater Park (Cleveland)", 41.505, -81.739, 0, REGIONS[3], "listed",
         ("Surfline", "Surf-Forecast", "Great Lakes Surf Radar"), buoys=("45005",),
         links=(("Surf-Forecast (Edgwater Park)", _SF + "Edgwater-Park"),),
         note="Faces N: NW-N wind is onshore, S wind is offshore. Wind-swell spot with a Cleveland skyline backdrop (good for cams)."),
    # ---------------- ON - North shore (no NWS grid: Open-Meteo wind only) ----------------
    Spot("point_abino", "Point Abino / Crystal Beach", 42.835, -79.067, None, REGIONS[4], "community",
         ("Great Lakes Surf Radar", "Reddit/local press"), wx=("om",), buoys=("45142",),
         note="Headland on the north shore. Wind swell from SW-W wraps in; Canadian access/parking rules apply."),
    Spot("port_colborne", "Port Colborne (breakwaters)", 42.875, -79.250, None, REGIONS[4], "community",
         ("Great Lakes Surf Radar",), wx=("om",), buoys=("45142",),
         note="Faces S: needs S-SW wind. Different wind regime from NY spots."),
    Spot("port_maitland", "Port Maitland", 42.850, -79.575, None, REGIONS[4], "community",
         ("Great Lakes Surf Radar",), wx=("om",), buoys=("45142",),
         note="Faces S/SSE: lights up on the southerly gale ahead of a front when NY spots are blown out."),
]
SPOTS += [
    Spot("lakewood", "Lakewood Park / Rocky River (Cleveland west)", 41.4965, -81.8846, None, REGIONS[3], "hunch",
         ("exposure screen (scout.py)",), buoys=("45005",),
         note="HUNCH from the exposure screen (top-ranked unlisted stretch): N-facing shore west of Edgewater with the same "
              "NW-N exposure. Weak evidence - verify with bathymetry/cams. Cleveland Metroparks/municipal rules apply."),
    Spot("port_stanley", "Port Stanley", 42.660, -81.210, None, REGIONS[4], "listed", ("Surf-Forecast",), wx=("om",),
         buoys=("45132",), links=(("Surf-Forecast", _SF + "Port-Stanley"),),
         note="Surf-Forecast lists Port Stanley. S-facing: best on S-SW wind (pre-frontal), when NY/PA spots are blown out. Buoy 45132 is nearby."),
    Spot("port_burwell", "Port Burwell", 42.640, -80.800, None, REGIONS[4], "hunch",
         ("exposure screen (scout.py)",), wx=("om",), buoys=("45132",),
         note="HUNCH from the exposure screen: same S-facing north-shore stretch as Port Stanley, a few km of open fetch to the S-SW."),
]
SPOT_BY_KEY = {s.key: s for s in SPOTS}

# Listings I could not place with confidence - need coordinates from the source page/map before they become spots.
UNPLACED_LISTINGS = [
    {"name": "Erie Beach", "source": "Surf-Forecast", "url": _SF + "Erie-Beach",
     "why": "Name is ambiguous (could be the Ontario hamlet or PA); page coordinates not retrieved."},
]

BUOYS = {
    "45142": "Port Colborne (ECCC) - nearest to Hamburg",
    "45167": "Erie Nearshore",
    "45132": "Port Stanley - central lake",
    "45005": "West Erie - western basin",
}
WATER_LEVEL_STATION = "9063020"  # NOAA CO-OPS Buffalo


@lru_cache(maxsize=None)
def fetch_table(spot_key: str) -> tuple:
    """Upwind open-water fetch (km) for every 5 degrees of wind direction."""
    s = SPOT_BY_KEY[spot_key]
    la, lo = s.offshore_pt
    return tuple(effective_fetch_km(LAKE_POLY, la, lo, b) for b in range(0, 360, 5))


def fetch_for(spot_key: str, wind_from: float) -> float:
    return fetch_table(spot_key)[int(round((wind_from % 360) / 5.0)) % 72]
