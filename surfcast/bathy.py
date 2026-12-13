"""Bathymetry hook: nearshore depth profiles + a crude "does this look like it organises waves?" read.

!! NOAA's Great Lakes bathymetry is licensed "not to be used for navigation" (planning/modelling only) and nautical
   charts (NOAA ENC / USCG) are NOT a surf-forecasting product. This module only ever *suggests* spots to go look at.
!! The build sandbox had no internet, so NO real bathymetry has been pulled or analysed yet. Everything here is tested
   against synthetic profiles only.

Point it at data one of three ways:
  * SURFCAST_BATHY_URL=<ArcGIS ImageServer base URL>   (uses .../identify; find the Great Lakes / NCEI DEM image
    service in the NOAA NCEI ArcGIS REST directory, https://gis.ngdc.noaa.gov/arcgis/rest/services)
  * a local CSV/XYZ grid  (lat,lon,depth_m)  via CSVGridSampler("grid.csv")
  * any callable (lat, lon) -> depth_m (positive down) via FuncSampler
"""
from __future__ import annotations
import csv
import json
import math
import os
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Callable, Optional

from .geo import dest


class FuncSampler:
    def __init__(self, fn: Callable[[float, float], Optional[float]]):
        self.fn = fn

    def depth_m(self, lat: float, lon: float):
        return self.fn(lat, lon)


class CSVGridSampler:
    """Nearest-neighbour lookup on a (lat, lon, depth_m) CSV. Elevation-style files (negative = underwater) are flipped."""
    def __init__(self, path: str, cell_deg: float = 0.01):
        self.cell = cell_deg
        self.buckets: dict = {}
        with open(path, newline="") as f:
            for row in csv.reader(f):
                try:
                    la, lo, z = float(row[0]), float(row[1]), float(row[2])
                except (ValueError, IndexError):
                    continue
                self.buckets.setdefault((round(la / cell_deg), round(lo / cell_deg)), []).append((la, lo, z))

    def depth_m(self, lat: float, lon: float):
        ci, cj = round(lat / self.cell), round(lon / self.cell)
        best = None
        for di in (-1, 0, 1):
            for dj in (-1, 0, 1):
                for la, lo, z in self.buckets.get((ci + di, cj + dj), ()):
                    d = (la - lat) ** 2 + ((lo - lon) * math.cos(math.radians(lat))) ** 2
                    if best is None or d < best[0]:
                        best = (d, z)
        if best is None or best[0] > (2 * self.cell) ** 2:
            return None
        return -best[1] if best[1] < 0 else best[1]


class ImageServerSampler:
    """ArcGIS ImageServer identify. Pixel values are interpreted as elevation (m, negative = underwater)."""
    def __init__(self, base_url: str, timeout: int = 20):
        self.base, self.timeout = base_url.rstrip("/"), timeout

    @staticmethod
    def parse(doc: dict):
        v = doc.get("value")
        if v in (None, "NoData", ""):
            return None
        try:
            z = float(v)
        except ValueError:
            return None
        return -z if z < 0 else None     # land (>=0) -> None

    def depth_m(self, lat: float, lon: float):
        q = urllib.parse.urlencode({"geometry": json.dumps({"x": lon, "y": lat, "spatialReference": {"wkid": 4326}}),
                                    "geometryType": "esriGeometryPoint", "returnGeometry": "false", "f": "json"})
        with urllib.request.urlopen(f"{self.base}/identify?{q}", timeout=self.timeout) as r:
            return self.parse(json.loads(r.read().decode()))


def sampler_from_env():
    url = os.environ.get("SURFCAST_BATHY_URL")
    return ImageServerSampler(url) if url else None


def profile(sampler, lat: float, lon: float, bearing: float, step_km: float = 0.25, max_km: float = 6.0) -> list:
    """[(km_from_point, depth_m or None)] along the outward bearing."""
    out, d = [], 0.0
    while d <= max_km + 1e-9:
        la, lo = dest(lat, lon, bearing, d)
        out.append((round(d, 3), sampler.depth_m(la, lo)))
        d += step_km
    return out


@dataclass
class Read:
    depth_1km: Optional[float]
    depth_3km: Optional[float]
    slope_m_per_km: Optional[float]
    bar_height_m: float
    label: str
    detail: str


def read_profile(prof: list) -> Read:
    """Heuristics (NOT validated against real surf-break data):
      * slope  = mean depth gain per km between 0.25 and 2 km. Gentle (<~6 m/km) = long, slow shoaling; steep (>~15) = shore-dump.
      * bar    = a seaward-side shoal: the largest rise in depth profile going out then dropping again (>=0.8 m) - a candidate bar/point.
    """
    pts = [(d, z) for d, z in prof if z is not None]
    if len(pts) < 6:
        return Read(None, None, None, 0.0, "insufficient data", "Fewer than 6 usable depth samples (land/no-data).")
    at = lambda km: min(pts, key=lambda p: abs(p[0] - km))[1]
    z1, z3 = at(1.0), at(3.0)
    near = [(d, z) for d, z in pts if 0.25 <= d <= 2.0]
    slope = (near[-1][1] - near[0][1]) / (near[-1][0] - near[0][0]) if len(near) >= 2 and near[-1][0] > near[0][0] else None
    bar = 0.0
    # a bar = depth gets shallower going seaward after having been deeper closer in
    deepest_so_far = pts[0][1]
    for d, z in pts[1:]:
        if z > deepest_so_far:
            deepest_so_far = z
        bar = max(bar, deepest_so_far - z) if z < deepest_so_far and d < 3.0 else bar
    if slope is None:
        label = "insufficient data"
    elif slope < 6:
        label = "gentle shoaling" + (" + bar/shoal" if bar >= 0.8 else "")
    elif slope < 15:
        label = "moderate slope" + (" + bar/shoal" if bar >= 0.8 else "")
    else:
        label = "steep (shore-break risk)"
    return Read(round(z1, 1), round(z3, 1), None if slope is None else round(slope, 1), round(bar, 1), label,
                f"depth {z1:.1f} m @1 km, {z3:.1f} m @3 km; slope {slope:.1f} m/km; bar/shoal relief {bar:.1f} m")


def survey_spot(sampler, spot) -> Read:
    return read_profile(profile(sampler, spot.lat, spot.lon, spot.face))
