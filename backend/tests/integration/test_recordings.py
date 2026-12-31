"""The owner's recordings: upload in parts, clips from them, and picking a time."""

import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from sqlalchemy import delete, select

from app.core import github_dispatch
from app.core.config import settings
from app.db.models.channel import Channel
from app.db.models.distribution import PublishSchedule
from app.db.models.production import RenderJob
from app.db.models.rights import RightsRecord
from app.db.models.selection import CandidateClip
from app.db.models.source import VideoSource
from app.modules.autopilot import clips, compare, footage, insights, recordings, stories
from app.modules.autopilot.gameplay import Gameplay, _moments
from app.modules.autopilot.llm import AIError
from app.modules.production.captions import Word
from app.modules.storage.persistent_storage import PersistentStorageService
from test_autopilot import make_video

API = "/api/v1/channels"


class FakeStorage:
    def __init__(self):
        self.files = {}

    def upload_file(self, path, key, content_type=""):
        self.files[key] = Path(path).read_bytes()
        return key

    def download_file(self, key, destination):
        Path(destination).write_bytes(self.files[key])

    def delete_file(self, key):
        self.files.pop(key, None)
        return True


@pytest.fixture
async def setup(async_db_session, monkeypatch, tmp_path):
    db, storage, started = async_db_session, FakeStorage(), []

    async def dispatch(workflow, inputs):
        started.append((workflow, inputs))
        return True, ""

    async def notes(db, channel):
        return "NOTES"

    monkeypatch.setattr(PersistentStorageService, "_get_client", classmethod(lambda cls: storage))
    monkeypatch.setattr(github_dispatch, "dispatch_workflow", dispatch)
    monkeypatch.setattr(insights, "owner_notes", notes)
    monkeypatch.setattr(recordings, "PART_BYTES", 500_000)
    monkeypatch.setattr(settings, "EXPORT_DIR", str(tmp_path))
    channel = Channel(platform="youtube", name="Mine", slots=["09:00", "17:00"], hashtags="#gta6", visibility="public")
    db.add(channel)
    await db.commit()
    yield channel, storage, started
    await db.rollback()
    for model in (PublishSchedule, Channel):
        await db.execute(delete(model))
    mine = select(VideoSource.id).where(VideoSource.discovery_method == recordings.OWN)
    for model in (RenderJob, CandidateClip, RightsRecord):
        await db.execute(delete(model).where(model.source_id.in_(mine)).execution_options(synchronize_session=False))
    await db.execute(delete(VideoSource).where(VideoSource.id.in_(mine)).execution_options(synchronize_session=False))
    await db.commit()


async def upload(client, channel, data):
    begun = (await client.post(
        f"{API}/{channel.id}/recordings", json={"filename": "GTA cops.mp4", "size": len(data), "note": "police"}
    )).json()
    size = begun["part_bytes"]
    for n in range(0, len(data), size):
        answer = await client.put(f"{API}/recordings/{begun['id']}/parts/{n // size}", content=data[n : n + size])
        assert answer.status_code == 204, answer.text
    return (await client.post(f"{API}/recordings/{begun['id']}/finish")).json()


async def test_a_recording_becomes_clips_that_wait_for_approval(async_client, async_db_session, setup, monkeypatch, tmp_path):
    channel, storage, started = setup
    make_video(tmp_path / "game.mp4", "1280x720", 40)
    asked = []

    async def ask(prompt, video=None, **kwargs):
        asked.append(prompt)
        assert video.stat().st_size > 0
        return {"moments": [{"start": 5, "end": 25, "title": "Cops never give up", "hook": "No escape",
                             "description": "Five stars. #gta https://x.y"}]}

    monkeypatch.setattr(clips, "ask_json", ask)
    recording = await upload(async_client, channel, (tmp_path / "game.mp4").read_bytes())
    assert recording["status"] == "waiting" and len(storage.files) > 1
    assert started == [("autopilot.yml", {"only": "recordings"})]

    assert await recordings.process_waiting(async_db_session) == 1
    assert "police" in asked[0] and "NOTES" in asked[0]
    assert not [k for k in storage.files if k.startswith("recordings/")]
    listed = (await async_client.get(f"{API}/recordings")).json()[0]
    assert (listed["status"], listed["clips"], listed["name"]) == ("done", 1, "GTA cops")

    item = (await async_client.get(f"{API}/queue")).json()[0]
    assert (item["title"], item["status"]) == ("Cops never give up", "awaiting_approval")
    assert item["description"] == "Five stars.\n\n#gta6 #Shorts"
    assert await recordings.process_waiting(async_db_session) == 0

    url = f"{API}/queue/{item['id']}"
    soon = datetime.now(timezone.utc) + timedelta(minutes=5)
    assert (await async_client.patch(url, json={"scheduled_time": soon.isoformat()})).status_code == 400
    moved = await async_client.patch(url, json={"scheduled_time": "2030-01-02T18:30:00+05:30"})
    assert moved.json()["scheduled_time"].startswith("2030-01-02T13:00:00")
    assert moved.json()["title"] == "Cops never give up"


