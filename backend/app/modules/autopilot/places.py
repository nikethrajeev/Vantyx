"""Real places behind the paper people: a camera inside 360-degree photos, painted a little so both fit together.

The photos come from Poly Haven and are CC0: free for any use, without credit. They are fetched when a story needs them.
"""

import math
from pathlib import Path
from typing import Dict, Tuple

import httpx
import numpy as np
import skia

from app.core.config import settings
from app.modules.autopilot.paper import native

PHOTO = "https://dl.polyhaven.org/file/ph-assets/HDRIs/extra/Tonemapped%20JPG/{name}.jpg"
AGENT = {"User-Agent": "VantyxBot/1.0"}
# name: photo, direction (degrees), up/down, field of view, extra light (-) or darkness (+), light colour on the people
PLACES: Dict[str, Tuple[str, float, float, float, float, Tuple[float, float, float]]] = {
    "city street": ("urban_street_04", 115, 3, 70, -0.35, (0.96, 0.96, 1.0)),
    "small town": ("pretville_street", 112, -4, 76, 0.0, (1.0, 0.97, 0.94)),
    "modern city": ("potsdamer_platz", 195, 2, 78, -0.1, (0.95, 0.96, 1.0)),
    "old town square": ("quattro_canti", 50, 2, 78, -0.1, (1.0, 0.97, 0.94)),
    "night street": ("cobblestone_street_night", 95, 0, 80, -0.25, (0.92, 0.84, 0.72)),
    "grand hall": ("entrance_hall", 45, -5, 78, 0.0, (1.0, 0.97, 0.9)),
    "bathroom": ("en_suite", 350, -4, 92, 0.0, (1.0, 0.95, 0.84)),
    "living room": ("kiara_interior", 213, 8, 82, -0.1, (1.0, 0.95, 0.88)),
    "bedroom": ("hotel_room", 285, 0, 88, 0.0, (1.0, 0.95, 0.88)),
    "office": ("vintage_measuring_lab", 190, 2, 78, 0.25, (0.95, 0.97, 0.9)),
    "police room": ("vintage_measuring_lab", 190, 2, 78, 0.55, (0.95, 0.9, 0.8)),
    "cafe": ("comfy_cafe", 225, -2, 84, 0.0, (1.0, 0.97, 0.94)),
    "restaurant": ("bush_restaurant", 165, -2, 84, 0.0, (1.0, 0.96, 0.88)),
    "saloon": ("cowboy_town_saloon", 245, -2, 84, -0.3, (1.0, 0.86, 0.7)),
    "shop": ("phone_shop", 185, -2, 80, 0.0, (1.0, 0.99, 0.94)),
    "palace": ("mirrored_hall", 165, 0, 80, 0.0, (1.0, 0.96, 0.9)),
    "theatre": ("music_hall_01", 180, 0, 84, 0.0, (1.0, 0.92, 0.82)),
    "museum": ("hall_of_mammals", 265, -2, 84, -0.1, (0.95, 1.0, 0.95)),
    "factory": ("machine_shop_01", 150, -2, 80, 0.0, (1.0, 0.97, 0.92)),
    "workshop": ("carpentry_shop_01", 60, -2, 80, -0.1, (1.0, 0.97, 0.88)),
    "garage": ("autoshop_01", 200, -2, 80, -0.1, (0.96, 0.98, 1.0)),
    "school": ("newman_cafeteria", 262, -2, 84, 0.0, (1.0, 0.95, 0.84)),
    "airport": ("rostock_laage_airport", 180, -2, 80, 0.0, (0.98, 0.99, 1.0)),
    "train station": ("hamburg_hbf", 262, -2, 84, -0.1, (0.97, 0.98, 1.0)),
    "beach": ("spiaggia_di_mondello", 150, -2, 80, 0.0, (1.0, 0.98, 0.94)),
    "sea rocks": ("simons_town_rocks", 205, -4, 84, 0.0, (1.0, 0.97, 0.92)),
    "harbour": ("venice_dawn_1", 250, -3, 84, 0.0, (0.92, 0.94, 1.0)),
    "field": ("meadow_2", 200, -2, 82, 0.0, (1.0, 0.99, 0.94)),
    "mountains": ("alps_field", 185, -2, 80, 0.0, (1.0, 0.98, 0.95)),
    "snow": ("snowy_field", 190, -2, 80, 0.0, (0.95, 0.97, 1.0)),
    "jungle": ("rainforest_trail", 200, -2, 88, 0.0, (0.96, 1.0, 0.9)),
    "garden": ("symmetrical_garden_02", 180, -2, 82, 0.0, (1.0, 1.0, 0.96)),
    "farm": ("belfast_farmhouse", 95, -2, 80, 0.0, (1.0, 0.98, 0.9)),
    "desert road": ("goegap_road", 165, -2, 78, 0.0, (1.0, 0.96, 0.88)),
}
WIDE, HIGH = 1300, 2310  # a bit more than the picture, so the camera can move
SCALE = 1.25
SMOOTH = skia.SamplingOptions(skia.FilterMode.kLinear)


