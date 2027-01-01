"""Cartoon characters and places, drawn from scratch. Nothing here comes from another video or picture."""

import math
import random
from dataclasses import dataclass, field, replace
from functools import lru_cache
from typing import List, Optional, Tuple

import skia

from app.modules.autopilot import motion

WIDTH, HEIGHT, FPS = 1080, 1920, 30
GROUND = 1610
INK = 0xFF2A1F3D
Point = Tuple[float, float]

SKINS = {"light": 0xFFFFD3B6, "tan": 0xFFE8AE84, "brown": 0xFFB87850, "dark": 0xFF7D4E36}
HAIRS = {"black": 0xFF2B2433, "brown": 0xFF6B4028, "blonde": 0xFFF2C14E, "red": 0xFFC9502C, "gray": 0xFFC9CCD6, "white": 0xFFF1F1F5}
COLORS = {
    "red": 0xFFE5484D, "blue": 0xFF3E7BFA, "green": 0xFF35A56B, "yellow": 0xFFFFC53D, "purple": 0xFF8E5BE8, "pink": 0xFFF277A8,
    "orange": 0xFFFF8A3D, "teal": 0xFF1FB5AD, "white": 0xFFF4F4F8, "black": 0xFF3A3648, "gray": 0xFF8A8FA3, "brown": 0xFF8A5A3C,
}
EYES = {"brown": 0xFF8A4B2A, "blue": 0xFF2F8FFF, "green": 0xFF2FB36B, "hazel": 0xFFC08A2E, "gray": 0xFF6F8199, "purple": 0xFF8E5BE8}
OUTFITS = ("tee", "hoodie", "suit", "cardigan", "dress", "stripes", "jacket")
HAIR_STYLES = ("short", "long", "bun", "curly", "spiky", "bald", "ponytail", "fluffy")
POSES = ("idle", "talk", "point", "cry", "angry", "shocked", "phone", "hold", "walk", "sit", "wave", "think", "cheer", "sad", "run")
EMOTIONS = ("neutral", "happy", "sad", "angry", "shocked", "scared", "smug", "crying")


@dataclass
class Look:
    skin: str = "light"
    hair: str = "brown"
    hair_style: str = "short"
    shirt: str = "blue"
    pants: str = "black"
    glasses: bool = False
    beard: bool = False
    suit: bool = False
    lashes: bool = False
    size: float = 1.0
    eyes: str = "brown"
    outfit: str = "tee"
    accent: str = "yellow"  # second colour of the outfit


@dataclass
class Actor:
    look: Look
    x: float  # 0 is the left edge, 1 the right edge
    pose: str = "idle"
    emotion: str = "neutral"
    left: bool = False  # facing left
    talking: bool = False
    prop: str = ""
    enters: str = ""  # "left" or "right" when walking in


@dataclass
class Scene:
    place: str
    actors: List[Actor] = field(default_factory=list)
    night: bool = False
    close: int = -1  # the actor to zoom in on
    weather: str = ""  # rain or snow
    car: str = ""  # "parked" or "broken"


# ---------------- Drawing tools ----------------

def paint(color: int, width: float = 0, alpha: float = 1.0) -> skia.Paint:
    p = skia.Paint(AntiAlias=True, Color=color)
    if width:
        p.setStyle(skia.Paint.kStroke_Style)
        p.setStrokeWidth(width)
        p.setStrokeCap(skia.Paint.kRound_Cap)
        p.setStrokeJoin(skia.Paint.kRound_Join)
    if alpha < 1:
        p.setAlphaf(alpha)
    return p


def shade(color: int, amount: float) -> int:
    """Darker below zero, lighter above."""
    parts = [(color >> s) & 255 for s in (16, 8, 0)]
    target = 255 if amount > 0 else 0
    r, g, b = (round(v + (target - v) * abs(amount)) for v in parts)
    return 0xFF000000 | r << 16 | g << 8 | b


def path(points: List[Point], close: bool = True) -> skia.Path:
    """A smooth line through the points."""
    p = skia.Path()
    n = len(points)
    if close:
        mids = [((points[i][0] + points[(i + 1) % n][0]) / 2, (points[i][1] + points[(i + 1) % n][1]) / 2) for i in range(n)]
        p.moveTo(*mids[-1])
        for i in range(n):
            p.quadTo(*points[i], *mids[i])
        p.close()
    else:
        p.moveTo(*points[0])
        for i in range(1, n - 1):
            end = points[i + 1] if i == n - 2 else ((points[i][0] + points[i + 1][0]) / 2, (points[i][1] + points[i + 1][1]) / 2)
            p.quadTo(*points[i], *end)
    return p


def shape(c: skia.Canvas, p: skia.Path, color: int, line: float = 7) -> None:
    c.drawPath(p, paint(color))
    if line:
        c.drawPath(p, paint(INK, line))


def box(c: skia.Canvas, x: float, y: float, w: float, h: float, color: int, r: float = 0, line: float = 0) -> None:
    rect = skia.RRect.MakeRectXY(skia.Rect.MakeXYWH(x, y, w, h), r, r)
    c.drawRRect(rect, paint(color))
    if line:
        c.drawRRect(rect, paint(INK, line))


def oval(c: skia.Canvas, x: float, y: float, rx: float, ry: float, color: int, line: float = 0) -> None:
    rect = skia.Rect.MakeLTRB(x - rx, y - ry, x + rx, y + ry)
    c.drawOval(rect, paint(color))
    if line:
        c.drawOval(rect, paint(INK, line))


# Gradients are slow to compute, so each one is drawn once, small, and stretched from then on
SMOOTH = skia.SamplingOptions(skia.FilterMode.kLinear)


@lru_cache(maxsize=256)
def _fade_image(top: int, bottom: int) -> skia.Image:
    surface = skia.Surface(4, 256)
    shader = skia.GradientShader.MakeLinear([(0, 0), (0, 256)], [top, bottom])
    surface.getCanvas().drawPaint(skia.Paint(Shader=shader))
    return surface.makeImageSnapshot()


@lru_cache(maxsize=64)
def _glow_image(color: int) -> skia.Image:
    surface = skia.Surface(256, 256)
    shader = skia.GradientShader.MakeRadial((128, 128), 128, [0xFF000000 | color & 0xFFFFFF, color & 0xFFFFFF])
    surface.getCanvas().drawPaint(skia.Paint(Shader=shader))
    return surface.makeImageSnapshot()


