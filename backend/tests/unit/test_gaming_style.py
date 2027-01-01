"""The gaming look: beat, Google's voice, captions, counters and fact order."""

import base64
import io
import wave

import httpx
import pytest

from app.core.config import settings
from app.modules.autopilot import audit, beat, stories, voice
from app.modules.autopilot.llm import AIError
from app.modules.production.captions import Label, Word, build_ass


@pytest.mark.parametrize("style", list(beat.STYLES))
def test_the_beat_is_exactly_as_long_as_asked(style, tmp_path):
    np = pytest.importorskip("numpy")
    beat.make_beat(style, 12.5, [3.0, 11.9], tmp_path / "beat.wav")
    with wave.open(str(tmp_path / "beat.wav")) as f:
        assert f.getnframes() / f.getframerate() == pytest.approx(12.5, abs=0.01)
        sound = np.frombuffer(f.readframes(f.getnframes()), dtype="<i2")
    assert 0.8 < np.abs(sound).max() / 32768 < 0.95 and abs(int(sound[-1])) < 50


def heard(text, step=0.5):
    return [Word(i * step, i * step + 0.4, w) for i, w in enumerate(text.split())]


def test_the_scripts_own_words_get_the_recorded_times():
    lines = ["Rockstar built it.", "Nobody saw GTA coming!"]
    lengths, words = voice.align(lines, heard("rockstar built it nobody saw gee coming"), 4.0)
    assert [w.text for w in words] == "Rockstar built it. Nobody saw GTA coming!".split()
    assert words[3].start == 1.5 and words[4].start < words[5].start < words[6].start
    assert lengths == [1.5, 2.5]
    with pytest.raises(RuntimeError):
        voice.align(lines, heard("something else entirely was said here"), 4.0)


def test_puck_uses_one_request_and_falls_back(monkeypatch, tmp_path):
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as f:
        f.setparams((1, 2, 24000, 0, "NONE", ""))
        f.writeframes(b"\0\0" * 24000 * 2)
    asked = []

    def post(url, json, **kwargs):
        asked.append(json)
        if len(asked) == 1:
            return httpx.Response(429)
        audio = {"type": "audio", "data": base64.b64encode(buffer.getvalue()).decode()}
        return httpx.Response(200, json={"steps": [{"type": "model_output", "content": [audio]}]})

    monkeypatch.setattr(settings, "GEMINI_API_KEY", "k")
    monkeypatch.setattr(voice.httpx, "post", post)
    monkeypatch.setattr(voice, "transcribe_words", lambda *a: heard("one two three", 0.6))
    lengths, words = voice.narrate(["One two", "three"], "puck", tmp_path / "v.wav")
    assert lengths == [1.2, pytest.approx(0.8)] and len(asked) == 2
    assert asked[1]["input"][0]["content"][0]["text"] == "One two three"
    assert asked[1]["generation_config"]["speech_config"] == [{"voice": "Puck"}]

    pytest.importorskip("numpy")
    monkeypatch.setattr(voice, "transcribe_words", lambda *a: [])
    used = []

    def speak(line, name, speed):
        import numpy as np

        used.append(name)
        return np.ones(24000, dtype=np.float32) * 0.1, 24000

    monkeypatch.setattr(voice, "_speak", speak)
    voice.narrate(["One two", "three"], "puck", tmp_path / "v.wav")
    assert used == [voice.DEFAULT_VOICE] * 2


def test_gaming_captions_keep_their_style_codes():
    ass = build_ass(
        heard("look at this jump"), "Hook", 1080, 1920, gaming=True,
        labels=[Label(3, 6, "Fact #1", 0.11)], ending=Word(6, 7, "wild map"),
    )
    assert "AT THIS" in ass and "FACT #1" in ass and "WILD MAP" in ass
    assert "\\C&" not in ass and "\\FSCX" not in ass
    captions = [line for line in ass.splitlines() if ",Caption," in line and line.startswith("Dialogue")]
    assert len(captions) == 4 and "JUMP" not in captions[2]  # three words at a time


def test_counters_follow_the_facts_and_leave_room_for_the_hook():
    labels = stories.fact_labels([0, 1, 1, 2, 3], [2, 2, 2, 3, 3])
    assert [(x.text, x.start, x.end) for x in labels] == [("Fact #1", 3.0, 6), ("Fact #2", 6, 9), ("Fact #3", 9, 12)]
    assert stories.fact_labels([], [2, 2]) == []


def test_a_wrong_order_or_repeated_word_is_dropped():
    def story(parts, ending):
        scenes = [{"line": "word " * 12, "shots": ["city"], "part": p} for p in parts]
        data = {"title": "GTA Map Secrets", "hook": "H", "scenes": scenes, "ending": ending}
        return stories.parse_story("topic", data, [])

    good = story([0, 1, 1, 2, 3], "Insane detail")
    assert good.parts == [0, 1, 1, 2, 3] and good.ending == "Insane detail"
    bad = story([0, 2, 1, 3, 3], "Map madness")
    assert bad.parts == [] and bad.ending == ""


def test_the_strongest_honest_hook_wins():
    hooks = [
        {"line": "Hey guys, today we look at GTA police", "score": 95},
        {"line": "GTA 6 cops do one thing GTA 5 never could", "score": 82},
        {"line": "This line is far too long to be a good opening for any short video about a game", "score": 90},
        {"line": "Wow GTA", "score": 99},
    ]
    assert stories.best_hook({"hooks": hooks}, "old") == hooks[1]["line"]
    assert stories.best_hook({"hooks": [{"line": "GTA 6 has some police cars", "score": 30}]}, "old") == "old"
    assert stories.best_hook({}, "old") == stories.best_hook({"hooks": ["broken"]}, "old") == "old"


async def test_a_finished_video_is_checked_every_second(monkeypatch, tmp_path):
    import subprocess

    video = tmp_path / "v.mp4"
    subprocess.run(
        [settings.get_ffmpeg_executable(), "-y", "-f", "lavfi", "-i", "testsrc2=size=540x960:rate=30:duration=20",
         "-pix_fmt", "yuv420p", str(video)], capture_output=True, check=True,
    )
    answers = [{"faults": []}, {"faults": [{"second": 7, "what": "another channel's watermark"}]}, AIError("busy")]
    seen = []

    async def ask(prompt, images=(), **kwargs):
        seen.append(images)
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(audit, "ask_json", ask)
    await audit.check(video)
    assert len(seen[0]) == 2 and all(jpeg[:3] == b"\xff\xd8\xff" and len(jpeg) > 5000 for _, jpeg in seen[0])
    with pytest.raises(audit.AuditError, match="watermark at 7s"):
        await audit.check(video)
    await audit.check(video)  # a busy AI never blocks a video
