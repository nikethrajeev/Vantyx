"""Animated stories: directions from the AI always become drawable scenes, and a real video comes out."""

import subprocess

import pytest

from app.core.config import settings

pytest.importorskip("skia")
np = pytest.importorskip("numpy")

from app.modules.autopilot import cartoon, stories, toon  # noqa: E402
from app.modules.autopilot.llm import AIError  # noqa: E402
from app.modules.production.captions import Word  # noqa: E402
from app.modules.production.quality_gate import QualityControlService  # noqa: E402


def scene(line="One plain line of seven words here", **extra):
    return {"line": line, "place": "office", "characters": [{"who": "Leo", "pose": "sad", "emotion": "sad"}], **extra}


def answer(scenes, **extra):
    return {"title": "T", "hook": "H", "description": "D. Who was right?", "mood": "warm", "hashtags": ["a b"], "scenes": scenes, **extra}


def test_odd_directions_become_safe_scenes():
    people = [
        {"who": "Leo", "pose": "flying", "emotion": "hungry", "prop": "phone"}, {"who": "Batman"},
        {"who": "Maya", "pose": "point", "prop": "letter", "enters": True, "talking": True}, {"who": "Mom"},
    ]
    story = cartoon.parse(answer([
        scene(place="forest", weather="rain", night=True), scene(place="the moon", weather="rain"),
        scene(characters=people, close="Maya"), scene(close="Leo", place="street", car="broken"),
        scene(place="street", car="broken", weather="snow"), *[scene()] * 4,
    ]))
    first, second, third, fourth, fifth = story.scenes[:5]
    assert (first.place, first.weather, first.night) == ("forest", "rain", True)
    assert second.place == "forest"  # an unknown place keeps the last one
    leo, maya = third.actors
    assert (leo.pose, leo.emotion, leo.prop) == ("phone", "neutral", "")
    assert (maya.pose, maya.prop, maya.enters, maya.left, maya.talking) == ("hold", "letter", "right", True, True)
    assert third.close == -1  # nobody can be framed while still walking in
    assert (fourth.close, fourth.car) == (0, "") and (fifth.car, fifth.weather) == ("broken", "snow")
    assert (story.kind, story.mood, story.hashtags) == ("animated", "warm", ["ab"])


def test_unusable_stories_are_refused():
    with pytest.raises(AIError, match="wrong length"):
        cartoon.parse(answer([scene()] * 3))
    with pytest.raises(AIError, match="nobody"):
        cartoon.parse(answer([scene(characters=[])] * 9))
    with pytest.raises(AIError, match="incomplete"):
        cartoon.parse({"title": "x"})


async def test_the_writer_gets_another_chance(monkeypatch):
    answers = [{"scenes": []}, answer([scene()] * 9, title="One Dollar Evicted Me"), answer([scene()] * 9)]

    async def ask(prompt, **kwargs):
        assert "Already used" in prompt and "Mr. Grump" in prompt
        return answers.pop(0)

    monkeypatch.setattr(cartoon, "ask_json", ask)
    assert (await stories.write_story("animated", "", ["old", "Evicted Over One Dollar"])).title == "T"


def test_everything_in_the_cast_can_be_drawn():
    import skia

    surface = skia.Surface(toon.WIDTH, toon.HEIGHT)
    looks = [look for _, look in cartoon.CAST.values()]
    for i, place in enumerate(toon.PLACES):
        for j, pose in enumerate(toon.POSES[i % 2 :: 2]):
            emotion = toon.EMOTIONS[(i + j) % len(toon.EMOTIONS)]
            actors = [
                toon.Actor(looks[(i + j) % 8], 0.27, pose, emotion, talking=True, prop=cartoon.PROPS[j % 7]),
                toon.Actor(looks[(i * 3 + j) % 8], 0.76, "idle", emotion, left=True, enters="right"),
            ]
            toon.draw_scene(surface.getCanvas(), toon.Scene(place, actors, night=bool(j % 2)), 0.4, 2, 0.6)
    assert np.asarray(surface.makeImageSnapshot()).std() > 20


async def test_a_short_cartoon_is_finished(monkeypatch, tmp_path):
    def narrate(lines, voice, destination):
        subprocess.run(
            [settings.get_ffmpeg_executable(), "-y", "-f", "lavfi", "-i", "sine=duration=14.4:sample_rate=24000", "-ac", "1", str(destination)],
            capture_output=True, check=True,
        )
        return [1.6] * 9, [Word(0, 1, "Hello")]

    monkeypatch.setattr(cartoon.voice, "narrate", narrate)
    monkeypatch.setattr(toon, "FPS", 30)
    story = cartoon.parse(answer([scene()] * 9))
    length = await stories.make_story_video(story, "", tmp_path / "toon.mp4")
    report = QualityControlService.inspect_media_file(str(tmp_path / "toon.mp4"))
    assert report.is_valid, report.rejection_reasons
    assert report.duration_seconds == pytest.approx(length, abs=0.1) and length == pytest.approx(15.2, abs=0.05)


def test_every_story_starts_somewhere_else_and_the_old_plot_is_refused():
    prompts = {cartoon._prompt("", [], "") for _ in range(20)}
    assert len(prompts) > 15 and not any("ten minutes" in p for p in prompts)
    lines = [line.strip() for line in cartoon.USED_UP.split("/")]
    with pytest.raises(AIError, match="repeated"):
        cartoon.parse(answer([scene(line) for line in lines]))
