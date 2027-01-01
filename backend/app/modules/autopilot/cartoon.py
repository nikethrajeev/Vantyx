"""Writes animated stories for a fixed cast, and directs them scene by scene."""

import asyncio
import tempfile
from pathlib import Path
from typing import Any, Dict, List

from app.modules.autopilot import animate, toon, voice
from app.modules.autopilot.beat import STORY_MOODS
from app.modules.autopilot.llm import AIError, ask_json
from app.modules.autopilot.stories import HOOK_RULES, Story, _clean_description, best_hook
from app.modules.autopilot.toon import Actor, Look, Scene

# The same faces in every video, so that viewers get to know them
CAST: Dict[str, tuple] = {
    "Leo": ("the young man who usually tells the story", Look("tan", "black", "spiky", "blue", "gray")),
    "Mr. Grump": ("a bald, angry man in a suit: boss, landlord, rich man or lawyer", Look("light", "brown", "bald", "gray", "black", glasses=True, suit=True)),
    "Grandpa Joe": ("a kind old man with a white beard", Look("light", "white", "short", "green", "brown", beard=True)),
    "Maya": ("a young woman: sister, wife, friend or colleague", Look("brown", "black", "long", "pink", "blue", lashes=True, size=0.95)),
    "Mom": ("a middle-aged woman: mother, aunt or neighbour", Look("tan", "brown", "bun", "purple", "gray", lashes=True, size=0.96)),
    "Rex": ("a smug young man: rival, bad brother or fake friend", Look("light", "red", "curly", "orange", "blue")),
    "Mrs. Stone": ("an elegant older woman: stepmother, judge or millionaire", Look("light", "gray", "bun", "red", "black", glasses=True, lashes=True)),
    "Kid": ("a child of about eight", Look("tan", "brown", "short", "yellow", "blue", size=0.72)),
}
PROPS = ("phone", "letter", "box", "money", "key", "flowers", "book")
EXAMPLE = (
    "My boss fired me for being ten minutes late. / He never asked me why. / That morning, I saw an old man stuck in the "
    "rain with a broken car. / So I stopped, and I fixed it. / He asked for my name, smiled, and left. / That night, my "
    "phone rang. / Come back to the office. Now. / I walked in, and my boss was shaking. / The old man was standing right "
    "behind him. / He owned the whole company. / He pointed at me and said, meet your new manager. / Then he looked at my "
    "boss. And you? You are ten minutes too late."
)


def _prompt(topic: str, avoid: List[str], notes: str) -> str:
    cast = "\n".join(f"- {name}: {role}" for name, (role, _) in CAST.items())
    return "\n".join(filter(None, [
        "Write and direct an original animated short story of 30 to 45 seconds for everyone. One narrator reads it aloud.",
        f"The channel is about: {topic}." if topic else "",
        "This story was loved by the owner. Match its quality and rhythm, but never its plot:\n" + EXAMPLE,
        "What makes it work: an unfair start, a mystery in the middle, every line moves the story, short plain sentences, "
        "and a last line that turns something from the beginning around. Everything must make sense when watched once.",
        'First invent 5 very different plots in "ideas", each with a "score" from 0 to 100 for surprise, clear logic and a '
        "satisfying last line. Then write only the best one.",
        "Use 10 to 13 scenes and 75 to 110 words in total. Each scene is one spoken line of 3 to 14 words. Invent "
        "everything. No real people or brands, no gore, hate or sexual content. Never name the characters aloud; say 'my "
        "boss' or 'the old man'.",
        "CHARACTERS. Each keeps one role through the whole story:\n" + cast,
        f"PLACES: {', '.join(toon.PLACES)}. Use 2 to 4 of them, and only these.",
        f"POSES: {', '.join(toon.POSES)}. EMOTIONS: {', '.join(toon.EMOTIONS)}. PROPS for the pose 'hold': {', '.join(PROPS)}.",
        "The picture must show exactly what the line says. Show only characters who are in the line or react to it, at "
        'most 2. Change pose, emotion or view in every scene. Use "close" on strong feelings, at most 4 times. Set '
        '"talking" for a character whose own words are spoken. Use "enters" only when someone arrives. "car" belongs to '
        "the street only. " + HOOK_RULES.replace("End the script with a short question that people will want to argue about in the comments.", ""),
        "Popular Shorts and results, for ideas only:\n" + notes if notes else "",
        "Already used, so make something clearly different: " + "; ".join(avoid[:40]) if avoid else "",
        'Answer with JSON: {"ideas": [{"plot": text, "score": number}], "title": under 40 characters, makes people curious, '
        '"hook": 2 to 4 words shown at the start, "description": 1 or 2 short sentences that do not give away the ending, '
        'then a question for the comments, "mood": "playful", "warm" or "tense", "hashtags": [3 to 5 single words], '
        '"hooks": [{"line": text, "score": number}], "scenes": [{"line": text, "place": place, "night": true or false, '
        '"weather": "", "rain" or "snow", "car": "", "parked" or "broken", "close": character or "", "characters": '
        '[{"who": character, "pose": pose, "emotion": emotion, "talking": true or false, "prop": prop or "", "enters": '
        'true or false}]}]}',
    ]))


