"""Movement: feet never slide, nobody jumps from one spot to another, and bodies obey gravity."""

import math

import pytest

from app.modules.autopilot import motion

RATE = 240
MOVES = [
    motion.Motion("point", 1, 3.0, distance=400), motion.Motion("idle", 2, 1.5, distance=780), motion.Motion("run", 1, 3.0, distance=700),
    motion.Motion("walk", 1, 3.0, speed=430, scale=1.28), motion.Motion("run", 2, 3.0, speed=1100, scale=1.0),
]


@pytest.mark.parametrize("move", MOVES)
def test_standing_feet_do_not_slide(move):
    for side in (0, 1):
        places = [move.steps.place(side, i / RATE) for i in range(3 * RATE)]
        for (a, was_down), (b, is_down) in zip(places, places[1:]):
            assert a[1] >= 0 and abs(a[1] - b[1]) < 6
            if was_down and is_down:
                assert a[0] == pytest.approx(b[0])


@pytest.mark.parametrize("move", MOVES)
def test_bodies_move_without_jerks(move):
    frames = [move.at(i / RATE) for i in range(3 * RATE)]
    for a, b in zip(frames, frames[1:]):
        assert abs(a.travel - b.travel) < 6 and abs(a.drop - b.drop) < 2 and abs(a.lean - b.lean) < 1
        assert abs(a.hair - b.hair) < 4 and abs(a.turn - b.turn) < 0.05 and abs(a.gesture - b.gesture) < 0.1
    if not move.goes_on:
        assert frames[0].travel == pytest.approx(-move.steps.end, abs=45)
        assert frames[-1].travel == 0 and [round(f[0]) for f in frames[-1].feet] == [-48, 48]


def test_a_walk_always_has_a_foot_on_the_ground_and_a_run_does_not():
    def flying(move):
        return any(not any(move.steps.place(side, i / RATE)[1] for side in (0, 1)) for i in range(RATE))

    assert not flying(MOVES[3]) and flying(MOVES[4])


def test_a_jump_follows_gravity_and_joints_keep_their_length():
    heights = [motion._hop(0.25 + i * 0.05)[0] for i in range(7)]
    falls = [heights[i + 1] - 2 * heights[i] + heights[i - 1] for i in range(1, 6)]
    assert max(falls) < 0 and max(falls) == pytest.approx(min(falls))
    knee = motion.joint((0, 0), (40, 150), 114, 110, -1)
    assert math.hypot(*knee) == pytest.approx(114) and math.hypot(knee[0] - 40, knee[1] - 150) == pytest.approx(110)
