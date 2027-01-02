"""Crazy true stories: writing, checking, speaking and filming them."""

import base64
import io
import wave

import pytest

np = pytest.importorskip("numpy")
skia = pytest.importorskip("skia")

from app.core.config import settings  # noqa: E402
from app.modules.autopilot import crazy, paper, places, speech, stage  # noqa: E402
from app.modules.autopilot.llm import AIError  # noqa: E402
from app.modules.autopilot.sources import Material  # noqa: E402

ITEMS = [Material("Lemon juice bandit", "A man robbed two banks.", "Wikipedia")]


COUNT = iter(range(10**6))


def shot(line="", speaker="narrator", **more):
    line = line or f"This man robbed the big bank {next(COUNT)}"
    return {"line": line, "speaker": speaker, "place": "city street", "shot": "wide", "thing": "", "effect": "", "sign": "",
            "people": [{"id": "Robber", "pose": "run", "mood": "smug", "holds": "💰"}], **more}


def answer(shots, **more):
    person = {"outfit": "jacket", "color": "brown", "hair": "messy", "hair_color": "ginger", "extras": ["stubble", "wings"],
              "body": "wide", "voice": "funny man", "acting": "goofy"}
    return {"item": 1, "title": "He wore lemon juice", "description": "Would you?", "hashtags": ["#Fun ny"], "mood": "sneaky",
            "people": [{"id": "Robber", **person}, {"id": "cop", **person, "outfit": "police"}, {"id": "friend", **person}], "shots": shots, **more}


def test_directions_become_shots():
    story = crazy.parse(answer([shot() for _ in range(12)] + [shot("(Robber) Me?", "robber", shot="thing", people=[]), shot("It was old", shot="card", sign="")]), ITEMS)
    first, reply, card = story.scenes[0], story.scenes[12], story.scenes[13]
    assert first.roles[0].holds == "💰" and first.roles[0].person.extras == ("stubble",)
    assert reply.line == "Me?"  # the name in front is never read aloud
    assert reply.shot == "close" and reply.roles[0].who == "robber"  # a speaker is always seen
    assert card.shot == "wide"  # a card without words makes no sense
    assert story.voices == {"robber": ("Puck", "goofy")} and story.mood == "sneaky" and story.hashtags == ["Funny"]


@pytest.mark.parametrize("bad", [
    {"title": "x"}, answer([shot() for _ in range(3)]), answer([shot("word " * 20)] * 12), answer([shot("I am a robber", "robber")] * 14),
    answer([shot() for _ in range(12)] + [shot("Hi", n) for n in ("robber", "cop", "friend")]), answer([shot() for _ in range(14)], item=7),
])
def test_unusable_stories_are_refused(bad):
    with pytest.raises(AIError):
        crazy.parse(bad, ITEMS)


async def test_the_editor_notices_repeated_lines(monkeypatch):
    async def ask(prompt, **_):
        return {"wrong": [], "weak": [{"problem": "No ending.", "fix": "Say how it ended."}]}

    monkeypatch.setattr(crazy, "ask_json", ask)
    story = crazy.parse(answer([shot() for _ in range(12)] + [shot("Oh no"), shot("Oh no!")]), ITEMS)
    found = await crazy.complaints(story, ITEMS[0])
    assert "No ending" in found[0] and sum("said twice" in f for f in found) == 2


def test_only_objects_are_used_as_things():
    assert crazy._emoji("🍋") == "🍋" and crazy._emoji("🏦") == "🏦"
    assert not any(crazy._emoji(x) for x in ("😀", "👮", "🤷", "bank", "", None, "7"))


async def test_untrue_lines_are_repaired_instead_of_starting_over(monkeypatch):
    asked = []

    async def ask(prompt, **_):
        asked.append(prompt)
        if prompt.startswith("You are the strict editor"):
            return {"wrong": [{"claim": "He flew", "why": "no"}]} if "He flew" in prompt else {"wrong": []}
        if prompt.startswith("This short film script"):
            return {"shots": [shot() for _ in range(14)]}
        return answer([shot() for _ in range(13)] + [shot("He flew")])

    async def found(avoid, wanted=14):
        return ITEMS

    monkeypatch.setattr(crazy, "ask_json", ask)
    monkeypatch.setattr(crazy, "material", found)
    story = await crazy.write("", [])
    assert len(asked) == 4 and story.title == "He wore lemon juice" and "He flew" not in story.lines


# ---------------- voices ----------------

def recording(seconds, pause=0.5):
    parts = []
    for s in seconds:
        t = np.arange(int(s * speech.RATE)) / speech.RATE
        parts += [0.5 * np.sin(2 * np.pi * 200 * t), np.zeros(int(pause * speech.RATE))]
    return np.concatenate(parts).astype(np.float32)