@lru_cache(maxsize=1)
def _edge_image() -> skia.Image:
    surface = skia.Surface(WIDTH // 4, HEIGHT // 4)
    shader = skia.GradientShader.MakeRadial(
        (WIDTH / 8, HEIGHT / 8), 1250 / 4, [0x00000000, 0x00000000, 0x77000000], [0, 0.62, 1]
    )
    surface.getCanvas().drawPaint(skia.Paint(Shader=shader))
    return surface.makeImageSnapshot()


def fill(c: skia.Canvas, top: int, bottom: int, y0: float = 0, y1: float = HEIGHT) -> None:
    c.drawImageRect(_fade_image(top, bottom), skia.Rect.MakeLTRB(-400, y0, WIDTH + 400, y1), SMOOTH)


def glow(c: skia.Canvas, x: float, y: float, r: float, color: int, alpha: float) -> None:
    c.drawImageRect(_glow_image(color), skia.Rect.MakeLTRB(x - r, y - r, x + r, y + r), SMOOTH, skia.Paint(Alphaf=alpha))


def limb(c: skia.Canvas, a: Point, b: Point, d: Point, width: float, color: int) -> None:
    """Two straight bones with a joint at b."""
    def part(u: Point, v: Point, k: float) -> Point:
        return u[0] + (v[0] - u[0]) * k, u[1] + (v[1] - u[1]) * k

    p = skia.Path()
    p.moveTo(*a)
    p.lineTo(*part(a, b, 0.7))
    p.quadTo(*b, *part(b, d, 0.3))
    p.lineTo(*d)
    c.drawPath(p, paint(INK, width + 13))
    c.drawPath(p, paint(color, width))


# ---------------- Characters ----------------

def _hands(pose: str, t: float) -> Tuple[Point, Point]:
    """Where the back and the front hand are, measured from the middle of the chest."""
    s = math.sin
    rest = ((-118, 200 + 4 * s(t * 2)), (118, 200 + 4 * s(t * 2 + 1)))
    return {
        "talk": ((-118, 195), (150 + 20 * s(t * 3.1) + 9 * s(t * 5.3 + 1), 50 + 30 * s(t * 3.7) + 10 * s(t * 6.1))),
        "point": ((-122, 185), (262 + 5 * s(t * 5), -30 + 9 * s(t * 4))),
        "cry": ((-52, -100 + 7 * s(t * 11)), (52, -100 + 7 * s(t * 11 + 1))),
        "angry": ((-150, 74 + 5 * s(t * 5)), (150, 50 + 32 * max(0, s(t * 7)) ** 2)),
        "shocked": ((-128, -75 + 3 * s(t * 17)), (128, -75 + 3 * s(t * 17 + 1))),
        "phone": ((-118, 195), (112, -118 + 3 * s(t * 3))),
        "hold": ((-60, 105 + 4 * s(t * 2)), (78, 105 + 4 * s(t * 2))),
        "wave": ((-118, 195), (178 + 38 * s(t * 8.5), -165 + 8 * abs(s(t * 8.5)))),
        "think": ((-40, 110), (50, -42 + 4 * s(t * 3))),
        "cheer": ((-232, -205 + 16 * s(t * 7.3)), (232, -205 + 16 * s(t * 7.3 + 0.4))),
        "sad": ((-92, 218), (92, 218)),
        "sit": ((-85, 165), (95, 165)),
    }.get(pose, rest)


def _hair_back(c: skia.Canvas, look: Look, sway: float) -> None:
    color = HAIRS[look.hair]
    if look.hair_style == "long":
        back = [(-136, -70), (-158, 60), (-176 + sway, 190), (-150 + sway, 300), (-96 + sway, 268), (96 + sway, 268),
                (150 + sway, 300), (176 + sway, 190), (158, 60), (136, -70), (80, -160), (-80, -160)]
        shape(c, path(back), shade(color, 0.05))
        for x in (-140, -118, 118, 140):  # strands
            c.drawPath(path([(x * 0.94, 40), (x * 1.02 + sway, 150), (x + sway, 245)], False), paint(shade(color, 0.3), 6, 0.6))
    elif look.hair_style == "ponytail":
        shape(c, path([(-95, -90), (-205, -70), (-225 + sway * 2, 70), (-190 + sway * 2, 165), (-150 + sway, 60), (-105, 0)]), shade(color, -0.12))
    elif look.hair_style == "bun":
        oval(c, 0, -178, 66, 60, shade(color, -0.08), 7)
    elif look.hair_style == "curly":
        for angle in range(-200, 21, 22):
            a = math.radians(angle)
            oval(c, 128 * math.cos(a), -28 + 128 * math.sin(a), 52, 52, shade(color, -0.1), 7)


def _hair_front(c: skia.Canvas, look: Look) -> None:
    color, style = HAIRS[look.hair], look.hair_style
    if style == "bald":
        for side in (-1, 1):
            shape(c, path([(side * 118, -48), (side * 140, -20), (side * 132, 30), (side * 112, 12)]), color, 6)
        return
    if style == "fluffy":  # an old man's hair: thin on top, wild at the sides
        for side in (-1, 1):
            for x, y, size in ((122, -6, 30), (142, -44, 36), (134, -88, 38), (104, -124, 36)):
                oval(c, side * x, y, size, size * 0.92, color, 6)
            for x, y, size in ((126, -28, 28), (132, -66, 30), (114, -106, 28)):
                oval(c, side * x, y, size, size * 0.9, color)
        for x, lean in ((-44, -26), (-4, 8), (38, 30)):
            lock = path([(x, -132), (x + lean * 0.4, -176), (x + lean, -198)], False)
            c.drawPath(lock, paint(INK, 20))
            c.drawPath(lock, paint(color, 9))
        return
    if style == "spiky":
        p = skia.Path()
        p.moveTo(-136, -12)
        for x, y in ((-162, -110), (-98, -98), (-92, -190), (-28, -128), (18, -212), (52, -128), (122, -178), (112, -96), (166, -92), (136, -12)):
            p.lineTo(x, y)
        p.quadTo(70, -78, -10, -66)
        p.quadTo(-90, -60, -136, -12)
        p.close()
        shape(c, p, color, 8)
        for a, b, d in (((-104, -70), (-96, -112), (-84, -150)), ((4, -96), (14, -140), (20, -176)), ((88, -92), (98, -124), (112, -150))):
            c.drawPath(path([a, b, d], False), paint(shade(color, 0.34), 11, 0.85))
    elif style == "curly":
        for x, y in ((-96, -92), (-50, -122), (2, -130), (54, -120), (98, -88), (-22, -92), (34, -90)):
            oval(c, x, y, 44, 42, color, 6)
        for x, y in ((-60, -98), (0, -106), (58, -96)):
            oval(c, x, y, 40, 34, color)
    else:
        shape(c, path([(-138, 10), (-148, -70), (-100, -158), (0, -178), (100, -158), (148, -70), (138, 10), (112, -56), (60, -78), (-30, -62), (-96, -40)]), color)
        c.drawPath(path([(-70, -130), (-10, -148), (50, -140)], False), paint(shade(color, 0.28), 10, 0.7))


def _face(c: skia.Canvas, look: Look, emotion: str, t: float, mouth: float, seed: int) -> None:
    blink = (t + seed * 1.37) % 3.4 < 0.13 and emotion not in ("shocked", "scared")
    wide = {"shocked": 1.28, "scared": 1.2, "angry": 0.86, "smug": 0.66, "sad": 0.92, "crying": 0.7}.get(emotion, 1.0)
    look_x = 7 + 4 * math.sin(t * 0.9 + seed)
    for side in (-1, 1):
        x = 12 + side * 54
        if blink or emotion == "happy" and not mouth and (t + seed) % 2.6 < 0.5:
            c.drawPath(path([(x - 33, 6), (x, -24 if emotion == "happy" else 18), (x + 33, 6)], False), paint(INK, 10))
        else:
            tall = 46 * wide
            oval(c, x, -4, 37, tall, 0xFFFFFFFF, 7)
            small = 0.66 if emotion in ("shocked", "scared") else 1.0
            px, py, size = x + look_x * 0.9, 2, 25 * small
            c.save()
            eye = skia.Path()
            eye.addOval(skia.Rect.MakeLTRB(x - 34, -4 - tall + 3, x + 34, -4 + tall - 3))
            c.clipPath(eye, True)
            oval(c, px, py, size, size * 1.12, EYES[look.eyes], 5)
            oval(c, px, py + size * 0.42, size * 0.72, size * 0.5, shade(EYES[look.eyes], 0.42))
            oval(c, px, py, size * 0.55, size * 0.62, INK)
            oval(c, px + size * 0.36, py - size * 0.44, size * 0.34, size * 0.38, 0xFFFFFFFF)
            oval(c, px - size * 0.42, py + size * 0.42, size * 0.17, size * 0.18, 0xFFFFFFFF)
            c.drawRect(skia.Rect.MakeLTRB(x - 40, -4 - tall, x + 40, -4 - tall + 14), paint(0xFF9FA6C9, 0, 0.35))
            if emotion == "crying":
                oval(c, x, -4 + tall, 34, 15, 0xFF9ADCFF)
            c.restore()
            if wide < 0.9 and emotion != "crying":  # a heavy eyelid
                c.save()
                c.clipRect(skia.Rect.MakeLTRB(x - 48, -70, x + 48, -4 - tall * 0.42))
                oval(c, x, -4, 39, tall + 3, shade(SKINS[look.skin], -0.07), 7)
                c.restore()
        if look.lashes:
            for dx, dy, far in ((24, -34, 20), (34, -18, 20)):
                c.drawLine(x + side * dx, dy * wide, x + side * (dx + far), (dy - 15) * wide, paint(INK, 8))
        inner, outer = {
            "angry": (22, -14), "sad": (-20, 10), "crying": (-22, 12), "shocked": (-22, -22), "scared": (-24, 0),
            "smug": (4, -16) if side > 0 else (4, 2), "happy": (-8, -4),
        }.get(emotion, (0, 0))
        y = -70
        c.drawPath(path([(x - side * 28, y + inner), (x, y - 7 + (inner + outer) / 2), (x + side * 30, y + outer)], False), paint(shade(HAIRS[look.hair], -0.25), 16))
    c.drawPath(path([(16, 36), (30, 48), (14, 52)], False), paint(shade(SKINS[look.skin], -0.34), 8))
    if emotion in ("happy", "crying", "sad", "smug"):
        for x in (-62, 88):
            oval(c, x - (2 if x < 0 else -4), 56, 27, 15, 0x66FF5A6E)
    if look.beard:
        color, dark = HAIRS[look.hair], shade(HAIRS[look.hair], -0.16)
        # Curls along the jaw, longest at the chin, so it cannot be mistaken for a mask
        curls = ((-116, 44, 30), (-104, 86, 34), (-76, 124, 38), (-36, 152, 42), (14, 166, 46), (64, 150, 42), (100, 118, 36), (118, 78, 32), (122, 40, 27))
        for x, y, size in curls:
            oval(c, x, y, size, size, color, 7)
        c.drawPath(path([(-112, 46), (-94, 104), (-40, 150), (14, 160), (66, 148), (106, 102), (118, 44), (84, 92), (14, 122), (-60, 96)]), paint(color))
        for x, y, bend in ((-70, 112, -14), (-26, 140, -8), (16, 150, 0), (56, 138, 8), (92, 106, 14)):
            c.drawPath(path([(x, y - 14), (x + bend, y + 4), (x + bend * 0.6, y + 22)], False), paint(dark, 6))
    cx, cy = 14, 86
    if mouth > 0.08:
        w, h = 40 + 12 * mouth, 8 + 40 * mouth
        mouth_shape = path([(cx - w, cy - 4), (cx - w * 0.5, cy - 10), (cx + w * 0.5, cy - 10), (cx + w, cy - 4), (cx + w * 0.7, cy + h), (cx - w * 0.7, cy + h)])
        c.drawPath(mouth_shape, paint(0xFF6B1F34))
        c.save()
        c.clipPath(mouth_shape, True)
        oval(c, cx, cy + h + 4, w * 0.7, 16, 0xFFF0788C)
        box(c, cx - w, cy - 14, 2 * w, 13, 0xFFFFFFFF)
        c.restore()
        c.drawPath(mouth_shape, paint(INK, 7))
    elif emotion == "shocked":
        oval(c, cx, cy + 16, 27, 36, 0xFF6B1F34, 7)
        oval(c, cx, cy + 38, 17, 10, 0xFFF0788C)
    elif emotion == "happy":
        smile = path([(cx - 60, cy - 16), (cx, cy - 4), (cx + 60, cy - 16), (cx + 36, cy + 40), (cx - 36, cy + 40)])
        shape(c, smile, 0xFFFFFFFF, 7)
    else:
        bend = {"sad": -18, "crying": -24, "angry": -14, "scared": -10, "smug": 18}.get(emotion, 7)
        tilt = -12 if emotion == "smug" else 0
        c.drawPath(path([(cx - 36, cy + 4 - bend / 2), (cx, cy + 4 + bend), (cx + 38, cy + 4 - bend / 2 + tilt)], False), paint(INK, 8))
    if look.beard:
        for side in (-1, 1):
            shape(c, path([(cx, cy - 32), (cx + side * 34, cy - 36), (cx + side * 66, cy - 8), (cx + side * 30, cy - 12), (cx, cy - 16)]), HAIRS[look.hair], 6)
    if emotion == "crying":
        for side in (-1, 1):
            for k in range(2):
                fall = (t * 1.5 + k * 0.5 + side * 0.2) % 1
                oval(c, 12 + side * 62, 30 + fall * 130, 9, 15, 0xFF6CC7FF, 4)
    if emotion == "scared" or emotion == "shocked":
        fall = (t * 0.8) % 1
        oval(c, 118, -60 + fall * 60, 10, 17, 0xFF8AD4FF, 4)
    if emotion == "angry":
        k = 1 + 0.15 * math.sin(t * 12)
        for a in range(0, 360, 90):
            r = math.radians(a + 45)
            c.drawLine(168 + 12 * k * math.cos(r), -150 + 12 * k * math.sin(r), 168 + 30 * k * math.cos(r), -150 + 30 * k * math.sin(r), paint(0xFFE5484D, 11))
    if look.glasses:
        for side in (-1, 1):
            c.drawCircle(12 + side * 56, 0, 52, paint(0x28CFE8FF))
            c.drawCircle(12 + side * 56, 0, 52, paint(INK, 8))
            c.drawLine(12 + side * 56 - 26, -26, 12 + side * 56 - 8, -38, paint(0xFFFFFFFF, 7, 0.85))
        c.drawLine(7, -4, 17, -4, paint(INK, 8))


def _prop(c: skia.Canvas, name: str, x: float, y: float, t: float) -> None:
    c.save()
    c.translate(x, y)
    if name == "phone":
        c.rotate(-12)
        box(c, -24, -48, 48, 92, 0xFF2D3042, 10, 6)
        box(c, -17, -38, 34, 66, 0xFF7FD4FF, 4)
    elif name == "letter":
        c.rotate(-5 + 2 * math.sin(t * 4))
        box(c, -70, -50, 140, 100, 0xFFFFF8E7, 4, 6)
        for i in range(4):
            c.drawLine(-50, -26 + i * 18, 50 - i * 9, -26 + i * 18, paint(0xFF9AA0B5, 5))
    elif name == "box":
        box(c, -115, -65, 230, 150, 0xFFC98F55, 6, 7)
        box(c, -115, -65, 230, 34, 0xFFDDA768, 6, 7)
        shape(c, path([(-60, -65), (-75, -130), (-35, -135), (-25, -65)]), 0xFF35A56B, 6)
        box(c, 20, -118, 62, 54, 0xFFFFFFFF, 4, 6)
    elif name == "money":
        for i in range(3):
            c.save()
            c.rotate(-16 + i * 16)
            box(c, -58, -74, 116, 62, 0xFF58B368, 6, 6)
            oval(c, 0, -43, 17, 17, 0xFFBDE8B5, 4)
            c.restore()
    elif name == "key":
        oval(c, 0, -28, 22, 22, 0xFFFFC53D, 6)
        oval(c, 0, -28, 8, 8, INK)
        box(c, -7, -6, 14, 60, 0xFFFFC53D, 3, 5)
        box(c, 5, 34, 18, 10, 0xFFFFC53D, 2, 5)
    elif name == "flowers":
        for dx, color in ((-34, "pink"), (0, "red"), (34, "yellow")):
            c.drawLine(0, 50, dx, -46, paint(0xFF35A56B, 9))
            oval(c, dx, -58, 25, 25, COLORS[color], 6)
            oval(c, dx, -58, 8, 8, 0xFFFFFFFF)
    elif name == "book":
        box(c, -62, -56, 124, 110, 0xFF8E5BE8, 6, 7)
        box(c, -40, -30, 80, 16, 0xFFFFE08A, 3)
    c.restore()


def _clothes(c: skia.Canvas, look: Look, y: float, hip: float, shirt: int) -> None:
    """Details on the front of the body, already clipped to its shape."""
    accent = COLORS[look.accent]
    if look.suit or look.outfit == "suit":
        shape(c, path([(-44, y - 112), (0, y + 66), (44, y - 112)]), 0xFFFFFFFF, 6)
        shape(c, path([(-15, y - 82), (15, y - 82), (21, y + 16), (0, y + 46), (-21, y + 16)]), accent, 5)
        for side in (-1, 1):
            shape(c, path([(side * 46, y - 118), (side * 84, y - 84), (side * 58, y - 40), (side * 4, y + 78)]), shade(shirt, -0.2), 6)
        for dy in (96, 144):
            oval(c, 0, y + dy, 8, 8, 0xFFFFC53D, 4)
        shape(c, path([(40, y + 2), (82, y - 4), (76, y - 26), (52, y - 30)]), accent, 5)
    elif look.outfit == "hoodie":
        shape(c, path([(-62, y - 116), (-34, y - 62), (0, y - 46), (34, y - 62), (62, y - 116)]), shade(shirt, -0.3), 6)
        for side in (-1, 1):
            c.drawLine(side * 24, y - 58, side * 27, y + 8, paint(INK, 13))
            c.drawLine(side * 24, y - 58, side * 27, y + 6, paint(0xFFFFFFFF, 6))
        bolt = skia.Path()
        for k, (dx, dy) in enumerate(((10, 22), (-26, 72), (-4, 72), (-14, 116), (28, 58), (5, 58), (20, 22))):
            (bolt.lineTo if k else bolt.moveTo)(dx, y + dy)
        bolt.close()
        shape(c, bolt, accent, 6)
        c.drawLine(-120, hip + 20, 120, hip + 20, paint(shade(shirt, -0.3), 20))
    elif look.outfit == "cardigan":
        shape(c, path([(-50, y - 114), (-30, y + 60), (-34, hip + 60), (34, hip + 60), (30, y + 60), (50, y - 114)]), accent, 6)
        for dy in (20, 80, 140):
            oval(c, -48, y + dy, 8, 8, 0xFFFFE08A, 4)
        for dy in range(-60, 220, 30):
            c.drawLine(-22, y + dy, 24, y + dy, paint(shade(accent, -0.16), 5))
    elif look.outfit == "stripes":
        for k, dy in enumerate(range(-90, 220, 46)):
            box(c, -140, y + dy, 280, 22, accent)
    elif look.outfit == "jacket":
        shape(c, path([(-40, y - 114), (-34, hip + 60), (40, hip + 60), (44, y - 114)]), accent, 6)
        for side in (-1, 1):
            shape(c, path([(side * 42, y - 120), (side * 92, y - 92), (side * 70, y - 34), (side * 38, y - 50)]), shade(shirt, -0.22), 6)
        c.drawLine(-46, y - 20, -42, hip + 40, paint(0xFFE9EBF2, 6))
    elif look.outfit == "dress":
        shape(c, path([(-58, y - 114), (-30, y - 74), (0, y - 64), (30, y - 74), (58, y - 114)]), 0xFFFFFFFF, 6)
        for k in range(5):
            oval(c, -24 + k * 12, y - 52 + 6 * math.sin(math.pi * k / 4), 7, 7, 0xFFFFF6DC, 3)
    else:
        star = skia.Path()
        for k in range(10):
            radius, angle = (40 if k % 2 == 0 else 17), math.radians(-90 + 36 * k)
            (star.lineTo if k else star.moveTo)(radius * math.cos(angle), y + 46 + radius * math.sin(angle))
        star.close()
        shape(c, star, accent, 6)


def _leg(c: skia.Canvas, hip: Point, foot: motion.Foot, pants: int, shoe: int, length: float) -> None:
    x, up, angle = foot
    a = math.radians(angle)
    # The shoe turns on its toes when the heel lifts, and on its heel when the toes lift
    px, py = (44.0, 4.0) if angle > 0 else (-34.0, 4.0)
    ax, ay = -px, -24.0 - py
    ankle = (x + px + ax * math.cos(a) - ay * math.sin(a), py - up + ax * math.sin(a) + ay * math.cos(a))
    limb(c, hip, motion.joint(hip, ankle, length * 0.51, length * 0.49, -1), ankle, 62, pants)
    c.save()
    c.translate(x + px, py - up)
    c.rotate(angle)
    c.translate(-px, -py)
    shape(c, path([(-40, -32), (30, -36), (66, -10), (62, 6), (-40, 6)]), shoe)
    c.restore()


def draw_actor(c: skia.Canvas, actor: Actor, t: float, mouth: float, seed: int, move: Optional[motion.Motion] = None) -> Point:
    """Draw one character. Returns the middle of the head, for the camera."""
    look, pose = actor.look, actor.pose
    body = (move or motion.plan(pose if pose not in ("walk", "run") else "idle", seed, 12.0)).at(t)
    size = 1.28 * look.size
    faces_left = actor.left
    x = actor.x * WIDTH + body.travel * size * (-1 if faces_left else 1)
    turn = body.turn
    if turn and pose not in ("hold", "phone"):
        pose = "walk"
    breath = math.sin(t * 2.3 + seed) * 4
    shake = math.sin(t * 38) * (1.6 if actor.emotion == "scared" else 0)
    drop = body.drop + (100 if pose == "sit" else 16 if pose in ("sad", "cry") else 0)

    far = max(0.45, 1 - body.lift / 190)  # the shadow shrinks in the air
    oval(c, x, GROUND + 8, 165 * size * far * (1 - 0.14 * turn), 26 * far, 0x44000000)
    c.save()
    c.translate(x + shake, GROUND - body.lift * size)
    c.scale(-size if faces_left else size, size)
    pants = COLORS["black"] if look.suit else COLORS[look.pants]
    shoe = 0xFF3A3648 if look.suit else 0xFFF4F4F8
    hip = -235 + drop
    feet = ((32.0, 0.0, 0.0), (112.0, 0.0, 0.0)) if pose == "sit" else body.feet
    if pose == "sit":  # something to sit on
        for lx in (-78, 66):
            box(c, lx, hip + 50, 24, -hip - 46, 0xFF6B4028, 4, 7)
        box(c, -100, hip + 30, 200, 30, 0xFF9A6239, 10, 7)
    wide = 1 - 0.3 * turn  # seen from the side, a body is narrower
    for side, foot in zip((-1, 1), feet):
        _leg(c, (body.shift + side * (40 - 32 * turn), hip), foot, shade(pants, -0.16) if side < 0 and turn > 0.3 else pants, shoe, motion.LEG - 15 * (1 - turn))
    c.translate(body.shift, hip)
    c.rotate(body.lean)
    c.translate(0, -hip)

    chest = (0, hip - 175 + breath)
    shirt = COLORS[look.shirt]
    sleeve = shirt
    back, front = _hands(pose, t)
    shoulder = 84 - 66 * turn
    b0, f0 = (-shoulder, chest[1] - 42), (shoulder, chest[1] - 42)
    if body.gesture != 1:  # on the way from hanging arms to the pose
        rest = _hands("idle", t)
        back, front = (
            (a[0] + (b[0] - a[0]) * body.gesture, a[1] + (b[1] - a[1]) * body.gesture) for a, b in zip(rest, (back, front))
        )
    if body.arms and pose == "walk":
        swung = [(h[0] + sx, h[1] - 42) for h, sx in zip(body.arms, (-shoulder, shoulder))]
        back, front = (
            (a[0] + (b[0] - a[0]) * turn, a[1] + (b[1] - a[1]) * turn) for a, b in zip((back, front), swung)
        )
    b1, f1 = (back[0], chest[1] + back[1]), (front[0], chest[1] + front[1])
    head = (8 + 10 * turn if pose != "sad" else 16, chest[1] - 232 + breath * 0.6 + (16 if pose in ("sad", "cry") else 0))
    tilt = -0.55 * body.lean - 0.12 * body.hair + {"sad": 7, "cry": 9, "think": -6}.get(pose, 0) + 1.6 * math.sin(t * 1.7 + seed) + mouth * 2
    if look.hair_style == "long":  # behind the shoulders, so the neck stays visible
        c.save()
        c.translate(*head)
        c.rotate(tilt * 0.5)
        c.scale(1.15, 1.1)
        _hair_back(c, look, body.hair)
        c.restore()
    limb(c, b0, motion.joint(b0, b1, 124, 120, (-1 if turn > 0.5 else 1) if back[1] > -60 else -1), b1, 46, shade(sleeve, -0.12))
    oval(c, *b1, 31, 31, SKINS[look.skin], 7)

    c.save()
    c.scale(wide, 1)
    torso = path([(-96, chest[1] - 92), (-40, chest[1] - 106), (40, chest[1] - 106), (96, chest[1] - 92), (112, chest[1]), (100, hip + 34), (40, hip + 44), (-40, hip + 44), (-100, hip + 34), (-112, chest[1])])
    if look.outfit == "hoodie":  # the hood behind the neck
        shape(c, path([(-92, chest[1] - 70), (-84, chest[1] - 142), (0, chest[1] - 158), (84, chest[1] - 142), (92, chest[1] - 70)]), shade(shirt, -0.22))
    shape(c, torso, shirt)
    c.save()
    c.clipPath(torso, True)
    box(c, -130, chest[1] - 120, 62, 400, shade(shirt, -0.14))
    _clothes(c, look, chest[1], hip, shirt)
    c.restore()
    if look.outfit == "dress" and pose != "sit":
        swing = body.cloth
        skirt = skia.Path()
        skirt.moveTo(-101, hip - 22)
        skirt.quadTo(-120, hip + 60, -158 + swing, hip + 128)
        skirt.quadTo(0, hip + 168, 158 + swing, hip + 128)
        skirt.quadTo(120, hip + 60, 101, hip - 22)
        skirt.close()
        shape(c, skirt, shirt)
        for dx in (-52, 0, 52):
            c.drawLine(dx, hip + 12, dx * 1.5 + swing, hip + 118, paint(shade(shirt, -0.2), 6))
        box(c, -106, hip - 36, 212, 28, COLORS[look.accent], 10, 6)

    c.restore()
    box(c, -27 + 6 * turn, chest[1] - 138, 54, 50, shade(SKINS[look.skin], -0.14), 12, 7)
    c.save()
    c.translate(*head)
    c.rotate(tilt)
    c.translate(0, 18)
    c.scale(1.17, 1.17)
    c.translate(0, -32)
    if look.hair_style != "long":
        _hair_back(c, look, body.hair)
    for side in (-1, 1):
        if side < 0 or turn < 0.6:
            oval(c, side * (130 - 34 * turn), 12, 23, 30, shade(SKINS[look.skin], -0.08), 7)
    skull = path([(-128, -70), (-134, 30), (-96, 112), (0, 142), (96, 112), (134, 30), (128, -70), (70, -146), (-70, -146)])
    shape(c, skull, SKINS[look.skin])
    c.save()
    c.clipPath(skull, True)
    oval(c, -150, 20, 62, 170, shade(SKINS[look.skin], -0.12))
    if look.hair_style not in ("bald", "fluffy"):
        oval(c, 0, -96, 190, 62, shade(SKINS[look.skin], -0.14))  # the hair's shadow
    c.restore()
    c.drawPath(skull, paint(INK, 7))
    c.save()
    c.translate(24 * turn, 0)
    _face(c, look, actor.emotion, t, mouth, seed)
    c.restore()
    _hair_front(c, look)
    c.restore()

    if actor.prop and pose != "phone":
        _prop(c, actor.prop, (b1[0] + f1[0]) / 2 if pose == "hold" else f1[0], f1[1] - (10 if pose == "hold" else 34), t)
    limb(c, f0, motion.joint(f0, f1, 124, 120, -1 if front[1] > -60 else 1), f1, 46, sleeve)
    if pose == "phone":
        _prop(c, "phone", f1[0] + 6, f1[1] - 24, t)
    oval(c, *f1, 31, 31, SKINS[look.skin], 7)
    if pose == "point":
        limb(c, f1, (f1[0] + 20, f1[1] - 2), (f1[0] + 46, f1[1] - 4), 15, SKINS[look.skin])
    c.restore()
    return x, GROUND - body.lift * size + head[1] * size


# ---------------- Places ----------------

def _window(c, x, y, w, h, night, t, city=False):
    box(c, x - 16, y - 16, w + 32, h + 32, 0xFFF7F3EA, 10, 7)
    c.save()
    c.clipRect(skia.Rect.MakeXYWH(x, y, w, h))
    fill(c, 0xFF141B45 if night else 0xFF7CCBFF, 0xFF33407F if night else 0xFFDDF3FF, y, y + h)
    if night:
        oval(c, x + w * 0.72, y + h * 0.26, 34, 34, 0xFFFFF3C4)
        for i in range(9):
            oval(c, x + (i * 67) % w, y + (i * 41) % (h * 0.6), 3, 3, 0xFFFFFFFF)
    else:
        for i in range(2):
            cx = x + (i * w * 0.7 + t * 12) % (w + 160) - 80
            for dx, r in ((-34, 24), (0, 34), (36, 24)):
                oval(c, cx + dx, y + h * (0.25 + 0.2 * i), r * 1.3, r * 0.8, 0xFFFFFFFF)
    if city:
        for i in range(7):
            tall = h * (0.3 + 0.09 * ((i * 5) % 6))
            box(c, x + i * w / 7, y + h - tall, w / 7 - 6, tall, 0xFF27305E if night else 0xFF8FA9CC)
            for k in range(int(tall / 44)):
                box(c, x + i * w / 7 + 12, y + h - tall + 16 + k * 44, 14, 20, 0xFFFFE08A if (i + k) % 3 or not night else 0xFF3C4778)
    c.restore()
    c.drawRect(skia.Rect.MakeXYWH(x, y, w, h), paint(INK, 7))
    c.drawLine(x + w / 2, y, x + w / 2, y + h, paint(0xFFF7F3EA, 14))


def _room(c, wall, floor, night):
    fill(c, shade(wall, -0.36 if night else 0.12), shade(wall, -0.16 if night else -0.02), 0, 1420)
    fill(c, shade(floor, -0.4 if night else 0), shade(floor, -0.6 if night else -0.22), 1420, HEIGHT + 400)
    box(c, -400, 1396, WIDTH + 800, 30, shade(wall, -0.55 if night else -0.28))


def _picture(c, x, y, w, h, color):
    box(c, x, y, w, h, 0xFF8A5A3C, 6, 7)
    box(c, x + 16, y + 16, w - 32, h - 32, color)
    oval(c, x + w * 0.62, y + h * 0.38, 18, 18, 0xFFFFF3C4)
    shape(c, path([(x + 18, y + h - 18), (x + w * 0.4, y + h * 0.48), (x + w * 0.66, y + h - 30), (x + w - 18, y + h - 18)]), 0xFF35A56B, 0)


def _tree(c, x, y, size, color, t):
    box(c, x - 22 * size, y - 260 * size, 44 * size, 270 * size, 0xFF6B4028, 8, 7)
    sway = 7 * math.sin(t * 1.1 + x)
    for dx, dy, r in ((-90, -300, 110), (90, -310, 110), (0, -420, 140), (0, -290, 120)):
        oval(c, x + dx * size + sway, y + dy * size, r * size, r * size * 0.92, color, 7)
    for dx, dy, r in ((-80, -310, 96), (80, -320, 96), (0, -415, 124), (0, -300, 118)):
        oval(c, x + dx * size + sway, y + dy * size, r * size, r * size * 0.9, color)


_gray = [False]  # rain and snow hide the sun


_no_sky = [False]  # drawn once behind a street that rolls by


def _sky(c, night, t):
    if _no_sky[0]:
        return
    if _gray[0] and not night:
        fill(c, 0xFF7F8FA8, 0xFFC3CBD8, 0, 1450)
        for i in range(5):
            x = (i * 300 + t * 22) % (WIDTH + 500) - 250
            for dx, r in ((-96, 66), (0, 96), (100, 70)):
                oval(c, x + dx, 210 + (i % 3) * 120, r * 1.3, r * 0.8, 0xFFDFE4EC)
        return
    fill(c, 0xFF10163A if night else 0xFF56B6F7, 0xFF3A3F7D if night else 0xFFD9F1FF, 0, 1450)
    if night:
        rng = random.Random(4)
        for _ in range(60):
            oval(c, rng.uniform(-100, WIDTH + 100), rng.uniform(0, 900), 3, 3, 0xFFFFFFFF)
        glow(c, 820, 300, 260, 0xFFFFF3C4, 0.35)
        oval(c, 820, 300, 82, 82, 0xFFFFF3C4)
    else:
        glow(c, 860, 260, 330, 0xFFFFF0A8, 0.8)
        oval(c, 860, 260, 88, 88, 0xFFFFE066)
        for i in range(3):
            x = (i * 470 + t * 16) % (WIDTH + 500) - 250
            for dx, r in ((-76, 52), (0, 78), (80, 54)):
                oval(c, x + dx, 330 + i * 170, r * 1.3, r * 0.8, 0xFFFFFFFF)


def office(c, night, t):
    _room(c, 0xFFCFDDF2, 0xFF7C86A8, night)
    _window(c, 110, 330, 520, 480, night, t, city=True)
    _picture(c, 760, 400, 220, 180, 0xFF9ED8FF)
    box(c, 745, 1010, 250, 400, 0xFF8A5A3C, 8, 7)
    for i in range(3):
        box(c, 765, 1030 + i * 124, 210, 104, 0xFF5E3B26)
        for k in range(6):
            box(c, 774 + k * 32, 1046 + i * 124, 25, 86, list(COLORS.values())[(k * 3 + i * 2) % 9], 2, 4)


def desk(c):
    box(c, -60, 1470, 430, 42, 0xFFB57A4A, 8, 7)
    box(c, -20, 1510, 350, 250, 0xFF9A6239, 6, 7)
    box(c, 70, 1330, 190, 126, 0xFF2D3042, 8, 7)
    box(c, 84, 1343, 162, 98, 0xFF7FD4FF, 4)
    box(c, 145, 1455, 40, 18, 0xFF2D3042)


def living(c, night, t):
    _room(c, 0xFFF7D9B9, 0xFFB57A4A, night)
    _window(c, 120, 360, 400, 440, night, t)
    _picture(c, 680, 430, 270, 210, 0xFFFFB3A7)
    box(c, 50, 306, 540, 20, 0xFF8A5A3C, 10, 7)
    for x in (62, 516):
        box(c, x, 322, 66, 560, 0xFFE5735C, 10, 7)
        for k in (22, 44):
            c.drawLine(x + k, 334, x + k, 872, paint(0xFFC9553F, 5))
    box(c, 560, 1090, 620, 220, 0xFF2F8F83, 60, 8)
    box(c, 530, 1210, 700, 230, 0xFF38A89A, 50, 8)
    if night:
        glow(c, 900, 900, 420, 0xFFFFC76B, 0.5)


def bedroom(c, night, t):
    _room(c, 0xFFCDBDF0, 0xFF9A7BC0, night)
    _window(c, 330, 330, 420, 440, night, t)
    box(c, -80, 1000, 620, 320, 0xFF8A5A3C, 40, 8)
    box(c, -100, 1200, 720, 250, 0xFF6C8CF5, 46, 8)
    box(c, -40, 1130, 260, 120, 0xFFFFFFFF, 44, 7)
    box(c, 850, 1190, 180, 230, 0xFF8A5A3C, 10, 7)
    c.drawLine(940, 1190, 940, 1090, paint(INK, 14))
    shape(c, path([(880, 1095), (910, 985), (970, 985), (1000, 1095)]), 0xFFFFD87A)
    if night:
        glow(c, 940, 1080, 420, 0xFFFFC76B, 0.55)


def hallway(c, night, t):
    _room(c, 0xFFB9C7C2, 0xFF77685E, night)
    for x, w in ((60, 250), (770, 250)):
        box(c, x, 680, w, 730, 0xFF6E4630, 6, 8)
        box(c, x + 34, 730, w - 68, 270, 0xFF83563C, 4, 6)
        box(c, x + 34, 1050, w - 68, 300, 0xFF83563C, 4, 6)
        oval(c, x + w - 30, 1060, 14, 14, 0xFFFFC53D, 5)
    _picture(c, 420, 560, 240, 200, 0xFF9ED8FF)
    glow(c, 540, 260, 520, 0xFFFFD48A, 0.25 + 0.12 * (math.sin(t * 23) > 0.2) if night else 0.3)


def street(c, night, t):
    _sky(c, night, t)
    rng = random.Random(9)
    for i in range(6):
        tall, x = 480 + rng.random() * 430, -60 + i * 205
        color = [0xFFF2A07B, 0xFF8FB8DE, 0xFFF0CF7A, 0xFFB59ADF, 0xFF8ED1B2, 0xFFE58C9B][i]
        box(c, x, 1400 - tall, 198, tall + 40, shade(color, -0.5) if night else color, 4, 7)
        for row in range(int(tall / 120)):
            for col in range(2):
                lit = (row * 3 + col + i) % 3
                box(c, x + 34 + col * 78, 1440 - tall + row * 120, 50, 66, (0xFFFFE08A if lit else 0xFF2C3158) if night else 0xFFE3F4FF, 4, 5)
    fill(c, 0xFF3C4258 if night else 0xFFB9BFCC, 0xFF2D3247 if night else 0xFFA4ABBA, 1420, 1680)
    fill(c, 0xFF23273A if night else 0xFF5B6072, 0xFF1B1E2E if night else 0xFF4A4F61, 1680, HEIGHT + 400)
    for i in range(-1, 6):
        box(c, i * 260 + 40, 1790, 140, 18, 0xFFF4F4F8, 6)
    c.drawLine(70, 1430, 70, 860, paint(INK, 22))
    c.drawLine(70, 865, 170, 865, paint(INK, 18))
    oval(c, 178, 880, 42, 24, 0xFFFFE08A, 7)
    if night:
        glow(c, 178, 900, 420, 0xFFFFE08A, 0.5)


def car(c, x, t, color=0xFFE5484D, smoke=False):
    y = 1560
    body = skia.Path()
    body.moveTo(x - 330, y)
    for a, b, d, e in ((-345, -120, -250, -128), (-190, -250, -60, -250), (130, -250, 190, -135), (335, -120, 340, 0)):
        body.quadTo(x + a, y + b, x + d, y + e)
    body.close()
    shape(c, body, color, 9)
    shape(c, path([(x - 205, y - 130), (x - 165, y - 222), (x - 28, y - 226), (x - 28, y - 130)]), 0xFFD5F0FF, 7)
    shape(c, path([(x + 2, y - 130), (x + 2, y - 226), (x + 108, y - 222), (x + 158, y - 130)]), 0xFFD5F0FF, 7)
    oval(c, x + 318, y - 62, 20, 24, 0xFFFFE08A, 6)
    for dx in (-195, 195):
        oval(c, x + dx, y + 8, 72, 72, 0xFF2D3042, 8)
        oval(c, x + dx, y + 8, 30, 30, 0xFFC9CCD6, 6)
    if smoke:
        for i in range(6):
            k = (t * 0.45 + i / 6) % 1
            c.drawCircle(x + 270 + 40 * math.sin(i * 2 + t), y - 130 - k * 420, 30 + 75 * k, paint(0xFFE9EBF2, 0, 0.75 * (1 - k)))


def house(c, night, t):
    _sky(c, night, t)
    fill(c, 0xFF1F4A3A if night else 0xFF7FCB6B, 0xFF16352B if night else 0xFF56A84A, 1400, HEIGHT + 400)
    dim = -0.45 if night else 0
    box(c, 190, 820, 700, 600, shade(0xFFFFE3B8, dim), 4, 9)
    roof = skia.Path()
    roof.moveTo(120, 830)
    roof.lineTo(540, 470)
    roof.lineTo(960, 830)
    roof.close()
    shape(c, roof, shade(0xFFC9502C, dim), 9)
    box(c, 460, 1090, 170, 330, shade(0xFF8A5A3C, dim), 6, 8)
    oval(c, 600, 1260, 11, 11, 0xFFFFC53D, 5)
    for x in (255, 690):
        box(c, x, 940, 140, 150, 0xFFFFE08A if night else 0xFFBFE8FF, 4, 8)
        c.drawLine(x + 70, 940, x + 70, 1090, paint(INK, 7))
        c.drawLine(x, 1015, x + 140, 1015, paint(INK, 7))
        if night:
            glow(c, x + 70, 1015, 210, 0xFFFFE08A, 0.45)
    _tree(c, 30, 1440, 1.0, shade(0xFF4FA85B, dim), t)
    _tree(c, 1060, 1440, 1.0, shade(0xFF4FA85B, dim), t)


def forest(c, night, t):
    _sky(c, night, t)
    dim = -0.55 if night else 0
    fill(c, shade(0xFF6FB35E, dim), shade(0xFF3F7D43, dim), 1360, HEIGHT + 400)
    for i, x in enumerate((120, 420, 700, 980)):
        _tree(c, x, 1390, 0.95, shade(0xFF3F8A57, dim - 0.1 if night else 0), t)
    for x in (-20, 300, 830, 1110):
        _tree(c, x, 1500, 1.45, shade(0xFF57A566, dim), t)


def court(c, night, t):
    _room(c, 0xFFE8D6B8, 0xFF8A5A3C, night)
    for x in (70, 330, 690, 950):
        box(c, x, 300, 70, 1110, 0xFFF4EBDC, 8, 7)
    box(c, 250, 980, 580, 440, 0xFF7A4A2C, 10, 9)
    box(c, 220, 950, 640, 56, 0xFF94603C, 10, 8)
    oval(c, 540, 1180, 84, 84, 0xFFFFC53D, 8)
    c.drawLine(540, 1126, 540, 1230, paint(INK, 9))
    c.drawLine(492, 1150, 588, 1150, paint(INK, 9))


def kitchen(c, night, t):
    _room(c, 0xFFBFE6DA, 0xFFE0C9A6, night)
    _window(c, 380, 420, 330, 320, night, t)
    box(c, 50, 380, 250, 300, 0xFFF7F3EA, 8, 7)
    box(c, 790, 380, 250, 300, 0xFFF7F3EA, 8, 7)
    box(c, -60, 1090, 1200, 46, 0xFF8A5A3C, 6, 7)
    box(c, -40, 1134, 1160, 290, 0xFFF7F3EA, 4, 7)
    for x in (150, 440, 730):
        box(c, x, 1170, 220, 210, 0xFFEADFCB, 6, 6)
    oval(c, 200, 1050, 66, 42, 0xFFE5484D, 7)
    c.drawLine(140, 1030, 90, 1020, paint(INK, 14))


PLACES = {
    "office": office, "living room": living, "bedroom": bedroom, "hallway": hallway, "street": street, "house": house,
    "forest": forest, "court": court, "kitchen": kitchen,
}


# Places that can roll by for ever: where one piece starts, and how long it is
ENDLESS = {"street": (-60, 1230), "forest": (-20, 1130), "house": (30, 1030), "hallway": (0, 1080)}


def _rolling(c: skia.Canvas, scene: Scene, t: float, moved: float) -> None:
    """The place seen by a camera that has moved sideways. The sky is too far away to move."""
    start, length = ENDLESS[scene.place]
    outside = scene.place != "hallway"
    if outside:
        _sky(c, scene.night, t)
    _no_sky[0] = outside
    try:
        first = -(moved % length)
        for k in range(-1, 3):
            shift = first + k * length
            if start + shift > WIDTH + 120 or start + shift + length < -120:
                continue
            c.save()
            c.translate(shift, 0)
            c.clipRect(skia.Rect.MakeLTRB(start - 1, -400, start + length + 1, HEIGHT + 500))
            PLACES[scene.place](c, scene.night, t)
            c.restore()
    finally:
        _no_sky[0] = False


def _moves(scene: Scene, length: float) -> Tuple[List[Tuple[Actor, motion.Motion]], float]:
    """How everyone moves in this scene, and the speed of a camera that walks along."""
    length = round(length, 3)
    actors, speed = scene.actors, 0.0
    if actors and scene.place in ENDLESS and not scene.car and all(a.pose in ("walk", "run") and not a.enters for a in actors):
        pose = "run" if any(a.pose == "run" for a in actors) else "walk"
        gait = motion.RUN if pose == "run" else motion.WALK
        slowest = min(a.look.size for a in actors)
        speed = gait.step / gait.time * 1.28 * (slowest + 1) / 2  # everybody together, in the same direction
        left = actors[0].left
        return [
            (replace(a, left=left, x=a.x + (0.09 if left else -0.09)), motion.plan(pose, i + 1, length, speed=speed, scale=1.28 * a.look.size))
            for i, a in enumerate(actors)
        ], -speed if left else speed
    plans = []
    for i, actor in enumerate(actors):
        distance = 0.0
        pose = actor.pose
        if actor.enters or pose in ("walk", "run"):
            pose = "idle" if pose == "sit" else pose
            actor = replace(actor, pose=pose, left=actor.enters == "right" if actor.enters else actor.left)
            start = WIDTH + 260 if actor.left else -260
            distance = abs(actor.x * WIDTH - start) / (1.28 * actor.look.size)
        plans.append((actor, motion.plan(pose, i + 1, length, distance=distance)))
    return plans, 0.0


def draw_scene(c: skia.Canvas, scene: Scene, t: float, length: float, mouth: float) -> None:
    ease = 0.5 - 0.5 * math.cos(math.pi * min(1, t / max(0.1, length)))
    zoom, focus = 1.0 + 0.055 * ease, (WIDTH / 2, 1130.0)
    if 0 <= scene.close < len(scene.actors):
        actor = scene.actors[scene.close]
        zoom, focus = 1.42 + 0.1 * ease, (WIDTH / 2 + (actor.x * WIDTH - WIDTH / 2) * 0.82, 1010.0)
    punch = max(0.0, 1 - t / 0.22)  # every cut lands with a tiny push
    zoom *= 1 + 0.045 * punch * punch
    c.save()
    c.translate(WIDTH / 2, 1080)
    c.scale(zoom, zoom)
    c.translate(-focus[0], -focus[1])
    _gray[0] = bool(scene.weather)
    plans, speed = _moves(scene, length)
    if speed:
        _rolling(c, scene, t, speed * t)
    else:
        PLACES[scene.place](c, scene.night, t)
    if scene.car:
        car(c, WIDTH / 2, t, smoke=scene.car == "broken")
    for i, (actor, move) in enumerate(plans):
        draw_actor(c, actor, t, mouth if actor.talking else 0.0, i + 1, move)
    if scene.place == "office":
        desk(c)
    c.restore()
    if scene.weather == "rain":
        rng = random.Random(2)
        for _ in range(110):
            x, y = rng.uniform(0, WIDTH + 200), (rng.uniform(0, HEIGHT) + t * 2100) % (HEIGHT + 80) - 40
            c.drawLine(x, y, x - 13, y + 52, paint(0xFFCFE8FF, 4, 0.55))
    elif scene.weather == "snow":
        rng = random.Random(3)
        for i in range(90):
            x, y = rng.uniform(0, WIDTH) + 24 * math.sin(t * 1.4 + i), (rng.uniform(0, HEIGHT) + t * 170) % HEIGHT
            oval(c, x, y, 6, 6, 0xDDFFFFFF)
    if scene.night:
        c.drawRect(skia.Rect.MakeWH(WIDTH, HEIGHT), paint(0xFF1A1F55, 0, 0.16))
    c.drawImageRect(_edge_image(), skia.Rect.MakeWH(WIDTH, HEIGHT), SMOOTH)