async def test_bad_uploads_are_refused_and_explained(async_client, async_db_session, setup, monkeypatch):
    channel, storage, _ = setup
    big = await async_client.post(f"{API}/{channel.id}/recordings", json={"filename": "a.mp4", "size": 2 * 1024**3})
    assert big.status_code == 400
    begun = (await async_client.post(f"{API}/{channel.id}/recordings", json={"filename": "a.mp4", "size": 50})).json()
    assert (await async_client.put(f"{API}/recordings/{begun['id']}/parts/0", content=b"short")).status_code == 400
    assert (await async_client.put(f"{API}/recordings/{begun['id']}/parts/1", content=b"x" * 50)).status_code == 400

    await upload(async_client, channel, b"not a video" * 20)
    assert await recordings.process_waiting(async_db_session) == 0
    listed = (await async_client.get(f"{API}/recordings")).json()
    assert [r["status"] for r in listed] == ["failed", "uploading"]
    assert "cannot be read" in listed[0]["problem"] and not storage.files


async def test_it_tries_again_when_the_ai_is_busy(async_client, async_db_session, setup, monkeypatch, tmp_path):
    channel, storage, _ = setup
    make_video(tmp_path / "game.mp4", "1280x720", 20)

    async def busy(*args, **kwargs):
        raise AIError("limit")

    monkeypatch.setattr(clips, "ask_json", busy)
    await upload(async_client, channel, (tmp_path / "game.mp4").read_bytes())
    seen = []
    for _ in range(recordings.MAX_TRIES):
        await recordings.process_waiting(async_db_session)
        seen.append(((await async_client.get(f"{API}/recordings")).json()[0]["status"], bool(storage.files)))
    assert seen == [("waiting", True), ("waiting", True), ("failed", False)]


async def test_it_reads_the_channels_own_results():
    def handler(request):
        kind = request.url.path.rsplit("/", 1)[1]
        items = {
            "channels": [{"contentDetails": {"relatedPlaylists": {"uploads": "UU1"}}}],
            "playlistItems": [
                {"contentDetails": {"videoId": v, "videoPublishedAt": "2026-01-01T00:00:00Z"}, "snippet": {"title": f"{v} &amp; me"}}
                for v in ("a", "b")
            ],
            "videos": [{"id": "a", "statistics": {"viewCount": "7"}, "status": {"privacyStatus": "public"}}],
        }[kind]
        return httpx.Response(200, json={"items": items})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        videos = await insights.channel_videos(client)
    assert [(v.title, v.views) for v in videos] == [("a & me", 7)] and videos[0].age > insights.SETTLED


