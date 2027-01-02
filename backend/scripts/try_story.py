"""Make one crazy true story to look at. Nothing is saved in the database or posted. Run by .github/workflows/try_story.yml."""

import asyncio
import json
import sys
from pathlib import Path

from app.modules.autopilot import audit, crazy, speech


async def main(out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    speech.speak([speech.Turn("This is a test.", "Narrator", speech.NARRATOR, speech.NARRATOR_STYLE)])
    print("The narrator's voice works.", flush=True)
    story = await crazy.write("", [])
    print(f"{story.title}\n{story.description}\nFrom: {story.topic}\n")
    for s in story.scenes:
        print(f"{s.speaker or 'NARRATOR'}: {s.line}   [{s.place}, {s.shot} {s.thing} {s.effect} {s.sign}]")
    (out / "story.json").write_text(json.dumps({"title": story.title, "topic": story.topic, "lines": story.lines}, indent=1), encoding="utf-8")
    length = await crazy.film(story, out / "story.mp4")
    print(f"\nLength: {length:.1f}s")
    await audit.check(out / "story.mp4")


if __name__ == "__main__":
    asyncio.run(main(Path(sys.argv[1] if len(sys.argv) > 1 else "try")))
