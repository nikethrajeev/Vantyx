"""The owner's recordings: upload in parts, clips from them, and picking a time."""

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
from app.modules.autopilot import clips, insights, recordings
from app.modules.autopilot.llm import AIError
from app.modules.storage.persistent_storage import PersistentStorageService
from tests.integration.test_autopilot import make_video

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