def test_a_recording_is_cut_at_its_pauses():
    lines = ["This is the first line", "No", "And the last one"]
    parts = speech.split(recording([1.2, 0.3, 0.9]), lines)
    assert [round(len(p) / speech.RATE, 1) for p in parts] == [1.3, 0.4, 1.0]
    with pytest.raises(speech.SpeechError):
        speech.split(recording([1.2, 0.3]), lines)
    with pytest.raises(speech.SpeechError):
        speech.split(recording([0.1, 1.0]), ["A very long first line that takes time", "No"])


def test_narrator_and_characters_are_asked_for_properly(monkeypatch):
    sent = []

    class Answer:
        status_code, text = 200, ""

        def __init__(self, body):
            self.body = body

        def json(self):
            return self.body

    class Client:
        def __init__(self, **_): ...
        def __enter__(self): return self
        def __exit__(self, *_): ...

        def get(self, url, **_):
            return Answer({"voices": [{"id": "voice_9", "display_name": "Mako"}]})

        def post(self, url, json, **_):
            sent.append(json)
            sound = io.BytesIO()
            with wave.open(sound, "wb") as f:
                f.setparams((1, 2, speech.RATE, 0, "NONE", ""))
                f.writeframes((recording([0.6, 0.6]) * 32767).astype("<i2").tobytes())
            data = base64.b64encode(sound.getvalue()).decode()
            return Answer({"steps": [{"type": "model_output", "content": [{"type": "audio", "data": data}]}]})

    monkeypatch.setattr(speech.httpx, "Client", Client)
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "k")
    assert len(speech.speak([speech.Turn("Hello there", "Narrator", "Mako", "warm"), speech.Turn("Bye then", "Narrator", "Mako", "warm")])) == 2
    speech.speak([speech.Turn("Hello there", "a", "Puck", "goofy"), speech.Turn("Bye then", "b", "Kore", "dry")])
    alone, pair = sent
    assert alone["generation_config"]["speech_config"] == [{"voice": "voice_9"}] and speech.PAUSE in alone["input"][0]["content"][0]["text"]
    assert pair["generation_config"]["speech_config"]["speakers"] == [{"speaker": "a", "voice": "Puck"}, {"speaker": "b", "voice": "Kore"}]
    assert not pair["input"][0]["content"][-1]["text"].endswith(speech.PAUSE)


# ---------------- pictures ----------------

@pytest.fixture
def scenery(tmp_path):
    photo = np.full((64, 128, 3), 140, np.uint8)
    file = str(tmp_path / "place.png")
    places.look(photo, 0, 0, 80).save(file, skia.kPNG)
    return dict.fromkeys(places.PLACES, file)


def test_everyone_and_everything_can_be_drawn(scenery, monkeypatch):
    monkeypatch.setattr(stage, "_places", scenery)
    c = skia.Surface(108, 192).getCanvas()
    c.scale(0.1, 0.1)
    hairs, outfits, moods = list(paper.HAIRS), list(paper.OUTFITS), list(paper.MOOD)
    for i in range(16):
        person = paper.Person(outfits[i % 13], list(paper.COLORS.values())[i % 14], hairs[i], 0xFF5A3420, paper.EXTRAS[i % 5 :])
        role = stage.Role("a", person, crazy.POSES[i % 13], moods[i % len(moods)], "🍋" if i % 2 else "")
        s = stage.Shot("He did WHAT?", "beach", crazy.SHOTS[i % 6], [role] * (1 + i % 3), "a", "🍌", "BANK", (*stage.EFFECTS, "")[i % 11])
        for u in (0.02, 0.5, 1.2):
            stage.frame(c, s, u, 1.5, 1.0, {"a": 0.5})


def test_a_film_is_finished(scenery, monkeypatch, tmp_path):
    monkeypatch.setattr(stage, "OUT", (270, 480))
    role = stage.Role("a", paper.Person())
    shots = [stage.Shot("Hello THERE", "beach", roles=[role], speaker="a"), stage.Shot("Bye", "beach", "thing", thing="🍋")]
    voices = [recording([0.4], 0.1), recording([0.3], 0.1)]
    length = stage.film(tmp_path, shots, voices, "funny", tmp_path / "film.mp4", places=scenery, workers=1)
    assert length == pytest.approx(2.7, abs=0.1) and (tmp_path / "film.mp4").stat().st_size > 10_000


def test_captions_show_a_few_words_at_a_time():
    assert stage.groups("This man robbed TWO BANKS") == ["This man", "robbed", "TWO BANKS"]
