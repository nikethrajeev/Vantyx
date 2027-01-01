"""Turns cartoon scenes into a finished vertical video with voice, music and captions."""

import os
import subprocess
import wave
from concurrent.futures import ProcessPoolExecutor
from multiprocessing import get_context
from pathlib import Path
from typing import List, Optional, Tuple

from app.core.config import settings
from app.modules.autopilot import beat, toon
from app.modules.production.captions import Word, build_ass

TAIL_SECONDS = 0.8


def _loudness(voice: Path, frames: int) -> List[float]:
    """How far the mouth opens in every frame, taken from the recorded voice."""
    import numpy as np

    with wave.open(str(voice)) as f:
        rate = f.getframerate()
        sound = np.abs(np.frombuffer(f.readframes(f.getnframes()), dtype="<i2").astype(np.float32)) / 32768
    step = rate / toon.FPS
    level = np.array([
        sound[int(i * step) : int((i + 1) * step)].mean() if int(i * step) < len(sound) else 0.0 for i in range(frames)
    ])
    return [float(v) for v in np.clip(level / max(1e-6, float(np.percentile(level, 92))), 0, 1)]


def _film(job: Tuple[str, toon.Scene, float, List[float], str]) -> str:
    """Draw one scene. Runs in its own process."""
    import numpy as np
    import skia

    encoder, scene, length, mouths, target = job
    surface = skia.Surface(toon.WIDTH, toon.HEIGHT)
    info = skia.ImageInfo.Make(toon.WIDTH, toon.HEIGHT, skia.kBGRA_8888_ColorType, skia.kPremul_AlphaType)
    pixels = np.zeros((toon.HEIGHT, toon.WIDTH, 4), np.uint8)
    process = subprocess.Popen(
        [encoder, "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "bgra", "-s", f"{toon.WIDTH}x{toon.HEIGHT}",
         "-r", str(toon.FPS), "-i", "-", "-c:v", "libx264", "-preset", "veryfast", "-crf", "14", "-pix_fmt", "yuv420p", target],
        stdin=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    for i, mouth in enumerate(mouths):
        toon.draw_scene(surface.getCanvas(), scene, i / toon.FPS, length, mouth)
        surface.readPixels(info, pixels)
        process.stdin.write(pixels.tobytes())
    _, problem = process.communicate()
    if process.returncode:
        raise RuntimeError(f"Drawing a scene failed: {problem.decode(errors='replace')[-300:]}")
    return target


def animate(
    folder: Path, scenes: List[toon.Scene], lengths: List[float], words: List[Word], hook: Optional[str], mood: str,
    destination: Path, workers: Optional[int] = None,
) -> float:
    """`folder` must hold voice.wav. Returns the length of the finished video."""
    encoder = settings.get_ffmpeg_executable()
    lengths = [*lengths[:-1], lengths[-1] + TAIL_SECONDS]
    total = sum(lengths)
    marks, now = [0], 0.0
    for length in lengths:  # whole frames, so that the scenes never drift away from the voice
        now += length
        marks.append(round(now * toon.FPS))
    mouths = _loudness(folder / "voice.wav", marks[-1])
    jobs = [
        (encoder, scene, lengths[i], mouths[marks[i] : marks[i + 1]], str((folder / f"part{i}.mp4").resolve()))
        for i, scene in enumerate(scenes)
    ]
    with ProcessPoolExecutor(max_workers=workers or max(1, min(6, (os.cpu_count() or 2))), mp_context=get_context("spawn")) as pool:
        list(pool.map(_film, jobs))
    beat.make_story_music(mood, total, folder / "music.wav")
    (folder / "captions.ass").write_text(
        build_ass(words, hook, toon.WIDTH, toon.HEIGHT, gaming=True) or "", encoding="utf-8"
    )
    (folder / "parts.txt").write_text("".join(f"file part{i}.mp4\n" for i in range(len(jobs))))
    for _ in range(2):  # the encoder has crashed once without a reason, and worked the next time
        result = subprocess.run(
            [encoder, "-y", "-loglevel", "error", "-f", "concat", "-i", "parts.txt", "-i", "voice.wav", "-i", "music.wav",
             "-filter_complex",
             "[0:v]ass=captions.ass[v];"
             f"[1:a]aresample=48000,aformat=channel_layouts=stereo,apad=pad_dur={TAIL_SECONDS + 1},asplit[voice][key];"
             "[2:a]aresample=48000,volume=0.35[music];"
             "[music][key]sidechaincompress=threshold=0.03:ratio=3:attack=20:release=300[quiet];"
             "[voice][quiet]amix=inputs=2:duration=first:normalize=0,loudnorm=I=-14:TP=-1.5:LRA=11[a]",
             "-map", "[v]", "-map", "[a]", "-t", f"{marks[-1] / toon.FPS:.3f}", "-c:v", "libx264", "-preset", "fast", "-crf", "19",
             "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-movflags", "+faststart",
             str(destination.resolve())],
            cwd=folder, capture_output=True, text=True, timeout=900, stdin=subprocess.DEVNULL,
        )
        if not result.returncode:
            break
    if result.returncode:
        raise RuntimeError(f"Finishing the animation failed ({result.returncode}): {result.stderr[-300:]}")
    return marks[-1] / toon.FPS