def _scene(raw: Dict[str, Any], before: str) -> Scene:
    """Turn the AI's directions into something that can always be drawn."""
    def pick(value: Any, allowed, fallback: str) -> str:
        return value if value in allowed else fallback

    people = [p for p in raw.get("characters") or [] if isinstance(p, dict) and p.get("who") in CAST][:2]
    if not people:
        raise AIError("A scene has nobody in it.")
    actors = []
    for i, person in enumerate(people):
        right = i == 1
        pose, prop = pick(person.get("pose"), toon.POSES, "idle"), pick(person.get("prop"), PROPS, "")
        if prop == "phone":
            pose, prop = "phone", ""
        elif prop and pose not in ("hold", "wave"):
            pose = "hold"
        elif pose == "hold" and not prop:
            pose = "idle"
        actors.append(Actor(
            CAST[person["who"]][1], 0.5 if len(people) == 1 else 0.76 if right else 0.27, pose,
            pick(person.get("emotion"), toon.EMOTIONS, "neutral"), left=right, talking=bool(person.get("talking")),
            prop=prop, enters=("right" if right else "left") if person.get("enters") is True else "",
        ))
    names = [p["who"] for p in people]
    place = pick(raw.get("place"), toon.PLACES, before)
    close = names.index(raw["close"]) if raw.get("close") in names else -1
    if actors[close].enters:
        close = -1
    outside = place in ("street", "house", "forest")
    return Scene(
        place, actors, night=raw.get("night") is True, close=close,
        weather=pick(raw.get("weather"), ("rain", "snow"), "") if outside else "",
        car=pick(raw.get("car"), ("parked", "broken"), "") if place == "street" and close < 0 else "",
    )


def parse(data: Dict[str, Any]) -> Story:
    try:
        raw = [s for s in data["scenes"] if str(s.get("line") or "").strip()]
        lines = [" ".join(str(s["line"]).split()) for s in raw]
        title = str(data["title"]).strip()
        scenes: List[Scene] = []
        for item in raw:
            scenes.append(_scene(item, scenes[-1].place if scenes else "living room"))
    except (KeyError, TypeError, AttributeError) as exc:
        raise AIError("The AI's animated story was incomplete.") from exc
    if lines:
        lines[0] = best_hook(data, lines[0])
    words = sum(len(line.split()) for line in lines)
    if not title or not 8 <= len(lines) <= 16 or not 55 <= words <= 140:
        raise AIError(f"The AI's animated story had the wrong length ({len(lines)} scenes, {words} words).")
    story = Story(
        kind="animated", topic=title, title=title[:90], hook=str(data.get("hook") or "")[:30], lines=lines, searches=[],
        hashtags=["".join(c for c in str(t) if c.isalnum()) for t in data.get("hashtags") or []][:5], credit="",
        description=_clean_description(data.get("description")) or lines[0],
    )
    story.scenes = scenes
    story.mood = data.get("mood") if data.get("mood") in STORY_MOODS else "playful"
    return story


async def write(topic: str, avoid: List[str], notes: str) -> Story:
    problem = AIError("No story.")
    for _ in range(3):
        try:
            return parse(await ask_json(_prompt(topic, avoid, notes), temperature=1.0))
        except AIError as exc:
            problem = exc
    raise problem


async def film(story: Story, voice_name: str, destination: Path) -> float:
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        lengths, words = await asyncio.to_thread(voice.narrate, story.lines, voice_name, folder / "voice.wav")
        return await asyncio.to_thread(
            animate.animate, folder, story.scenes, lengths, words, story.hook or None, story.mood, destination
        )
