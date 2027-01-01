"""How the cartoon characters move: steps that grip the ground, weight, gravity, and things that swing behind.

Only plain maths, no drawing. Lengths are in the character's own units; x grows in the direction they face.
"""

import math
from dataclasses import dataclass
from functools import lru_cache
from typing import List, Optional, Tuple

Point = Tuple[float, float]
Foot = Tuple[float, float, float]  # x, height above the ground, angle (positive: heel up, negative: toes up)

LEG = 228.0  # thigh and shin together
STAND = 48.0  # how far each foot is from the middle when standing
GESTURES = ("talk", "point", "angry", "shocked", "wave", "think", "cheer", "cry")


@dataclass(frozen=True)
class Gait:
    step: float  # length of one step
    time: float  # seconds for one step
    stance: float  # how long a foot stays down, in steps; above 1 both feet touch for a moment, below 1 the body flies
    lift: float
    lean: float
    bob: float
    low: float  # when in the step the body is lowest
    reach: float  # how far in front of the body a foot lands, in steps


WALK = Gait(150, 0.44, 1.18, 26, 3, 7, 0.04, 0.5)
RUN = Gait(235, 0.27, 0.68, 74, 12, 15, 0.34, 0.36)


@dataclass
class Body:
    """Everything the drawing needs to know about one moment."""

    travel: float = 0.0  # how far the body still is from its place, in the direction it faces (negative: behind it)
    feet: Tuple[Foot, Foot] = ((-STAND, 0.0, 0.0), (STAND, 0.0, 0.0))
    shift: float = 0.0  # the weight moving from one leg to the other
    drop: float = 0.0  # bent knees
    lift: float = 0.0  # feet off the ground
    lean: float = 0.0
    turn: float = 0.0  # 0 faces the camera, 1 faces where it goes
    arms: Optional[Tuple[Point, Point]] = None  # swinging hands, from the shoulder
    gesture: float = 1.0  # how far the pose has been reached; passes 1 for a moment, like a real arm
    hair: float = 0.0
    cloth: float = 0.0


def smooth(u: float) -> float:
    u = min(1.0, max(0.0, u))
    return u * u * (3 - 2 * u)


