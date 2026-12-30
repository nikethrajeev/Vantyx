"""Automatic story and clip channels. AI, voice and downloads are replaced; everything else is real."""

import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from sqlalchemy import delete, select

from app.core.config import settings
from app.db.models.automation import AutomationRun
from app.db.models.channel import Channel
from app.db.models.distribution import PublishSchedule
from app.db.models.production import RenderJob
from app.db.models.rights import RightsRecord
from app.db.models.selection import CandidateClip
from app.db.models.source import VideoSource
from app.db.session import get_async_engine
from app.modules.autopilot import clips, llm, sources, stories
from app.modules.autopilot.clips import Moment, parse_moments
from app.modules.autopilot.llm import AIError
from app.modules.autopilot.service import Autopilot
from app.modules.autopilot.sources import Material, ReusableVideo
from app.modules.autopilot.stories import Story, parse_story
from app.modules.channels import publishers
from app.modules.channels.service import ChannelService
from app.modules.production.hd_rendering_engine import HDRenderingEngine
from app.modules.storage.persistent_storage import PersistentStorageService

SCENES = [{"line": "This is a spoken line with nine words here", "search": "city night"}] * 7


def open_connections() -> int:
    """Free databases hang up on idle connections, so slow work must not hold one."""
    return get_async_engine().pool.checkedout()


def make_video(path: Path, size: str, seconds: int) -> None:
    subprocess.run(
        [settings.get_ffmpeg_executable(), "-y", "-f", "lavfi", "-i", f"testsrc2=size={size}:rate=30:duration={seconds}",
         "-f", "lavfi", "-i", f"sine=duration={seconds}", "-c:v", "libx264", "-preset", "ultrafast",
         "-pix_fmt", "yuv420p", "-c:a", "aac", "-f", "mp4", str(path)],
        capture_output=True, check=True,
    )


@pytest.fixture(autouse=True)
async def setup(async_db_session, monkeypatch, tmp_path):
    for name, value in {
        "GEMINI_API_KEY": "k", "PIXABAY_API_KEY": "k", "MOCK_YOUTUBE_PUBLISHING": True,
        "MOCK_INSTAGRAM_PUBLISHING": True, "EXPORT_DIR": str(tmp_path), "AUTOPILOT_MAX_VIDEOS_PER_RUN": 8,
    }.items():
        monkeypatch.setattr(settings, name, value)
    yield
    db = async_db_session
    await db.rollback()
    for model in (PublishSchedule, Channel, AutomationRun):
        await db.execute(delete(model))
    made = select(VideoSource.id).where(VideoSource.discovery_method.in_(("ai_story", "reusable_clip")))
    for model in (RenderJob, CandidateClip, RightsRecord):  # SQLite does not cascade
        await db.execute(delete(model).where(model.source_id.in_(made)).execution_options(synchronize_session=False))
    await db.execute(delete(VideoSource).where(VideoSource.id.in_(made)).execution_options(synchronize_session=False))
    await db.commit()


@pytest.fixture
def fake_stories(monkeypatch, async_db_session):
    kinds = []

    async def write(kind, topic, avoid):
        assert open_connections() == 0
        kinds.append(kind)
        return Story(kind, f"t{len(kinds)}", f"Title {len(kinds)}", "Hook", ["a"], ["b"], ["storytime"], "Reported by X")

    async def film(story, voice, destination):
        assert open_connections() == 0
        make_video(destination, "720x1280", 20)
        return 20.0

    monkeypatch.setattr(stories, "write_story", write)
    monkeypatch.setattr(stories, "make_story_video", film)
    return kinds


async def add_channel(db, **extra):
    channel = Channel(**{
        "platform": "youtube", "name": "Auto", "slots": ["00:00", "06:00", "12:00", "18:00"], "auto_approve": True,
        "visibility": "public", "is_active": True, "content_mode": "stories", **extra,
    })
    db.add(channel)
    await db.commit()
    return channel


async def test_it_fills_upcoming_times_then_stops(async_db_session, fake_stories):
    db = async_db_session
    channel = await add_channel(db, story_types=["horror", "facts"], hashtags="#mine")
    await add_channel(db, name="By hand", content_mode="manual")
    expected = await ChannelService.count_free_slots(db, channel, timedelta(hours=settings.AUTOPILOT_HOURS_AHEAD))

    run = await Autopilot.run(db)
    assert (run.status, run.videos_made) == ("ok", expected)
    assert fake_stories[:3] == ["horror", "facts", "horror"]
    queue = await ChannelService.queue(db)
    assert {c.name for _, c in queue} == {"Auto"} and {s.status for s, _ in queue} == {"scheduled"}
    text = queue[0][0].description
    assert "#mine #storytime #Shorts" in text and "GTA" not in text and "AI voice" in text

    assert (await Autopilot.run(db)).videos_made == 0