def photo(name: str) -> Path:
    path = Path(settings.DATA_DIR).resolve() / "places" / f"{name}.jpg"
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        partial = path.with_suffix(".part")
        with httpx.stream("GET", PHOTO.format(name=name), headers=AGENT, follow_redirects=True, timeout=180.0) as response:
            response.raise_for_status()
            with open(partial, "wb") as f:
                for chunk in response.iter_bytes():
                    f.write(chunk)
        partial.replace(path)
    return path


def _soften(a: np.ndarray, r: int = 3, k: float = 0.05) -> np.ndarray:
    """Flatten small grain but keep edges, which looks painted."""
    def blur(x: np.ndarray) -> np.ndarray:
        for axis in (0, 1):
            padded = np.pad(x, [(r + 1, r) if i == axis else (0, 0) for i in range(3)], "edge")
            total, n, d = np.cumsum(padded, axis, dtype=np.float32), x.shape[axis], 2 * r + 1
            x = (np.take(total, range(d, n + d), axis) - np.take(total, range(0, n), axis)) / d
        return x

    grey = a.mean(2, keepdims=True)
    mean = blur(grey)
    spread = np.maximum(blur(grey * grey) - mean * mean, 0)
    slope = (blur(grey * a) - mean * blur(a)) / (spread + k * k)
    return blur(slope) * grey + blur(blur(a) - slope * mean)


def look(panorama: np.ndarray, yaw: float, pitch: float, fov: float, dark: float = 0.0) -> skia.Image:
    """What a camera in the middle of the photo sees."""
    high, wide = panorama.shape[:2]
    focal = 960 / math.tan(math.radians(fov / 2))
    w, h = round(WIDE * SCALE), round(HIGH * SCALE)
    x, y = np.meshgrid(((np.arange(w) - w / 2 + 0.5) / SCALE).astype(np.float32), ((np.arange(h) - h / 2 + 0.5) / SCALE).astype(np.float32))
    p = math.radians(pitch)
    up, depth = y * math.cos(p) - focal * math.sin(p), y * math.sin(p) + focal * math.cos(p)
    u = ((np.arctan2(x, depth) + math.radians(yaw)) / (2 * math.pi) % 1) * wide - 0.5
    v = np.clip((np.arctan2(up, np.hypot(x, depth)) / math.pi + 0.5) * high - 0.5, 0, high - 2)
    u0, v0 = np.floor(u).astype(int), v.astype(int)
    fu, fv = (u - u0)[..., None].astype(np.float32), (v - v0)[..., None].astype(np.float32)
    u1, u0 = (u0 + 1) % wide, u0 % wide
    a = (panorama[v0, u0] * (1 - fu) + panorama[v0, u1] * fu) * (1 - fv) + (panorama[v0 + 1, u0] * (1 - fu) + panorama[v0 + 1, u1] * fu) * fv
    a = _soften((a / 255).astype(np.float32))
    grey = a.mean(2, keepdims=True)
    a = np.clip(grey + (a - grey) * 1.25, 0, 1)
    a = np.clip((a * a * (3 - 2 * a) * 0.45 + a * 0.55) * (1 - dark), 0, 1)
    pixels = (a * 255).astype(np.uint8)
    full = np.dstack([pixels, np.full(pixels.shape[:2], 255, np.uint8)]).copy(order="C")
    return native(skia.Image.fromarray(full, colorType=skia.kRGBA_8888_ColorType))


def prepare(places, folder: Path) -> Dict[str, str]:
    """Draw each place once and keep it as a file, so that every drawing process can use it."""
    files = {}
    for place in dict.fromkeys(places):
        name, yaw, pitch, fov, dark, _ = PLACES[place]
        panorama = skia.Image.open(str(photo(name))).toarray(colorType=skia.kRGBA_8888_ColorType)[..., :3]
        files[place] = str((folder / f"place{len(files)}.png").resolve())
        look(panorama, yaw, pitch, fov, dark).save(files[place], skia.kPNG)
    return files
