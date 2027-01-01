"""Background music made from scratch, so nobody else can claim it. Needs only numpy."""

import wave
from pathlib import Path
from typing import List

RATE = 44100
STYLES = {"phonk": 136, "synthwave": 118}  # beats per minute
STORY_MOODS = {"playful": (0, 4, 7, 9), "tense": (0, 3, 7, 8), "warm": (0, 4, 7, 11)}


def _tone(np, frequency: float, seconds: float, shape: str = "sine"):
    t = np.arange(int(seconds * RATE)) / RATE
    phase = frequency * t
    if shape == "saw":
        return 2 * (phase % 1) - 1
    if shape == "square":
        return np.sign(np.sin(2 * np.pi * phase))
    return np.sin(2 * np.pi * phase)


def _fade(np, sound, speed: float):
    """Let a sound die away, and end at exactly zero so it never clicks."""
    t = np.arange(len(sound)) / RATE
    tail = min(len(sound), RATE // 100)
    out = sound * np.exp(-t * speed)
    out[-tail:] *= np.linspace(1, 0, tail)
    return out


def _smooth(np, sound, width: int):
    return np.convolve(sound, np.ones(width) / width, mode="same")


def _note(semitones: int, base: float = 55.0) -> float:
    return base * 2 ** (semitones / 12)


def _drum(np, start: float, end: float, seconds: float, speed: float):
    """A falling tone: a kick when short, an impact boom when long."""
    t = np.arange(int(seconds * RATE)) / RATE
    frequency = end + (start - end) * np.exp(-t * speed)
    return _fade(np, np.sin(2 * np.pi * np.cumsum(frequency) / RATE), 3.2 / seconds)


def make_beat(style: str, seconds: float, drops: List[float], destination: Path) -> None:
    """Write a stereo WAV. `drops` are the moments that get an impact boom."""
    import numpy as np

    noise = np.random.default_rng(7)
    step = 60 / STYLES[style] / 4  # one sixteenth note
    left = np.zeros(int((seconds + 3) * RATE), dtype=np.float64)
    right = left.copy()

    def play(sound, when: float, volume: float, side: float = 0.0) -> None:
        at = int(when * RATE)
        end = min(len(left), at + len(sound))
        if end > at >= 0:
            left[at:end] += sound[: end - at] * volume * (1 - max(0, side))
            right[at:end] += sound[: end - at] * volume * (1 + min(0, side))

    kick = _drum(np, 150, 48, 0.28, 32)
    hat = _fade(np, np.diff(noise.normal(size=int(0.05 * RATE)), prepend=0), 90) * 0.4
    clap = _fade(np, _smooth(np, noise.normal(size=int(0.2 * RATE)), 4), 26)
    boom = _drum(np, 95, 30, 1.6, 5) + _smooth(np, _fade(np, noise.normal(size=int(1.6 * RATE)), 5), 60) * 1.5

    if style == "phonk":
        bass = {n: np.tanh(_fade(np, _tone(np, _note(n), step * 3.6), 4) * 3) for n in (0, -2, 3, -4)}
        bell = {
            n: _fade(np, _tone(np, _note(n, 440), step * 1.8, "square") + _tone(np, _note(n, 440) * 1.48, step * 1.8, "square"), 16)
            for n in (0, 3, 5, 7, 10)
        }
        melody = [0, None, 0, 3, None, 0, None, 7, 5, None, 3, None, 0, None, 10, None]
        roots, kicks = [0, 0, -4, -2], (0, 6, 8, 14)
    else:
        bass = {n: _smooth(np, _fade(np, _tone(np, _note(n), step * 0.95, "saw"), 7), 24) for n in (0, -4, 3, -2)}
        pads = {
            n: sum(_smooth(np, _tone(np, _note(n + k, 220), step * 16, "saw"), 40) for k in (0, 7, 12)) for n in (0, -4, 3, -2)
        }
        for pad in pads.values():
            edge = int(0.12 * RATE)
            pad[:edge] *= np.linspace(0, 1, edge)
            pad[-edge:] *= np.linspace(1, 0, edge)
        lead = {n: _smooth(np, _fade(np, _tone(np, _note(n, 440), step * 2, "saw"), 9), 12) for n in (0, 3, 7, 10, 12)}
        melody = [0, None, 7, None, 12, None, 7, 3, None, 0, None, 7, 10, None, 7, None]
        roots, kicks = [0, -4, 3, -2], (0, 4, 8, 12)

    for index in range(int(seconds / step) + 1):
        when, place = index * step, index % 16
        root = roots[index // 16 % 4]
        if place in kicks:
            play(kick, when, 0.85)
        if place in (4, 12):
            play(clap, when, 0.5)
        if place % 2 == 0:
            play(hat, when, 0.35 if place % 4 else 0.2, 0.3 if place % 4 else -0.3)
        note = melody[place]
        if style == "phonk":
            if place in (0, 6, 10):
                play(bass[root], when, 0.5)
            if note is not None and index >= 16:  # let the first words stand alone
                play(bell[note], when, 0.09, 0.25)
        else:
            play(bass[root], when, 0.55)
            if place == 0:
                play(pads[root], when, 0.07)
            if note is not None and index >= 16:
                play(lead[note], when, 0.16, -0.25)
    for drop in drops:
        play(boom, max(0.0, drop), 1.1)

    mix = np.stack([left, right], axis=1)[: int(seconds * RATE)]
    ending = min(len(mix), int(0.6 * RATE))
    mix[-ending:] *= np.linspace(1, 0, ending)[:, None]
    mix = np.tanh(mix * 0.9)
    mix *= 0.9 / max(1e-6, np.abs(mix).max())
    with wave.open(str(destination), "wb") as f:
        f.setnchannels(2)
        f.setsampwidth(2)
        f.setframerate(RATE)
        f.writeframes((mix * 32767).astype("<i2").tobytes())


def make_story_music(mood: str, seconds: float, destination: Path) -> None:
    """Soft plucked notes over a low pad, quiet enough to talk over."""
    import numpy as np

    steps = STORY_MOODS[mood]
    beat = 60 / (84 if mood == "tense" else 104)
    mix = np.zeros((int((seconds + 3) * RATE), 2))
    roots = (0, -3, -5, -7) if mood != "tense" else (0, 0, -4, -5)

    def play(sound, when: float, volume: float, side: float) -> None:
        at = int(when * RATE)
        end = min(len(mix), at + len(sound))
        if end > at:
            mix[at:end, 0] += sound[: end - at] * volume * (1 - side)
            mix[at:end, 1] += sound[: end - at] * volume * (1 + side)

    def pluck(semitones: int, length: float, speed: float):
        tone = _tone(np, _note(semitones, 220), length) + 0.35 * _tone(np, _note(semitones, 440), length)
        return _fade(np, tone + 0.12 * _tone(np, _note(semitones, 660), length), speed)

    pattern = (0, 2, 1, 3, 2, 1, 3, 2)
    for index in range(int(seconds / beat * 2) + 1):
        bar = index // 8
        root = roots[bar % 4]
        when = index * beat / 2
        if mood != "tense" or index % 2 == 0:
            play(pluck(root + steps[pattern[index % 8]] + (12 if index % 8 in (3, 6) else 0), 1.2, 4.5), when, 0.16, 0.3 if index % 2 else -0.3)
        if index % 8 == 0:
            pad = sum(_tone(np, _note(root + k, 110), beat * 4.2) for k in steps[:3])
            edge = int(0.4 * RATE)
            pad[:edge] *= np.linspace(0, 1, edge)
            pad[-edge:] *= np.linspace(1, 0, edge)
            play(pad, when, 0.055, 0.0)
    mix = mix[: int(seconds * RATE)]
    ending = min(len(mix), RATE)
    mix[-ending:] *= np.linspace(1, 0, ending)[:, None]
    mix *= 0.8 / max(1e-6, np.abs(mix).max())
    with wave.open(str(destination), "wb") as f:
        f.setnchannels(2)
        f.setsampwidth(2)
        f.setframerate(RATE)
        f.writeframes((mix * 32767).astype("<i2").tobytes())
