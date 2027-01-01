"""Split-screen comparisons of two videos the owner provided, with its own script, voice and beat."""

import asyncio
import random
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List

from app.modules.autopilot import clips, stories, voice
from app.modules.autopilot.beat import STYLES, make_beat
from app.modules.autopilot.llm import AIError, ask_json
from app.modules.production.captions import CYAN, GOLD, HOOK_SECONDS, Label, Word, build_ass

DIVIDER = 8
HALF = (stories.HEIGHT - DIVIDER) // 2


@dataclass
class Comparison:
    title: str
    hook: str
    description: str
    ending: str
    lines: List[str]
    starts: List[List[float]]  # for each line, where to begin in the top and the bottom video


def parse_comparison(data: Dict[str, Any], durations: List[float]) -> Comparison:
    try:
        lines, starts = [], []
        for scene in data["scenes"]:
            line = str(scene["line"]).strip()
            if line:
                lines.append(line)
                starts.append([
                    max(0.0, min(float(scene[key]), max(0.0, length - 2)))
                    for key, length in zip(("top_start", "bottom_start"), durations)
                ])
        title = str(data["title"]).strip()
    except (KeyError, TypeError, ValueError) as exc:
        raise AIError("The AI's comparison was incomplete.") from exc
    if lines:
        lines[0] = stories.best_hook(data, lines[0])
    words = sum(len(line.split()) for line in lines)
    if not title or not 4 <= len(lines) <= 14 or not 50 <= words <= 160:
        raise AIError(f"The AI's comparison had the wrong length ({len(lines)} scenes, {words} words).")
    return Comparison(
        title[:90], str(data.get("hook") or "")[:40], stories._clean_description(data.get("description")),
        str(data.get("ending") or "")[:30], lines, starts,
    )


async def write_comparison(
    paths: List[Path], durations: List[float], names: List[str], about: str, notes: str
) -> Comparison:
    with tempfile.TemporaryDirectory() as tmp:
        previews = []
        for i, path in enumerate(paths):
            folder = Path(tmp) / str(i)
            folder.mkdir()
            previews.append(await asyncio.to_thread(clips._preview, path, folder, False, clips.MAX_PREVIEW_BYTES // 2))
        return parse_comparison(await ask_json(
            f"The first video is {names[0]} ({durations[0]:.0f} seconds), the second is {names[1]} ({durations[1]:.0f} "
            "seconds). They will play above each other in a vertical short that compares them. "
            + (f"The owner says: {about}. " if about else "")
            + "Write the spoken commentary, 60 to 120 words in 6 to 12 short, punchy sentences, like an excited friend. "
            "Show exactly 3 strong, clean moments where both do the same kind of thing, the best one last, and give each "
            "moment 2 to 4 sentences. The first sentence promises a clear difference. " + stories.HOOK_RULES + " "
            "Say only what the videos really show. For every sentence choose the moment of each video, in seconds from "
            "its start, that shows it best, with both showing the same kind of thing. Use different moments. Nothing "
            "violent beyond a normal game, and suitable for everyone.\n" + notes
            + '\nAnswer with JSON: {"title": under 40 characters, "hook": 2 to 5 words shown on screen, "description": '
            '1 or 2 short sentences without hashtags or links, "ending": 2 or 3 big words not used in the title, '
            '"scenes": [{"line": sentence, "top_start": number, "bottom_start": number}], "hooks": [{"line": sentence, "score": number}]}',
            videos=previews, temperature=0.6,
        ), durations)


def _split(folder: Path, paths: List[Path], durations: List[float], starts: List[List[float]], lengths: List[float]) -> None:
    half = f"scale={stories.WIDTH}:{HALF}:force_original_aspect_ratio=increase,crop={stories.WIDTH}:{HALF},fps=60,setsar=1"
    for i, (begin, seconds) in enumerate(zip(starts, lengths)):
        inputs = []
        for path, start, duration in zip(paths, begin, durations):
            # Never run past the end of a video
            inputs += ["-ss", f"{max(0.0, min(start, duration - seconds - 0.2)):.3f}", "-t", f"{seconds + 1:.3f}", "-i", str(path.resolve())]
        stories._ffmpeg([
            *inputs, "-an", "-filter_complex",
            f"[0:v]{half},tpad=stop_mode=clone:stop_duration=60,pad={stories.WIDTH}:{HALF + DIVIDER}:0:0:0x00E5FF[top];"
            f"[1:v]{half},tpad=stop_mode=clone:stop_duration=60[bottom];[top][bottom]vstack,format=yuv420p[v]",
            "-map", "[v]", "-t", f"{seconds:.3f}", "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", f"part{i}.mp4",
        ], folder)


async def make_comparison_video(
    plan: Comparison, paths: List[Path], durations: List[float], names: List[str], voice_name: str, destination: Path
) -> float:
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        lengths, words = await asyncio.to_thread(voice.narrate, plan.lines, voice_name, folder / "voice.wav")
        spoken = sum(lengths)
        lengths = [*lengths[:-1], lengths[-1] + stories.ENDING_SECONDS]
        total = sum(lengths)
        await asyncio.to_thread(
            make_beat, random.choice(list(STYLES)), total, [min(HOOK_SECONDS, spoken / 2), spoken], folder / "beat.wav"
        )
        labels = [Label(0, total, names[0], 0.06, GOLD), Label(0, spoken, names[1], 0.52, CYAN)]
        ending = Word(spoken, total, plan.ending) if plan.ending else None
        captions = build_ass(words, plan.hook or None, stories.WIDTH, stories.HEIGHT, True, labels, ending) or ""
        (folder / "captions.ass").write_text(captions, encoding="utf-8")
        await asyncio.to_thread(_split, folder, paths, durations, plan.starts, lengths)
        await asyncio.to_thread(stories.join_parts, folder, len(lengths), destination)
    return total
