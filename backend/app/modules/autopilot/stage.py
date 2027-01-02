"""Puts paper people into real places and films them: poses, camera, comic effects, big words, music and sounds."""

import math
import os
import subprocess
import wave
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from functools import lru_cache
from multiprocessing import get_context
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np
import skia

from app.core.config import settings
from app.modules.autopilot import paper
from app.modules.autopilot.paper import INK, MOOD, Person, box, cloth, glow, hand, line, paint, poly, puppet, sh, smooth
from app.modules.autopilot.places import HIGH, PLACES, SMOOTH, WIDE, prepare

WIDTH, HEIGHT, FPS, RATE = 1080, 1920, 30, 24000
OUT = (1440, 2560)
YELLOW, WHITE = 0xFFFFD42E, 0xFFFFFFFF
TAIL = 0.7


@dataclass
class Role:
    who: str
    person: Person
    pose: str = "stand"
    mood: str = "calm"
    holds: str = ""


@dataclass
class Shot:
    line: str
    place: str
    shot: str = "wide"
    roles: List[Role] = field(default_factory=list)
    speaker: str = ""  # empty: the narrator
    thing: str = ""
    sign: str = ""
    effect: str = ""


# ---------------- small helpers ----------------

def ease(a: float, b: float, t: float) -> float:
    u = max(0.0, min(1.0, (t - a) / (b - a)))
    return u * u * (3 - 2 * u)


def spring(u: float, f: float = 13, d: float = 8) -> float:
    return 0.0 if u <= 0 else 1 - math.exp(-d * u) * math.cos(f * u)


def hop(u: float, high: float, seconds: float) -> float:
    v = u / seconds
    return 4 * high * v * (1 - v) if 0 < v < 1 else 0.0


def move(u: float, a, b, start: float = 0.1):
    """From one place to another with a little overshoot, like a paper puppet."""
    k = spring(u - start, 15, 10)
    return (a[0] + (b[0] - a[0]) * k, a[1] + (b[1] - a[1]) * k)


@lru_cache(maxsize=None)
def _font(emoji: bool = False) -> skia.Typeface:
    manager = skia.FontMgr()
    names = ("Noto Color Emoji", "Segoe UI Emoji", "Apple Color Emoji") if emoji else ("Montserrat", "Arial Black", "Liberation Sans", "DejaVu Sans")
    for name in names:
        for family in (name, name.replace(" Black", "")):
            face = manager.matchFamilyStyle(family, skia.FontStyle(900, 5, skia.FontStyle.kUpright_Slant))
            # Some systems answer an unknown name with their ordinary thin font
            if face and face.getFamilyName().split()[0] == name.split()[0] and (emoji or face.fontStyle().weight() >= 700):
                return face
    return skia.Typeface()


def text(c, words: str, x: float, y: float, size: float, color: int, edge: float = 0.2) -> None:
    font = skia.Font(_font(), size)
    font.setSubpixel(True)
    left = x - font.measureText(words) / 2
    c.drawString(words, left, y + size * 0.06, font, paint(INK, size * edge))
    c.drawString(words, left, y, font, paint(INK, size * edge))
    c.drawString(words, left, y, font, paint(color))


@lru_cache(maxsize=64)
def _sticker(emoji: str) -> skia.Image:
    """An emoji cut out of paper: a dark edge all around it."""
    size = 400
    surface = skia.Surface(size, size)
    c = surface.getCanvas()
    c.clear(0)
    font = skia.Font(_font(True), 109 if "Noto" in _font(True).getFamilyName() else 250)
    blob = skia.Rect()
    font.measureText(emoji, bounds=blob)
    k = min(300 / max(1, blob.width()), 300 / max(1, blob.height()))
    c.translate(size / 2, size / 2)
    c.scale(k, k)
    c.translate(-blob.centerX(), -blob.centerY())
    c.drawString(emoji, 0, 0, font, skia.Paint(AntiAlias=True))
    plain = surface.makeImageSnapshot()
    c = surface.getCanvas()
    c.resetMatrix()
    c.clear(0)
    black = skia.ColorFilters.Blend(INK, skia.BlendMode.kSrcIn)
    for k in range(24):
        a = k * math.pi / 12
        c.drawImage(plain, 11 * math.cos(a), 11 * math.sin(a), SMOOTH, skia.Paint(ColorFilter=black))
    c.drawImage(plain, 0, 0)
    return surface.makeImageSnapshot()


