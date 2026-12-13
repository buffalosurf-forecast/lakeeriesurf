"""Cheap, explainable image features for 'does the water look rough?' (Pillow + numpy only, no ML models).

What this CAN do: measure whitewater/whitecap fraction, surface texture and where in the frame the bright water is,
then compare a frame with an archive of earlier frames from the SAME camera that you (or the forecast) labelled.
What it can NOT do: measure wave height, tell surfable from blown-out by itself, or see through night/fog/ice/snow.
Glare, boats, snow-covered beach, ice and overcast sky all look like 'whitewater' to this - hence the quality flags
and the requirement to define a water-only ROI per camera.
"""
from __future__ import annotations
import io
import math
from dataclasses import dataclass

import numpy as np
from PIL import Image

FEATURE_KEYS = ("whitewater", "texture", "near", "mid", "far", "lum_std")


def load(src) -> Image.Image:
    if isinstance(src, Image.Image):
        return src.convert("RGB")
    if isinstance(src, (bytes, bytearray)):
        return Image.open(io.BytesIO(src)).convert("RGB")
    return Image.open(src).convert("RGB")


def features(src, roi=(0.0, 0.0, 1.0, 1.0), width: int = 192) -> dict:
    """roi = (x0, y0, x1, y1) as fractions of the frame covering WATER ONLY (exclude sky, sand, boats, timestamp bars)."""
    im = load(src)
    W, H = im.size
    x0, y0, x1, y1 = roi
    im = im.crop((int(x0 * W), int(y0 * H), max(int(x1 * W), int(x0 * W) + 8), max(int(y1 * H), int(y0 * H) + 8)))
    h = max(8, int(im.size[1] * width / max(im.size[0], 1)))
    im = im.resize((width, h))
    a = np.asarray(im, dtype=np.float32) / 255.0
    mx, mn = a.max(axis=2), a.min(axis=2)
    sat = np.where(mx > 0, (mx - mn) / np.maximum(mx, 1e-6), 0.0)
    lum = 0.299 * a[..., 0] + 0.587 * a[..., 1] + 0.114 * a[..., 2]
    mean_l, std_l = float(lum.mean()), float(lum.std())
    # whitecaps: locally brighter than the frame's water body AND low saturation
    thresh = max(0.55, float(np.percentile(lum, 70)) + 0.12)
    white = (lum > thresh) & (sat < 0.28)
    gy, gx = np.gradient(lum)
    tex = float(np.sqrt(gx ** 2 + gy ** 2).mean())
    rows = np.array_split(white, 3, axis=0)       # top = far, bottom = near (camera looking out to the lake)
    far, mid, near = (float(r.mean()) for r in rows)
    q = "ok"
    if mean_l < 0.12:
        q = "too dark (night/low light)"
    elif std_l < 0.035 and mean_l > 0.6:
        q = "low contrast bright (fog/snow/overexposed)"
    elif std_l < 0.02:
        q = "low contrast (fog/lens/frozen frame?)"
    return {"whitewater": round(float(white.mean()), 4), "texture": round(tex, 4), "near": round(near, 4),
            "mid": round(mid, 4), "far": round(far, 4), "lum_mean": round(mean_l, 3), "lum_std": round(std_l, 4), "quality": q}


def sea_state_label(f: dict, calm_below: float = 0.03, active_above: float = 0.08) -> str:
    """UNCALIBRATED default thresholds on the whitewater fraction. Calibrate per camera via the archive."""
    if f.get("quality", "ok") != "ok":
        return "unusable"
    w = f["whitewater"]
    return "calm" if w < calm_below else "active" if w >= active_above else "small"


def _vec(f: dict) -> np.ndarray:
    return np.array([f[k] for k in FEATURE_KEYS], dtype=np.float32)


def nearest(f: dict, library: list, k: int = 3, min_per_label: int = 2) -> dict:
    """k-nearest labelled archive frames from the same camera. `library` = [{'features':..., 'label':..., 't':...}]."""
    lab = [e for e in library if e.get("label")]
    counts = {}
    for e in lab:
        counts[e["label"]] = counts.get(e["label"], 0) + 1
    if len([c for c in counts.values() if c >= min_per_label]) < 2:
        return {"ok": False, "reason": f"need >= {min_per_label} labelled frames in at least 2 classes (have {counts or 'none'})"}
    mat = np.stack([_vec(e["features"]) for e in lab])
    sd = mat.std(axis=0) + 1e-3
    d = np.sqrt((((mat - _vec(f)) / sd) ** 2).sum(axis=1))
    idx = np.argsort(d)[:k]
    votes = {}
    for i in idx:
        votes[lab[i]["label"]] = votes.get(lab[i]["label"], 0) + 1.0 / (1e-3 + d[i])
    best = max(votes, key=votes.get)
    return {"ok": True, "label": best, "neighbours": [{"label": lab[i]["label"], "t": lab[i].get("t"), "dist": round(float(d[i]), 2)} for i in idx]}


def thumbnail_b64(src, roi=(0, 0, 1, 1), px: int = 220) -> str:
    import base64
    im = load(src)
    im.thumbnail((px, px))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=70)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()


def synth_frame(rough: float, seed: int = 0, size=(320, 200), label: str = "SYNTHETIC") -> Image.Image:
    """Procedural lake frame for demos/tests: sky strip on top, water below, whitecaps ~ `rough` (0-1). Clearly watermarked."""
    from PIL import ImageDraw
    rng = np.random.default_rng(seed)
    W, H = size
    sky_h = int(H * 0.28)
    a = np.zeros((H, W, 3), np.float32)
    a[:sky_h] = (0.62, 0.70, 0.78)
    water = np.zeros((H - sky_h, W, 3), np.float32)
    water[...] = (0.16, 0.30, 0.38)
    noise = rng.normal(0, 0.05 + 0.05 * rough, water.shape[:2])[..., None]
    water += noise
    n_caps = int(rough * 1800)
    for _ in range(n_caps):
        y = int(rng.beta(2.0, 1.2) * (H - sky_h - 2))
        x = int(rng.integers(0, W - 8))
        L = int(rng.integers(3, 8) * (0.6 + y / (H - sky_h)))
        water[y:y + 1 + int(y / 40), x:x + L] = 0.88
    a[sky_h:] = water
    im = Image.fromarray((np.clip(a, 0, 1) * 255).astype(np.uint8))
    ImageDraw.Draw(im).text((6, 4), label, fill=(255, 40, 40))
    return im


SYNTH_ROI = (0.0, 0.32, 1.0, 1.0)