async def test_one_broken_channel_does_not_stop_the_others(async_db_session, fake_stories, monkeypatch):
    async def nothing(*args):
        raise RuntimeError("No new reusable videos")

    monkeypatch.setattr(clips, "find_moments", nothing)
    await add_channel(async_db_session, name="Broken", content_mode="clips", topic="space")
    await add_channel(async_db_session, name="Fine", slots=["12:00"])
    run = await Autopilot.run(async_db_session)
    assert run.videos_made >= 1 and run.status == "problems"
    assert run.problems == ["Broken: No new reusable videos"]


async def test_missing_keys_are_explained(async_db_session, monkeypatch):
    monkeypatch.setattr(settings, "PIXABAY_API_KEY", "")
    monkeypatch.setattr(settings, "MOCK_YOUTUBE_PUBLISHING", False)
    await add_channel(async_db_session)
    run = await Autopilot.run(async_db_session)
    assert "PIXABAY_API_KEY" in run.problems[0] and "Connect" in run.problems[0]


async def test_clips_are_cut_credited_and_not_reused(async_db_session, monkeypatch):
    db = async_db_session
    asked = []

    async def find(topic, used, wanted, folder):
        assert open_connections() == 0
        asked.append((topic, set(used)))
        path = folder / "v.media"
        make_video(path, "1280x720", 40)
        video = ReusableVideo(f"commons_{len(asked)}", "Falcon", "", "u", "https://c/p", "CC BY 4.0", "Ann", 40)
        return video, path, [Moment(1, 17, "Rocket Lifts Off", "Watch this")]

    real_render = HDRenderingEngine.execute_render

    def render(**kwargs):
        assert open_connections() == 0
        return real_render(**kwargs)

    monkeypatch.setattr(HDRenderingEngine, "execute_render", render)
    monkeypatch.setattr(clips, "find_moments", find)
    monkeypatch.setattr(settings, "AUTOPILOT_MAX_VIDEOS_PER_RUN", 2)
    await add_channel(db, content_mode="clips", topic="space, trains", platform="instagram")
    run = await Autopilot.run(db)
    assert run.videos_made == 2, run.problems
    assert [a[0] for a in asked] == ["space", "trains"]
    assert asked[1][1] == {"commons_1"}
    schedule = (await ChannelService.queue(db))[0][0]
    assert schedule.title == "Rocket Lifts Off"
    assert "Ann, CC BY 4.0" in schedule.description
    assert (await db.get(RenderJob, schedule.render_job_id)).has_burned_subtitles


async def test_old_cloud_files_are_removed_only_after_every_post(async_db_session, fake_stories, monkeypatch):
    db = async_db_session
    removed = []

    async def cleanup(job):
        removed.append(job.id)
        return {"video_deleted": True, "thumbnail_deleted": True}

    monkeypatch.setattr(PersistentStorageService, "cleanup_render_artifacts", cleanup)
    monkeypatch.setattr(settings, "AUTOPILOT_MAX_VIDEOS_PER_RUN", 2)
    await add_channel(db)
    await Autopilot.run(db)
    (done, _), (waiting, _) = await ChannelService.queue(db)
    old = datetime.now(timezone.utc) - timedelta(days=20)
    for schedule in (done, waiting):
        (await db.get(RenderJob, schedule.render_job_id)).storage_key = "k"
        schedule.updated_at = old
    done.status = "published"
    await db.commit()
    await Autopilot._free_storage(db)
    assert removed == [done.render_job_id]


async def test_status_page_lists_what_is_missing(async_client, monkeypatch):
    monkeypatch.setattr(settings, "INSTAGRAM_APP_ID", "")
    body = (await async_client.get("/api/v1/channels/autopilot")).json()
    assert {s["name"]: s["ready"] for s in body["setup"]}["Instagram login"] is False
    created = await async_client.post("/api/v1/channels", json={
        "platform": "youtube", "name": "S", "content_mode": "stories", "story_types": ["news"], "voice": "bm_george",
    })
    assert created.json()["content_mode"] == "stories"


# ---------------- Checking what comes back from outside ----------------

def test_stories_are_checked():
    good = {"item": 1, "title": "T", "hook": "H", "scenes": SCENES, "hashtags": ["#a b"]}
    material = [Material("topic", "facts", "Reported by X")]
    story = parse_story("news", good, material)
    assert (story.topic, story.credit, story.hashtags) == ("topic", "Reported by X", ["ab"])
    assert parse_story("news", {"skip": True}, material) is None
    for bad in ({}, {**good, "scenes": SCENES[:2]}, {**good, "item": 9}, {**good, "scenes": [{"line": 1}]}):
        with pytest.raises(AIError):
            parse_story("news", bad, material)