def joint(a: Point, b: Point, upper: float, lower: float, bend: float) -> Point:
    """The knee or elbow between two points. The bones keep their length, and only stretch when they must."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    far = max(1.0, math.hypot(dx, dy))
    if far >= upper + lower:
        k = upper / (upper + lower)
        return a[0] + dx * k, a[1] + dy * k
    far = max(far, abs(upper - lower) + 1)
    along = (upper**2 - lower**2 + far**2) / (2 * far)
    out = math.sqrt(max(0.0, upper**2 - along**2)) * bend
    real = max(1.0, math.hypot(dx, dy))
    return a[0] + dx / real * along - dy / real * out, a[1] + dy / real * along + dx / real * out


class Steps:
    """A walk or run. Every foot lands on one spot and stays there until it is lifted."""

    def __init__(self, gait: Gait, distance: Optional[float] = None, step: Optional[float] = None, time: Optional[float] = None):
        self.gait, self.time, self.end = gait, time or gait.time, distance
        if distance is None:
            self.step, self.last = step or gait.step, 10**9
        else:  # ends on both feet, exactly `distance` further
            self.last = max(2, round((distance + STAND) / gait.step + 0.5))
            self.step = (distance + STAND) / (self.last - 0.5)

    @property
    def duration(self) -> float:
        return self.last * self.time

    def foot(self, j: int) -> int:
        """Which foot makes step j. The last but one is the front foot."""
        return j % 2 if self.end is None else (1 if (self.last - 1 - j) % 2 == 0 else 0)

    def spot(self, j: int) -> float:
        if self.end is None:
            return (j + 0.5) * self.step
        return self.end - STAND if j >= self.last else self.end + STAND - (self.last - 1 - j) * self.step

    def _middle(self, j: int) -> float:
        if self.end is not None and j >= self.last:
            return self.end
        return (self.spot(j) + self.spot(j - 1)) / 2 + (0.5 - self.gait.reach) * self.step

    def middle(self, t: float) -> float:
        """Where the body is: carried over its feet, without jerks."""
        now = t / self.time
        j = math.floor(now)
        u = now - j
        p0, p1, p2, p3 = (self._middle(j + k) for k in (-1, 0, 1, 2))
        m1, m2 = (p2 - p0) / 2, (p3 - p1) / 2
        return (2 * u**3 - 3 * u**2 + 1) * p1 + (u**3 - 2 * u**2 + u) * m1 + (3 * u**2 - 2 * u**3) * p2 + (u**3 - u**2) * m2

    def place(self, side: int, t: float) -> Tuple[Foot, bool]:
        """One foot on the ground line, and whether it is standing."""
        now = t / self.time
        j = min(math.floor(now), self.last)
        if self.foot(j) != side:
            j -= 1
        stance, spent = self.gait.stance, now - j
        if j + 2 > self.last:  # the end: stays
            return (self.spot(j), 0.0, -14 * (1 - smooth(spent / 0.2))), True
        if spent <= stance:
            early, late = smooth(spent / 0.2), smooth((spent / stance - 0.72) / 0.28)
            return (self.spot(j), 0.0, -14 * (1 - early) + 32 * late), True
        u = (spent - stance) / (2 - stance)
        size = min(1.0, (self.spot(j + 2) - self.spot(j)) / (2 * self.gait.step) + 0.15)
        x = self.spot(j) + (self.spot(j + 2) - self.spot(j)) * smooth(u)
        return (x, self.gait.lift * size * math.sin(math.pi * u), 32 - 46 * smooth(u)), False


def _hop(t: float) -> Tuple[float, float]:
    """Jumping for joy: crouch, fly with gravity, land softly. Returns the height and the bend of the knees."""
    u = t % 0.86
    if u < 0.2:
        return 0.0, 38 * math.sin(math.pi * u / 0.2 * 0.5) * (1 if u < 0.14 else 1 - smooth((u - 0.14) / 0.06))
    if u < 0.64:
        k = (u - 0.2) / 0.44
        return 92 * 4 * k * (1 - k), 0.0
    return 0.0, 34 * math.sin(math.pi * (u - 0.64) / 0.22)


class Motion:
    """One character during one scene."""

    def __init__(self, pose: str, seed: int, length: float, distance: float = 0.0, speed: float = 0.0, scale: float = 1.0):
        self.pose, self.seed, self.steps = pose, seed, None
        gait = RUN if pose == "run" else WALK
        if speed:  # keeps going, and the camera follows
            self.steps = Steps(gait, step=speed * gait.time / scale)
        elif distance > 0:
            room = max(0.9, length * 0.62)
            steps = Steps(gait, distance)
            if steps.duration > room and gait is WALK:  # in a hurry: quicker steps, and then a run
                steps = Steps(WALK, distance, time=max(0.34, room / steps.last))
                if steps.duration > room * 1.15:
                    steps = Steps(RUN, distance)
            self.steps = steps
        self.goes_on = bool(speed)
        self.arrival = self.steps.duration if self.steps and not speed else 0.0
        self._swing(length + 0.5)

    def _plain(self, t: float) -> Body:
        body = Body()
        pose, steps = self.pose, self.steps
        if steps and self.goes_on:  # two people never step at the same moment
            t += (self.seed - 1) * 0.63 * steps.time
        if steps and (self.goes_on or t < self.arrival):
            gait, now = steps.gait, t / steps.time
            middle = steps.middle(t)
            going = 1.0 if self.goes_on else 1 - smooth((now - (steps.last - 1.4)) / 1.4)
            placed = [steps.place(side, t) for side in (0, 1)]
            body.feet = tuple((foot[0] - middle, foot[1], foot[2]) for foot, _ in placed)  # type: ignore[assignment]
            body.travel = 0.0 if self.goes_on else middle - steps.end  # type: ignore[operator]
            body.drop = going * (gait.bob + 3 + gait.bob * math.cos(2 * math.pi * (now - gait.low)))
            for (x, _, angle), (_, down) in zip(body.feet, placed):  # a standing leg carries the body, so it cannot be too long
                if down and angle <= 0:
                    body.drop = max(body.drop, 211 - math.sqrt((LEG - 2) ** 2 - min(abs(x), 90) ** 2))
            body.lean, body.turn = gait.lean * going, going
            swing = []
            for side in (0, 1):  # every arm swings against its own leg
                a = -body.feet[side][0] / gait.step * (1.15 if gait is RUN else 0.85)
                if gait is RUN:  # bent elbows, fists from the hip to the chin
                    swing.append((92 * math.sin(a) + 58, 112 - 92 * a if a > 0 else 112 - 30 * a))
                else:
                    swing.append((222 * math.sin(a) + 12, 222 * math.cos(a)))
            body.arms = tuple(swing)  # type: ignore[assignment]
            body.gesture = 1.0 if pose in ("hold", "phone") else 0.0
            return body
        rest = t - self.arrival
        if pose == "cheer":
            body.lift, body.drop = _hop(rest)
        elif pose != "sit":
            body.shift = 9 * math.sin(rest * 1.15 + (0 if self.steps else self.seed)) * smooth(rest / 0.8 if self.steps else 1)
            body.drop = (1.5 + 1.5 * math.cos(rest * 2.3)) * (smooth(rest / 0.5) if self.steps else 1) + (10 * math.exp(-5 * rest) * math.sin(9 * rest) if self.steps else 0)
        if pose in GESTURES:  # the arm swings up, goes a little too far, and comes back
            u = rest + (0.0 if self.steps else 0.07)
            body.gesture = 1 - math.exp(-9 * u) * (math.cos(12 * u) + 0.75 * math.sin(12 * u))
        elif self.steps and pose not in ("hold", "phone"):
            body.gesture = smooth(rest / 0.3)
        if pose == "shocked":
            body.lean = (-7 * math.exp(-3.2 * rest) * math.cos(8 * rest) - 2) * min(1.0, body.gesture)
            body.lift = max(0.0, 300 * rest - 1300 * rest * rest) if not self.steps else 0.0
        elif pose == "angry":
            body.lean = (4 + 1.5 * math.sin(rest * 5)) * min(1.0, body.gesture)
        elif pose == "point":
            body.lean = 3.5 * min(1.3, body.gesture)
        return body

    def _swing(self, length: float) -> None:
        """Hair and skirts hang on springs: they stay behind, swing past and settle."""
        rate = 120
        self._rate, self._hair, self._cloth = rate, [0.0], [0.0]
        places: List[Point] = []
        for i in range(int(length * rate) + 3):
            b = self._plain(i / rate)
            places.append((b.travel + b.shift + b.lean * 3.2, b.lift - b.drop))
        states = [[0.0, 0.0, 130.0, 9.0, self._hair], [0.0, 0.0, 85.0, 7.0, self._cloth]]
        for i in range(1, len(places) - 1):
            push = (places[i + 1][0] - 2 * places[i][0] + places[i - 1][0]) * rate * rate
            bounce = (places[i + 1][1] - places[i][1]) * rate
            push = max(-4000.0, min(4000.0, push))
            air = 1.2 * math.sin(i / rate * 1.9 + self.seed) * 60
            wind = -900.0 if self.goes_on else -700.0 * self._plain(i / rate).turn if self.steps else 0.0
            for state in states:
                force = -state[2] * state[0] - state[3] * state[1] - push * 0.55 - bounce * 1.5 + air + wind
                state[1] += force / rate  # type: ignore[operator]
                state[0] += state[1] / rate  # type: ignore[operator]
                state[4].append(max(-46.0, min(46.0, state[0])))  # type: ignore[union-attr]

    def at(self, t: float) -> Body:
        body = self._plain(t)
        i = min(int(t * self._rate), len(self._hair) - 1)
        body.hair, body.cloth = self._hair[i], self._cloth[i]
        return body


@lru_cache(maxsize=64)
def plan(pose: str, seed: int, length: float, distance: float = 0.0, speed: float = 0.0, scale: float = 1.0) -> Motion:
    return Motion(pose, seed, length, distance, speed, scale)