async def test_two_videos_become_one_split_screen(async_client, async_db_session, setup, monkeypatch, tmp_path):
    pytest.importorskip("numpy")
    channel, storage, started = setup
    make_video(tmp_path / "a.mp4", "1280x720", 16)
    make_video(tmp_path / "b.mp4", "720x1280", 18)
    asked = []

    async def ask(prompt, videos=(), **kwargs):
        asked.append((prompt, len(videos)))
        scenes = [{"line": "ten plain words that fit on the small screen here", "top_start": i * 3, "bottom_start": 99} for i in range(5)]
        return {"title": "Cops then and now", "hook": "Spot it", "description": "Who wins?", "ending": "No escape", "scenes": scenes}

    def narrate(lines, voice, destination):
        make_video(tmp_path / "voice.mp4", "320x240", 16)
        subprocess.run(
            [settings.get_ffmpeg_executable(), "-y", "-i", str(tmp_path / "voice.mp4"), "-vn", str(destination)],
            capture_output=True, check=True,
        )
        return [3.2] * 5, [Word(0, 1, "Look")]

    monkeypatch.setattr(compare, "ask_json", ask)
    monkeypatch.setattr(compare.voice, "narrate", narrate)

    async def send(name, **extra):
        data = (tmp_path / name).read_bytes()
        begun = (await async_client.post(
            f"{API}/{channel.id}/recordings", json={"filename": name, "size": len(data), "note": "police", **extra}
        )).json()
        for n in range(0, len(data), begun["part_bytes"]):
            part = f"{API}/recordings/{begun['id']}/parts/{n // begun['part_bytes']}"
            assert (await async_client.put(part, content=data[n : n + begun["part_bytes"]])).status_code == 204
        return begun["id"]

    top = await send("a.mp4", label="GTA 5")
    bottom = await send("b.mp4", label="GTA 6", compare_to=top)
    await async_client.post(f"{API}/recordings/{bottom}/finish")
    assert len(started) == 1
    assert await recordings.process_waiting(async_db_session) == 1
    assert "first video is GTA 5" in asked[0][0] and asked[0][1] == 2

    listed = (await async_client.get(f"{API}/recordings")).json()
    assert [(r["id"], r["status"], r["clips"]) for r in listed] == [(bottom, "done", 1)]
    assert not [k for k in storage.files if k.startswith("recordings/")]
    item = (await async_client.get(f"{API}/queue")).json()[0]
    assert (item["title"], item["status"]) == ("Cops then and now", "awaiting_approval")
    job = await async_db_session.get(RenderJob, item["render_job_id"])
    assert Path(job.output_file_path).stat().st_size > 100_000

    again = await async_client.post(f"{API}/{channel.id}/recordings", json={"filename": "c.mp4", "size": 9, "compare_to": top})
    assert again.status_code == 400


async def test_library_gameplay_is_the_background_and_gets_its_credit(async_client, async_db_session, setup, monkeypatch, tmp_path):
    db = async_db_session
    channel, storage, started = setup
    make_video(tmp_path / "ramp.mp4", "1280x720", 60)
    data = (tmp_path / "ramp.mp4").read_bytes()
    credit = "Gameplay Provided by : Dope\nhttps://youtube.com/@Dope"
    begun = (await async_client.post(f"{API}/{channel.id}/recordings", json={
        "filename": "ramp.mp4", "size": len(data), "library": True, "credit": credit,
    })).json()
    for n in range(0, len(data), begun["part_bytes"]):
        await async_client.put(f"{API}/recordings/{begun['id']}/parts/{n // begun['part_bytes']}", content=data[n : n + begun["part_bytes"]])
    kept = (await async_client.post(f"{API}/recordings/{begun['id']}/finish")).json()
    assert (kept["status"], started) == ("library", [])
    assert await recordings.process_waiting(db) == 0 and storage.files  # it stays

    assert await recordings.fetch_library(db, channel.id + 1, tmp_path) == []
    library = await recordings.fetch_library(db, channel.id, tmp_path)
    seen = []

    async def ask(prompt, images=(), **kwargs):
        seen.append(images)
        return {"picks": {str(i): "none" if i == 2 else "B" for i in range(1, 10)}}

    def narrate(lines, voice, destination):
        subprocess.run(
            [settings.get_ffmpeg_executable(), "-y", "-f", "lavfi", "-i", "sine=duration=16", str(destination)],
            capture_output=True, check=True,
        )
        return [8.0, 8.0], [Word(0, 1, "Hi")]

    monkeypatch.setattr(footage, "ask_json", ask)
    monkeypatch.setattr(stories.voice, "narrate", narrate)
    story = stories.Story("drama", "t", "T", "H", ["one", "two"], [["a"], ["b"]], [], "", description="Look!")
    target = tmp_path / "out.mp4"
    assert await stories.make_story_video(story, "", target, library) == 16.0
    assert story.description == f"Look!\n\n{credit}" and target.stat().st_size > 100_000
    assert len(seen[0]) >= 8 and all(jpeg[:2] == b"\xff\xd8" for _, jpeg in seen[0])

    assert (await async_client.delete(f"{API}/recordings/{begun['id']}")).status_code == 204
    assert not storage.files and (await async_client.get(f"{API}/recordings")).json() == []


def test_moments_never_overlap():
    rows = _moments([Gameplay(Path("a"), 60, ""), Gameplay(Path("b"), 40, "")], [4.0] * 6)
    times = sorted((v.link, float(v.tags)) for row in rows for v in row)
    assert len({v.id for row in rows for v in row}) == len(times)
    assert all(b[1] - a[1] >= 4.0 for a, b in zip(times, times[1:]) if a[0] == b[0])
    with pytest.raises(RuntimeError, match="too short"):
        _moments([Gameplay(Path("a"), 20, "")], [4.0] * 6)