def test_moments_must_fit_the_video():
    data = {"moments": [
        {"start": 5, "end": 30, "title": "A"}, {"start": 10, "end": 40, "title": "overlaps"},
        {"start": 50, "end": 52, "title": "short"}, {"start": "x", "end": 1, "title": "bad"},
        {"start": 500, "end": 900, "title": "outside"},
    ]}
    found = parse_moments(data, 100, 3)
    assert [(m.title, m.start, m.end) for m in found] == [("A", 5, 30), ("short", 50, 66)]


def test_only_freely_reusable_licenses_are_accepted():
    def page(i, license_name, **extra):
        info = {"duration": 60, "height": 1080, "size": 1, "url": "u", "descriptionurl": "d",
                "extmetadata": {"LicenseShortName": {"value": license_name}, "Artist": {"value": "<a>Ann</a>"}}, **extra}
        return {"pageid": i, "index": i, "title": f"File:{i}.webm", "videoinfo": [info]}

    names = ["CC BY 4.0", "CC0", "Public domain", "CC BY-SA 4.0", "CC BY-NC 4.0", "CC BY-ND 4.0", "Fair use", ""]
    pages = [page(i, name) for i, name in enumerate(names)] + [page(20, "CC0", duration=5), page(21, "CC0", height=360)]
    found = sources.parse_commons({"query": {"pages": {str(p["pageid"]): p for p in pages}}})
    assert [v.license for v in found] == names[:3]
    assert found[0].creator == "Ann"


def test_trends_need_more_than_one_headline():
    item = "<item><title>{}</title>{}</item>"
    news = "<ht:news_item><ht:news_item_title>H</ht:news_item_title><ht:news_item_source>S</ht:news_item_source></ht:news_item>"
    xml = f'<rss xmlns:ht="https://trends.google.com/trending/rss"><channel>{item.format("a", news)}{item.format("b", news * 2)}</channel></rss>'
    assert [(m.topic, m.credit) for m in sources.parse_trends(xml)] == [("b", "Reported by S")]


async def test_ai_waits_out_the_free_limit(monkeypatch):
    replies = iter([
        httpx.Response(429),
        httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "x", "thought": True}, {"text": '{"a": 1}'}]}}]}),
        httpx.Response(400, text="bad key"),
    ])
    real = httpx.AsyncClient
    monkeypatch.setattr(
        llm.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(lambda r: next(replies)), **kw)
    )
    monkeypatch.setattr(llm, "RETRY_WAITS", (0, 0, 0))
    assert await llm.ask_json("hi") == {"a": 1}
    with pytest.raises(AIError, match="bad key"):
        await llm.ask_json("hi")


async def test_ai_stories_are_labelled_as_ai(monkeypatch, tmp_path):
    seen = []

    async def handler(request):
        seen.append(await request.aread())
        if request.method == "POST":
            return httpx.Response(200, headers={"Location": "https://u.example/s"})
        return httpx.Response(200, json={"id": "v"})

    real = httpx.AsyncClient
    monkeypatch.setattr(
        publishers.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw)
    )
    path = tmp_path / "v.mp4"
    path.write_bytes(b"x")
    await publishers.publish_youtube("t", str(path), "T", "D", [], "public", ai_generated=True)
    assert b'"containsSyntheticMedia":true' in seen[0].replace(b" ", b"")


async def test_every_channel_type_survives_a_database_round_trip(async_db_session):
    channel = await add_channel(async_db_session, story_types=["news"], voice="af_heart")
    row = (await async_db_session.execute(select(Channel).where(Channel.id == channel.id))).scalar_one()
    assert row.story_types == ["news"]


async def test_stock_footage_picks_a_sharp_file_and_never_repeats(monkeypatch, tmp_path):
    def size(height, megabytes, name):
        return {"url": f"https://cdn.example/{name}", "height": height, "size": megabytes * 1024 * 1024}

    hits = [
        {"id": 1, "videos": {"large": size(2160, 200, "huge"), "medium": size(1080, 20, "good"), "tiny": size(540, 2, "t")}},
        {"id": 2, "videos": {"large": {"url": "", "size": 0, "height": 0}, "tiny": size(540, 2, "t")}},
    ]
    searches = []

    def handler(request):
        if request.url.host == "pixabay.com":
            searches.append(request.url.params["q"])
            return httpx.Response(200, json={"hits": hits})
        return httpx.Response(200, content=request.url.path.encode())

    monkeypatch.setattr(sources, "_stock_results", {})
    used, target = set(), tmp_path / "clip.mp4"
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        assert await sources.stock_clip(client, "city", used, target)
        assert target.read_bytes() == b"/good"
        assert not await sources.stock_clip(client, "city", used, target)
    assert searches == ["city"]