def thing(c, emoji: str, x: float, y: float, size: float, turn: float = 0.0) -> None:
    c.save()
    c.translate(x, y)
    c.rotate(turn)
    c.drawImageRect(_sticker(emoji), skia.Rect.MakeXYWH(-size / 2, -size / 2, size, size), SMOOTH)
    c.restore()


_places: Dict[str, str] = {}


@lru_cache(maxsize=4)
def _photo(path: str) -> skia.Image:
    return paper.native(skia.Image.open(path))


@lru_cache(maxsize=4)
def _blurred(path: str, blur: int) -> skia.Image:
    image = _photo(path)
    small = skia.Surface(image.width() // 2, image.height() // 2)
    strength = blur * image.width() / WIDE / 2
    small.getCanvas().drawImageRect(
        image, skia.Rect.MakeWH(small.width(), small.height()), SMOOTH,
        skia.Paint(ImageFilter=skia.ImageFilters.Blur(strength, strength, skia.TileMode.kClamp)),
    )
    return small.makeImageSnapshot()


def scenery(c, place: str, zoom: float = 1.0, dx: float = 0.0, dy: float = 0.0, blur: int = 0) -> None:
    path = _places[place]
    image = _blurred(path, blur) if blur else _photo(path)
    w, h = WIDE * zoom, HIGH * zoom
    dx = max(-(w - WIDTH) / 2, min((w - WIDTH) / 2, dx))  # never show an empty edge
    dy = max(-(h - HEIGHT) / 2, min((h - HEIGHT) / 2, dy))
    c.drawImageRect(image, skia.Rect.MakeXYWH(540 - w / 2 + dx, 960 - h / 2 + dy, w, h), SMOOTH)


class Tint:
    """The light of the place falls on the people too."""

    def __init__(self, c, place: str):
        self.c = c
        r, g, b = PLACES[place][5]
        c.saveLayer(None, skia.Paint(ColorFilter=skia.ColorFilters.Matrix(
            [r, 0, 0, 0, 0, 0, g, 0, 0, 0, 0, 0, b, 0, 0, 0, 0, 0, 1, 0]
        )))

    def __enter__(self):
        return self.c

    def __exit__(self, *_):
        self.c.restore()


class Camera:
    def __init__(self, c, zoom: float, x: float = 540, y: float = 960, shake: float = 0, t: float = 0):
        self.c = c
        c.save()
        c.translate(540 + shake * math.sin(t * 73), 960 + shake * math.cos(t * 61))
        c.scale(zoom, zoom)
        c.translate(-x, -y)

    def __enter__(self):
        return self.c

    def __exit__(self, *_):
        self.c.restore()


# ---------------- acting ----------------

L, R = (-120, -330), (120, -330)
FISTS, OPEN = ("fist", "fist"), ("open", "open")


def act(role: Role, u: float, talk: float, holding: bool) -> dict:
    """What the body does `u` seconds into the shot."""
    w = math.sin
    pose = role.pose
    a: dict = {"hands": (L, R), "shapes": FISTS}
    if pose == "talk":
        a = {"hands": (L, move(u, R, (190 + 14 * w(u * 5), -470 + 26 * w(u * 6.3)))), "shapes": ("fist", "open")}
    elif pose == "point":
        a = {"hands": (L, move(u, R, (250, -540))), "shapes": ("fist", "point"), "lean": 4 * ease(0.1, 0.3, u)}
    elif pose == "wave":
        a = {"hands": (L, move(u, R, (205 + 34 * w(u * 11), -720))), "shapes": ("fist", "open"), "lean": 3 * w(u * 5)}
    elif pose == "cheer":
        a = {"hands": (move(u, L, (-200, -740)), move(u, R, (200, -740))), "shapes": OPEN, "air": hop((u - 0.12) % 0.5, 46, 0.34) if u > 0.12 else 0}
    elif pose == "panic":
        a = {"hands": (move(u, L, (-165 + 8 * w(u * 31), -690)), move(u, R, (165 + 8 * w(u * 29), -690))), "shapes": OPEN, "lean": 3 * w(u * 24), "air": hop(u - 0.05, 60, 0.34)}
    elif pose == "shrug":
        a = {"hands": (move(u, L, (-215, -470)), move(u, R, (215, -470))), "shapes": OPEN, "nod": 6 * ease(0.1, 0.4, u)}
    elif pose == "think":
        a = {"hands": (L, move(u, R, (70, -575))), "shapes": ("fist", "fist"), "nod": -5, "look": (0.5, -0.7)}
    elif pose == "hold":
        a = {"hands": (L, move(u, R, (215, -520 + 8 * w(u * 4)))), "shapes": ("fist", "hold"), "lean": 2 * w(u * 3)}
    elif pose == "sneak":
        a = {"hands": ((-90, -470), (150, -480)), "shapes": OPEN, "lean": 9, "step": u * 5, "look": (0.9 * w(u * 3), 0)}
    elif pose in ("walk", "run"):
        speed = 9 if pose == "walk" else 15
        swing = 70 if pose == "walk" else 110
        a = {
            "hands": ((-90 + swing * w(u * speed), -380), (90 - swing * w(u * speed), -380)), "shapes": FISTS,
            "step": u * speed, "lean": (3 if pose == "walk" else 10) + 2 * w(u * speed), "air": abs(w(u * speed)) * (8 if pose == "walk" else 24),
        }
    elif pose == "fall":
        v = max(0.0, (u - 0.25) / 0.4)
        after = u - 0.65
        a = {"hands": ((-210, -560), (210, -560)), "shapes": OPEN, "fallen": 86 * min(1, v**3) - (6 * math.exp(-6 * after) * abs(w(13 * after)) if after > 0 else 0)}
    if holding and pose not in ("hold", "point", "talk", "cheer", "walk", "run"):
        a["hands"], a["shapes"] = (a["hands"][0], move(u, R, (200, -500))), (a["shapes"][0], "hold")
    if talk > 0.02:
        a["nod"] = a.get("nod", 0) + 5 * talk
    a["sq"] = (1 + 0.010 * w(u * 3.1)) * (1 + 0.03 * talk)
    return a


def person(c, role: Role, x: float, y: float, k: float, u: float, talk: float, flip: bool, turn: float, seed: int) -> None:
    a = act(role, u, talk, bool(role.holds))
    look, fallen = a.pop("look", (0.0, 0.0)), a.pop("fallen", 0.0)
    hold = None
    if role.holds:
        hold = (1, lambda c: thing(c, role.holds, 14, -92, 290, -8 + 5 * math.sin(u * 4)), False)
    c.save()
    if fallen:
        c.translate(x, y)
        c.translate(470 * ease(0.25, 0.65, u) * (1 if not flip else -1), 0)
        c.rotate(-fallen if not flip else fallen)
        c.translate(-x, -y)
    puppet(c, role.person, x, y, k, u + seed, role.mood, talk=talk, look=look, turn=turn, flip=flip, seed=seed, hold=hold,
           shadow=0.55 * max(0.0, 1 - fallen / 40), **a)
    c.restore()


# ---------------- effects ----------------

def zap(c, x: float, y: float, u: float, r: float = 300) -> None:
    if 0 < u < 0.4:
        for k in range(14):
            a = k * math.pi / 7 + 0.2
            near = r + 260 * (1 - math.exp(-9 * u))
            far, w = near + 90 * (1 - u / 0.4), 22 * (1 - u / 0.4) + 1
            ends = [(x + near * math.cos(a), y + near * math.sin(a)), (x + far * math.cos(a), y + far * math.sin(a))]
            line(c, ends, w + 9)
            line(c, ends, w, 0xFFFFF2B0)


def rays(c, u: float, alpha: float = 0.24, color: int = WHITE) -> None:
    for k in range(30):
        a = k * math.pi / 15 + 0.05 * math.sin(math.floor(u * 13) * 3.1 + k * 2)
        r = 900 + 70 * ((k * 7) % 5) / 5
        c.drawPath(poly([
            (540 + r * 0.72 * math.cos(a), 960 + r * math.sin(a)), (540 + 2300 * math.cos(a - 0.04), 960 + 2300 * math.sin(a - 0.04)),
            (540 + 2300 * math.cos(a + 0.04), 960 + 2300 * math.sin(a + 0.04)),
        ]), paint(color, 0, alpha))


def sparkle(c, x: float, y: float, t: float, n: int = 14, r: float = 420) -> None:
    for k in range(n):
        q, s = r * (0.5 + 0.5 * ((k * 0.618) % 1)), max(0.0, math.sin(t * 5 + k * 1.9)) * 30
        px, py, d = x + q * math.cos(k * 2.4), y + q * 1.3 * math.sin(k * 2.4), s * 0.22
        c.drawPath(poly([(px, py - s), (px + d, py - d), (px + s, py), (px + d, py + d), (px, py + s), (px - d, py + d), (px - s, py), (px - d, py - d)]), paint(WHITE, 0, 0.95))


def confetti(c, u: float) -> None:
    for k in range(60):
        x, y = (k * 197) % 1080 + 40 * math.sin(u * 3 + k), -100 + ((k * 331) % 1500) * 0.6 + 620 * u
        c.save()
        c.translate(x, y)
        c.rotate(u * 300 * (1 if k % 2 else -1) + k * 40)
        c.scale(1, math.cos(u * 8 + k))
        c.drawRect(skia.Rect.MakeXYWH(-15, -9, 30, 18), paint((0xFFFFD84D, 0xFFFF5A7A, 0xFF4DA3FF, 0xFF5FE0A0, 0xFFB98BFF)[k % 5]))
        c.restore()


def rain_of(c, emoji: str, u: float) -> None:
    for k in range(13):
        fall = ((u * 0.55 + k * 0.077) % 1) * 2300 - 200
        thing(c, emoji, (k * 271) % 1040 + 20 + 30 * math.sin(u * 2 + k), fall, 120 + (k % 3) * 30, 60 * math.sin(u * 2 + k))


def police_lights(c, u: float) -> None:
    left = math.floor(u * 5) % 2
    c.drawImageRect(glow(0xFF2D5BFF if left else 0xFFFF2A2A), skia.Rect.MakeXYWH(-700 if left else 480, 100, 1300, 1300), SMOOTH, skia.Paint(Alphaf=0.6))


EFFECTS = ("zap", "rays", "sparkle", "confetti", "flash", "shake", "falling things", "police lights", "fire", "question")


def over(c, s: Shot, u: float, x: float, y: float) -> None:
    """Effects on top of the picture. x, y: the face that matters."""
    if s.effect == "zap":
        zap(c, x, y, u - 0.1)
        rays(c, u, 0.16)
    elif s.effect == "rays":
        rays(c, u, 0.28, 0xFFFFE14D)
    elif s.effect == "sparkle":
        sparkle(c, 540, 900, u)
    elif s.effect == "confetti":
        confetti(c, u)
    elif s.effect == "flash" and u < 0.7:
        c.drawRect(skia.Rect.MakeWH(WIDTH, HEIGHT), paint(WHITE, 0, math.exp(-7 * u)))
    elif s.effect == "falling things":
        rain_of(c, s.thing or "💵", u)
    elif s.effect == "fire":
        for k in range(6):
            thing(c, "🔥", 90 + k * 180, 1780 + 26 * math.sin(u * 9 + k * 2), 330 + 40 * math.sin(u * 7 + k), 6 * math.sin(u * 8 + k))
    elif s.effect == "question":
        for k in range(3):
            q = spring(u - 0.15 - k * 0.18)
            if q > 0.02:
                c.save()
                c.translate(x + (-330, 320, 30)[k], y + (-120, -190, -400)[k])
                c.rotate((-14, 12, 4)[k] + 4 * math.sin(u * 5 + k))
                c.scale(q, q)
                text(c, "?", 0, 60, 190, YELLOW)
                c.restore()


def plate(c, words: str, y: float, u: float) -> None:
    """A golden sign that hangs above everything."""
    font = skia.Font(_font(), 92)
    wide = font.measureText(words)
    k = min(1.7, 860 / (wide + 90)) * spring(u + 0.12)
    w = wide + 90
    c.save()
    c.translate(540, y)
    c.scale(k, k)
    c.rotate(1.2 * math.sin(u * 2))
    shade = skia.Paint(AntiAlias=True, Color=0xFF000000, Alphaf=0.45, MaskFilter=skia.MaskFilter.MakeBlur(skia.kNormal_BlurStyle, 16))
    c.drawPath(box(-w / 2 + 10, -62, w, 140, 14), shade)
    cloth(c, box(-w / 2, -70, w, 140, 14), 0xFFD9A93F, "leather", w=10)
    c.drawPath(box(-w / 2 + 14, -56, w - 28, 112, 8), paint(sh(0xFFD9A93F, 0.45), 5))
    c.drawString(words, -wide / 2 + 3, 36, font, paint(sh(0xFFD9A93F, 0.6)))
    c.drawString(words, -wide / 2, 33, font, paint(0xFF3A2208))
    c.restore()


# ---------------- pictures ----------------

GROUND = 1660
SPOTS = {1: ((540, 1.06, False, 0.3),), 2: ((305, 1.0, False, 0.55), (775, 1.0, True, 0.55)), 3: ((190, 0.74, False, 0.5), (540, 0.74, False, 0.05), (890, 0.74, True, 0.5))}


def company(c, s: Shot, u: float, loud: Dict[str, float]) -> None:
    for i, (role, (x, k, flip, turn)) in enumerate(zip(s.roles, SPOTS[len(s.roles)])):
        if role.pose in ("walk", "run") and len(s.roles) == 1:
            x = -160 + 700 * ease(0, 0.9 if role.pose == "walk" else 0.6, u) if s.shot == "wide" else x
        person(c, role, x, GROUND + 20 * (i % 2), k, u, loud.get(role.who, 0.0), flip, turn, i * 3 + 1)


def _star(s: Shot) -> int:
    """Who the camera looks at."""
    names = [r.who for r in s.roles]
    return names.index(s.speaker) if s.speaker in names else 0


def draw(c, s: Shot, u: float, length: float, loud: Dict[str, float]) -> None:
    if length > 2.3 and u > length * 0.52 and s.shot in ("wide", "thing", "card"):  # nothing stays the same for long
        k = 1.28 + 0.06 * (u - length * 0.52)
        c.save()
        c.translate(540, 900)
        c.scale(k, k)
        c.translate(-540, -900)
        _draw(c, s, u, loud)
        c.restore()
    else:
        _draw(c, s, u, loud)


def _draw(c, s: Shot, u: float, loud: Dict[str, float]) -> None:
    shake = 14 * math.exp(-5 * u) if s.effect in ("shake", "zap") else 0
    face = (540.0, 820.0)
    sign_y = 250
    if s.shot == "thing" and s.thing:
        scenery(c, s.place, 1.2 + 0.03 * u, 0, 0, 7)
        rays(c, u, 0.22, 0xFFFFE9A0)
        k = spring(u + 0.05) * (1 + 0.03 * u)
        c.drawImageRect(glow(0xFF000008), skia.Rect.MakeXYWH(140, 1180, 800, 180), SMOOTH, skia.Paint(Alphaf=0.45))
        thing(c, s.thing, 540, 860 + 14 * math.sin(u * 3), 820 * k, 5 * math.sin(u * 2.2))
    elif s.shot == "card" and s.sign:
        scenery(c, s.place, 1.1 + 0.05 * u, 0, 0, 3)
        c.drawRect(skia.Rect.MakeWH(WIDTH, HEIGHT), paint(0xFF0B0820, 0, 0.35))
        sign_y = 860
    elif s.shot == "screen":
        _screen(c, s, u, loud)
    elif s.shot == "camera":
        c.saveLayer(None, skia.Paint(ColorFilter=skia.ColorFilters.Matrix([0.30, 0.45, 0.15, 0, 0, 0.33, 0.52, 0.17, 0, 0.01, 0.28, 0.44, 0.15, 0, 0, 0, 0, 0, 1, 0])))
        scenery(c, s.place, 1.06)
        with Camera(c, 1.02):
            company(c, s, u, loud)
        c.restore()
        _security(c, u)
    elif s.shot == "close" and s.roles:
        i = _star(s)
        x, k, _, _ = SPOTS[len(s.roles)][i]
        zoom = 1.62 if len(s.roles) == 1 else 1.66 / k * 0.98
        zoom += 0.05 * u
        y = GROUND - 655 * k
        scenery(c, s.place, 1.28 + 0.03 * u, (540 - x) * 0.8, 40, 3)
        with Camera(c, zoom, x, y, shake, u), Tint(c, s.place):
            company(c, s, u, loud)
        face = (540.0, 960 - 120 * zoom)
        sign_y = 190
    else:
        scenery(c, s.place, 1.02 + 0.035 * u, 0, 0, 1 if len(s.roles) else 0)
        with Camera(c, 1.02 + 0.035 * u, 540, 1000 - 10 * u, shake, u), Tint(c, s.place):
            company(c, s, u, loud)
        if s.thing and s.effect != "falling things" and not any(r.holds for r in s.roles):
            k = spring(u - 0.25)
            if k > 0.02:
                thing(c, s.thing, 850 if len(s.roles) == 1 else 540, 560 + 12 * math.sin(u * 3), 380 * k, 6 * math.sin(u * 2.5))
    if s.effect == "police lights":
        police_lights(c, u)
    over(c, s, u, *face)
    if s.sign and s.shot == "card":
        plate(c, s.sign, sign_y, u)


def _security(c, u: float) -> None:
    c.drawRect(skia.Rect.MakeWH(WIDTH, HEIGHT), paint(0xFF0A2016, 0, 0.18))
    for k in range(215):
        c.drawRect(skia.Rect.MakeXYWH(0, k * 9 + (u * 40) % 9, WIDTH, 3), paint(0xFF000000, 0, 0.2))
    for a, b in ((1, 1), (-1, 1), (1, -1), (-1, -1)):
        x, y = (70 if a > 0 else WIDTH - 70), (330 if b > 0 else HEIGHT - 330)
        line(c, [(x, y + b * 110), (x, y)], 9, WHITE)
        line(c, [(x, y), (x + a * 110, y)], 9, WHITE)
    if u % 1 < 0.6:
        c.drawCircle(122, 404, 19, paint(0xFFFF3B30))
    text(c, "CAM 1", 820, 424, 56, WHITE, 0.1)
    text(c, "REC", 230, 424, 56, WHITE, 0.1)


def _screen(c, s: Shot, u: float, loud: Dict[str, float]) -> None:
    """The news on an old television."""
    scenery(c, "living room" if "living room" in _places else s.place, 1.25, 0, -40, 6)
    k = spring(u + 0.06)
    c.save()
    c.translate(540, 900 + 8 * math.sin(u * 2))
    c.scale(k, k)
    for side in (-1, 1):
        line(c, [(0, -430), (side * 150, -600)], 14)
    cloth(c, box(-470, -430, 940, 830, 46), 0xFF6E4327, "leather", lambda c: [line(c, [(-470, -400 + j * 38), (470, -394 + j * 38)], 4, 0xFF43240F, 0.5) for j in range(22)], w=14)
    glass = box(-400, -370, 800, 620, 50)
    c.drawPath(glass, paint(INK, 18))
    c.save()
    c.clipPath(glass, True)
    c.save()
    c.translate(-432, -860)
    c.scale(0.8, 0.8)
    scenery(c, s.place, 1.0)
    company(c, s, u, loud)
    c.restore()
    c.drawRect(skia.Rect.MakeXYWH(-400, 130, 800, 120), paint(0xFFC5202E))
    words = s.sign or "BREAKING NEWS"
    size = min(74.0, 74 * 740 / skia.Font(_font(), 74).measureText(words))
    text(c, words, 0, 215, size, WHITE, 0.03)
    for j in range(78):
        c.drawRect(skia.Rect.MakeXYWH(-400, -370 + j * 8, 800, 2), paint(0xFF000000, 0, 0.22))
    c.drawPath(poly([(-380, -370), (-180, -370), (-330, 250), (-400, 250), (-400, -300)]), paint(WHITE, 0, 0.10))
    c.restore()
    c.restore()


# ---------------- words on the screen ----------------

def groups(words: str) -> List[str]:
    """One to three short words at a time; words in capitals stand alone."""
    out: List[str] = []
    loud = [False]
    for word in words.split():
        bare = word.strip(".,!?'\"")
        big = bare.isupper() and len(bare) > 2
        if out and len(out[-1]) + len(word) < 10 and big == loud[-1] and out[-1][-1] not in ".!?":
            out[-1] += " " + word
        else:
            out.append(word)
            loud.append(big)
    return out


def caption(c, words: str, u: float, length: float) -> None:
    parts = groups(words)
    total, at = sum(len(p) + 1 for p in parts), 0.0
    for part in parts:
        end = at + (len(part) + 1) / total * length
        if at <= u < end or (part is parts[-1] and end <= u < end + 0.15):
            big = any(w.strip(".,!?'\"").isupper() and len(w.strip(".,!?'\"")) > 2 for w in part.split())
            shown = part.upper()
            # The words jump in a little too big, and even then must stay inside the picture
            size = min(150.0, 150 * 790 / skia.Font(_font(), 150).measureText(shown))
            c.save()
            c.translate(540, 1530)
            k = spring(u - at + 0.06, 17, 15)
            c.scale(k, k)
            c.rotate(-2.5 if big else 0)
            text(c, shown, 0, 0, size, YELLOW if big else WHITE, 0.24)
            c.restore()
        at = end


@lru_cache(maxsize=1)
def _edge() -> skia.Image:
    s = skia.Surface(270, 480)
    s.getCanvas().drawPaint(skia.Paint(Shader=skia.GradientShader.MakeRadial((135, 240), 310, [0, 0, 0x99000000], [0, 0.6, 1])))
    return s.makeImageSnapshot()


def frame(c, s: Shot, u: float, length: float, spoken: float, loud: Dict[str, float]) -> None:
    punch = 1 + 0.06 * math.exp(-15 * u)
    c.save()
    c.translate(540, 960)
    c.scale(punch, punch)
    c.translate(-540, -960)
    draw(c, s, u, length, loud)
    c.restore()
    if s.sign and s.shot not in ("screen", "card"):  # never cut off by the camera
        plate(c, s.sign, 190 if s.shot == "close" else 230, u)
    c.drawImageRect(_edge(), skia.Rect.MakeWH(WIDTH, HEIGHT), SMOOTH)
    caption(c, s.line, u - LEAD, spoken)


# ---------------- sound ----------------

LEAD, GAP = 0.08, 0.17


def _level(voice: np.ndarray, u: float) -> float:
    i = int(u * RATE)
    if i < 0 or i >= len(voice):
        return 0.0
    return min(1.0, float(np.sqrt(np.mean(voice[max(0, i - 450) : i + 450] ** 2))) * 4.4)


TUNES = {
    "funny": (0.27, (110, 0, 165, 131, 0, 110, 98, 0, 87, 0, 131, 110, 0, 98, 123, 0)),
    "sneaky": (0.30, (98, 0, 0, 117, 0, 98, 0, 92, 98, 0, 0, 139, 0, 131, 117, 0)),
    "epic": (0.25, (98, 98, 147, 0, 117, 117, 175, 0, 87, 87, 131, 0, 110, 110, 165, 0)),
}


def mix(shots: Sequence[Shot], starts: Sequence[float], total: float, voices: Sequence[np.ndarray], mood: str, path: Path) -> None:
    out = np.zeros(int(total * RATE) + 1)
    noise = np.random.default_rng(3)
    pi = np.pi

    def span(d: float) -> np.ndarray:
        return np.arange(int(d * RATE)) / RATE

    def put(x: np.ndarray, at: float, volume: float = 1.0) -> None:
        i = int(max(0, at) * RATE)
        x = x[: max(0, len(out) - i)]
        out[i : i + len(x)] += x * volume

    def pluck(f: float, at: float, volume: float, d: float = 0.3) -> None:
        a = span(d)
        put((np.sin(2 * pi * f * a) + 0.4 * np.sin(4 * pi * f * a) + 0.15 * np.sin(6 * pi * f * a)) * np.exp(-12 * a), at, volume)

    def hit(at: float, volume: float = 0.5) -> None:
        a = span(0.5)
        put(np.sin(2 * pi * (120 * a - 60 * a * a)) * np.exp(-8 * a) + 0.25 * noise.normal(size=len(a)) * np.exp(-35 * a), at, volume)

    def whoosh(at: float) -> None:
        a = span(0.35)
        put(np.convolve(noise.normal(size=len(a)), np.ones(9) / 9, "same") * np.sin(pi * a / 0.35) ** 2, at, 0.38)

    def tune(notes: Sequence[float], at: float, gap: float, volume: float = 0.11) -> None:
        for j, f in enumerate(notes):
            pluck(f, at + j * gap, volume, 0.6)

    before = ""
    for s, at, voice in zip(shots, starts, voices):
        put(voice, at + LEAD)
        if s.place != before:
            whoosh(at - 0.05)
        before = s.place
        if s.effect in ("zap", "shake"):
            hit(at)
        elif s.effect == "sparkle":
            tune((784, 988, 1175, 1568, 1976), at, 0.07, 0.07)
        elif s.effect == "confetti":
            tune((523, 659, 784, 1047), at, 0.09)
        elif s.effect == "flash":
            for d in (0, 0.08):
                a = span(0.1)
                put(noise.normal(size=len(a)) * np.exp(-60 * a), at + d, 0.25)
        elif s.effect == "police lights":
            a = span(1.6)
            put(np.sin(2 * pi * 700 * a - 90 * np.cos(2 * pi * 1.6 * a)) * np.minimum(1, (1.6 - a) * 3), at, 0.06)
        elif s.effect == "question":
            tune((392, 370), at + 0.15, 0.16)
        elif s.effect == "falling things":
            tune((1319, 1760), at, 0.08, 0.10)
        if s.shot in ("thing", "card"):
            tune((1047, 1568), at, 0.09, 0.10)
        elif s.shot == "screen":
            tune((523, 523, 784, 659), at, 0.12)
        elif s.shot == "camera":
            a = span(0.14)
            put(np.sin(2 * pi * 1100 * a) * np.sin(pi * a / 0.14), at, 0.11)
        if any(r.pose == "fall" for r in s.roles):
            hit(at + 0.62, 0.8)
    beat, notes = TUNES.get(mood, TUNES["funny"])
    for j in range(int((total - 0.8) / beat)):
        q, f = j * beat, notes[j % 16]
        if f:
            pluck(f, q, 0.09, 0.4)
            pluck(f * 4, q, 0.02, 0.2)
        a = span(0.05)
        put(noise.normal(size=len(a)) * np.exp(-90 * a), q, 0.02 if j % 2 else 0.009)
        if j % 4 == 0:
            a = span(0.16)
            put(np.sin(2 * pi * (95 * a - 120 * a * a)) * np.exp(-20 * a), q, 0.15)
    tune((392, 494, 587, 784), total - 1.0, 0.1)
    out = np.tanh(out * 1.1)
    out = out / max(0.1, np.abs(out).max()) * 0.93
    with wave.open(str(path), "wb") as f:
        f.setparams((1, 2, RATE, 0, "NONE", ""))
        f.writeframes((out * 32767).astype("<i2").tobytes())


# ---------------- filming ----------------

def _film(job: tuple) -> None:
    """Draw frames first..last. Runs in its own process."""
    encoder, shots, marks, voices, places, first, last, out = job
    _places.update(places)
    command = [
        encoder, "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "bgra", "-s", f"{OUT[0]}x{OUT[1]}", "-r", str(FPS), "-i", "-",
        "-threads", "2", "-vf", "scale=out_color_matrix=bt709", "-c:v", "libx264", "-preset", "fast", "-crf", "18", "-maxrate", "16M",
        "-bufsize", "32M", "-pix_fmt", "yuv420p", "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", out,
    ]
    surface = skia.Surface(*OUT)
    c = surface.getCanvas()
    c.scale(OUT[0] / WIDTH, OUT[0] / WIDTH)
    with subprocess.Popen(command, stdin=subprocess.PIPE) as encoding:
        i = 0
        for f in range(first, last):
            while f >= marks[i + 1]:
                i += 1
            s, u, voice = shots[i], (f - marks[i]) / FPS, voices[i]
            c.clear(0xFF000000)
            frame(c, s, u, (marks[i + 1] - marks[i]) / FPS, len(voice) / RATE, {s.speaker: _level(voice, u - LEAD)} if s.speaker else {})
            encoding.stdin.write(surface.toarray(colorType=skia.kBGRA_8888_ColorType).tobytes())
        encoding.stdin.close()
        if encoding.wait():
            raise RuntimeError("Saving the drawn frames failed.")


def timing(voices: Sequence[np.ndarray]) -> List[int]:
    """The frame on which each shot begins, and the end."""
    marks, now = [0], 0.0
    for i, voice in enumerate(voices):
        now += max(1.0, LEAD + len(voice) / RATE + GAP) + (TAIL if i == len(voices) - 1 else 0)
        marks.append(round(now * FPS))
    return marks


def film(folder: Path, shots: Sequence[Shot], voices: Sequence[np.ndarray], mood: str, destination: Path,
         places: Optional[Dict[str, str]] = None, workers: Optional[int] = None) -> float:
    encoder = settings.get_ffmpeg_executable()
    marks = timing(voices)
    wanted = [s.place for s in shots] + (["living room"] if any(s.shot == "screen" for s in shots) else [])
    places = places or prepare(wanted, folder)
    mix(shots, [m / FPS for m in marks], marks[-1] / FPS, voices, mood, folder / "sound.wav")
    workers = workers or max(1, min(8, os.cpu_count() or 2))
    edges = [marks[-1] * i // workers for i in range(workers + 1)]
    jobs = [
        (encoder, list(shots), marks, list(voices), places, edges[i], edges[i + 1], str((folder / f"part{i}.mp4").resolve()))
        for i in range(workers) if edges[i + 1] > edges[i]
    ]
    if len(jobs) == 1:
        _film(jobs[0])
    else:
        with ProcessPoolExecutor(max_workers=workers, mp_context=get_context("spawn")) as pool:
            list(pool.map(_film, jobs))
    (folder / "parts.txt").write_text("".join(f"file {Path(job[-1]).name}\n" for job in jobs))
    result = subprocess.run(
        [encoder, "-y", "-loglevel", "error", "-f", "concat", "-i", "parts.txt", "-i", "sound.wav", "-map", "0:v", "-map", "1:a",
         "-c:v", "copy", "-af", "loudnorm=I=-14:TP=-1.5:LRA=11,aformat=channel_layouts=stereo", "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
         "-t", f"{marks[-1] / FPS:.3f}", "-movflags", "+faststart", str(destination.resolve())],
        cwd=folder, capture_output=True, text=True, timeout=600, stdin=subprocess.DEVNULL,
    )
    if result.returncode:
        raise RuntimeError(f"Finishing the video failed: {result.stderr[-300:]}")
    return marks[-1] / FPS
