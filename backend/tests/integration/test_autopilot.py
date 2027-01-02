"""Automatic story and clip channels. AI, voice and downloads are replaced; everything else is real."""

import asyncio
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from sqlalchemy import delete, select

from app.core.config import settings
from app.db.models.automation import AutomationRun
from app.db.models.channel import Channel
from app.core.security import encrypt_token
from app.db.models.distribution import PublishSchedule, YouTubeAccount
from app.db.models.production import RenderJob
from app.db.models.rights import RightsRecord
from app.db.models.selection import CandidateClip
from app.db.models.source import VideoSource
from app.db.session import get_async_engine
from app.modules.autopilot import clips, compare, footage, insights, llm, service, sources, stories
from app.modules.autopilot.gameplay import Gameplay
from app.modules.autopilot.clips import Moment, parse_moments
from app.modules.autopilot.llm import AIError
from app.modules.autopilot.service import Autopilot
from app.modules.autopilot.sources import Material, ReusableVideo
from app.modules.autopilot.stories import Story, parse_story
from app.modules.channels import publishers
from app.modules.channels.service import ChannelService
from app.modules.production.captions import Word
from app.modules.production.hd_rendering_engine import HDRenderingEngine
from app.modules.production.quality_gate import QualityControlService
from app.modules.storage.persistent_storage import PersistentStorageService

SCENES = [{"line": "This is a spoken line with nine words here", "shots": ["city night", "rain window"]}] * 7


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
        "AUTOPILOT_HOURS_AHEAD": 30,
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

    async def write(kind, topic, avoid, notes=""):
        assert open_connections() == 0
        kinds.append(kind)
        return Story(kind, f"t{len(kinds)}", f"Title {len(kinds)}", "Hook", ["a"], [["b"]], ["storytime"], "Reported by X", "Would you open it?")

    async def film(story, voice, destination, library=()):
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
    assert fake_stories[:3] == ["facts", "horror", "facts"]
    queue = await ChannelService.queue(db)
    assert {c.name for _, c in queue} == {"Auto"} and {s.status for s, _ in queue} == {"scheduled"}
    text = queue[0][0].description
    assert "#mine #storytime #Shorts" in text and "GTA" not in text and text.startswith("Would you open it?")
    assert not any(word in text for word in ("AI", "Pixabay", "Reported by"))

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


async def test_ai_moves_to_another_model_when_the_free_limit_is_reached(monkeypatch):
    answer = {"candidates": [{"content": {"parts": [{"text": "x", "thought": True}, {"text": '{"a": 1}'}]}}]}
    asked = []

    def handler(request):
        model = request.url.path.split("/models/")[1].split(":")[0]
        asked.append(model)
        return {"first": httpx.Response(429), "retired": httpx.Response(404)}.get(model, httpx.Response(200, json=answer))

    real = httpx.AsyncClient
    monkeypatch.setattr(llm.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    monkeypatch.setattr(llm, "RETRY_WAITS", (0,))
    monkeypatch.setattr(settings, "GEMINI_MODEL", "first")
    monkeypatch.setattr(settings, "GEMINI_BACKUP_MODELS", "retired, works")
    assert await llm.ask_json("hi") == {"a": 1}
    assert asked == ["first", "retired", "works"]

    monkeypatch.setattr(settings, "GEMINI_BACKUP_MODELS", "")
    with pytest.raises(AIError, match="limit is used up"):
        await llm.ask_json("hi")
    monkeypatch.setattr(
        llm.httpx, "AsyncClient",
        lambda **kw: real(transport=httpx.MockTransport(lambda r: httpx.Response(400, text="bad key")), **kw),
    )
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


def stock(number, tags, duration=20.0):
    return sources.StockVideo(number, tags, f"https://cdn.example/{number}", f"https://cdn.example/{number}.jpg", duration)


async def test_stock_search_drops_videos_about_something_else(monkeypatch):
    def size(height, megabytes, name):
        return {"url": f"https://cdn.example/{name}", "height": height, "size": megabytes * 1024 * 1024}

    hits = [
        {"id": 1, "tags": "mosque, dome, abu dhabi", "videos": {"medium": size(1080, 20, "mosque")}},
        {"id": 2, "tags": "school, children", "videos": {"medium": size(1080, 20, "school")}},
        {"id": 3, "tags": "old schools, teacher", "videos": {"large": size(2160, 200, "huge"), "medium": size(1080, 9, "best")}},
        {"id": 4, "tags": "school teacher", "videos": {"tiny": size(540, 2, "blurry")}},
    ]
    searches = []

    def handler(request):
        searches.append(request.url.params["q"])
        return httpx.Response(200, json={"hits": hits})

    monkeypatch.setattr(sources, "_stock_results", {})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        for _ in range(2):
            found = await sources.search_stock(client, "school teacher")
    assert [v.link.rsplit("/", 1)[1] for v in found] == ["best", "school"]
    assert len(searches) == 1


def test_long_lines_get_several_short_shots():
    shots = footage.plan_shots(["short", "long"], [["a"], ["b", "c"]], [2.0, 10.8])
    assert [(s.line, s.search) for s in shots] == [("short", "a"), ("long", "b"), ("long", "c"), ("long", "b")]
    assert sum(s.seconds for s in shots) == pytest.approx(12.8)
    assert max(s.seconds for s in shots) < 5


@pytest.fixture
def library(monkeypatch):
    videos = {"door": [stock(1, "door"), stock(2, "door")], "scream": [stock(3, "mosque")], "night sky": [stock(9, "sky")]}

    async def search(client, query):
        return videos.get(query, [])

    async def thumbnail(client, video):
        return b"jpeg"

    monkeypatch.setattr(footage, "search_stock", search)
    monkeypatch.setattr(footage, "fetch_thumbnail", thumbnail)


async def test_the_ai_sees_the_footage_and_can_reject_it(library, monkeypatch):
    seen = {}

    async def ask(prompt, temperature, images):
        seen["labels"] = [label for label, _ in images]
        return {"picks": {"1": "B", "2": "none", "3": "none", "x": 1}}

    monkeypatch.setattr(footage, "ask_json", ask)
    shots = [footage.Shot("He knocked", "old door", 3), footage.Shot("He knocked", "scream", 3), footage.Shot("Silence", "hush", 3)]
    await footage.choose_footage(None, shots)
    assert seen["labels"] == ["Shot 1, option A:", "Shot 1, option B:", "Shot 2, option A:"]
    # 1: the AI's pick. 2: rejected and 3: nothing found, so the story's own footage keeps playing
    assert [s.video.id for s in shots] == [2, 2, 2]
    assert [s.start for s in shots] == [1.0, 4.0, 7.0]


async def test_footage_still_works_without_the_ai(library, monkeypatch):
    async def ask(*args, **kwargs):
        raise AIError("limit")

    monkeypatch.setattr(footage, "ask_json", ask)
    shots = [footage.Shot("a", "door", 3), footage.Shot("b", "door", 3)]
    await footage.choose_footage(None, shots)
    assert [s.video.id for s in shots] == [1, 1]

    lonely = [footage.Shot("c", "nothing", 3)]
    await footage.choose_footage(None, lonely)
    assert lonely[0].video.id == 9  # a calm background is the last resort


async def test_a_whole_story_video_is_assembled(monkeypatch, tmp_path):
    clip = tmp_path / "clip.mp4"
    make_video(clip, "1280x720", 6)

    def narrate(lines, voice, destination):
        subprocess.run(
            [settings.get_ffmpeg_executable(), "-y", "-f", "lavfi", "-i", "sine=duration=12", str(destination)],
            capture_output=True, check=True,
        )
        return [4.0, 8.0], [Word(0, 4, "Hello"), Word(4, 12, "world")]

    async def choose(client, shots):
        for number, shot in enumerate(shots):
            shot.video, shot.start = stock(number, ""), float(number)

    async def download(client, url, destination, limit):
        destination.write_bytes(clip.read_bytes())

    monkeypatch.setattr(stories.voice, "narrate", narrate)
    monkeypatch.setattr(stories, "choose_footage", choose)
    monkeypatch.setattr(sources, "download", download)
    story = Story("drama", "t", "T", "Hook", ["one", "two"], [["a"], ["b", "c"]], [], "")
    target = tmp_path / "out.mp4"
    assert await stories.make_story_video(story, "", target) == 12.0
    report = QualityControlService.inspect_media_file(str(target))
    assert report.is_valid, report.rejection_reasons
    assert (report.width, report.height) == (1080, 1920) and report.duration_seconds == pytest.approx(12, abs=0.2)


async def test_the_outside_timer_starts_a_run_only_when_needed(async_db_session, monkeypatch):
    db = async_db_session
    started = []

    async def dispatch(workflow, inputs):
        started.append(workflow)
        return True, "ok"

    monkeypatch.setattr("app.core.github_dispatch.dispatch_workflow", dispatch)
    monkeypatch.setattr(settings, "GITHUB_REPOSITORY", "a/b")
    monkeypatch.setattr(settings, "GITHUB_WORKFLOW_PAT", "p")
    monkeypatch.setattr(service, "_last_start", None)

    assert not await service.start_if_needed(db)  # no automatic channel
    channel = await add_channel(db)
    assert await service.start_if_needed(db)
    assert not await service.start_if_needed(db)  # just started, even though no run is recorded yet
    monkeypatch.setattr(service, "_last_start", None)
    run = AutomationRun(problems=[])
    db.add(run)
    await db.commit()
    assert not await service.start_if_needed(db)  # ran recently
    run.created_at = datetime.now(timezone.utc) - timedelta(hours=6)
    await db.commit()
    channel.is_active = False
    await db.commit()
    assert not await service.start_if_needed(db)  # paused
    channel.is_active = True
    await db.commit()
    assert await service.start_if_needed(db)
    assert started == ["autopilot.yml"] * 2


async def test_the_timer_address_publishes_and_starts_in_the_background(async_client, monkeypatch):
    done = []

    async def start(db):
        done.append("start")

    monkeypatch.setattr(service, "start_if_needed", start)
    monkeypatch.setattr(settings, "OWNER_PASSWORD", "a long test password")
    monkeypatch.setattr(settings, "CRON_SECRET", "timer")
    url = "/api/v1/distribution/publish-due?background=true"
    assert (await async_client.post(url)).status_code == 401
    assert (await async_client.post(url, headers={"X-Cron-Secret": "timer"})).json() == {"accepted": True}
    for _ in range(100):
        if done:
            break
        await asyncio.sleep(0.02)
    assert done == ["start"]


# ---------------- Learning from YouTube ----------------

def own(kind, views, hours=100):
    return insights.OwnVideo(f"{kind} {views}", kind, views, timedelta(hours=hours))


def test_the_most_watched_kind_is_made_more_often():
    kinds = ["drama", "facts", "horror"]
    few = [own("horror", 900), own("horror", 900), own("drama", 10)]
    assert insights.Insights(own=few).kind_order(kinds) == kinds
    enough = [own("horror", 900)] * 3 + [own("drama", 10)] * 3
    assert insights.Insights(own=enough).kind_order(kinds) == ["horror", "drama", "horror", "facts"]
    too_new = [own("horror", 900, hours=5)] * 3 + [own("drama", 10)] * 3
    assert insights.Insights(own=too_new).kind_order(kinds) == kinds
    assert insights.Insights(own=enough).kind_order(["horror"]) == ["horror"]


def test_the_writer_learns_but_is_told_not_to_copy():
    learned = insights.Insights(
        popular={"horror": [insights.PopularVideo("He Knocked Twice", 5_000_000, "u", "c")]},
        own=[own("horror", v) for v in (900, 700, 50, 5)],
    )
    prompt = stories._prompt("horror", "", [], [], learned.notes("horror"))
    assert "He Knocked Twice (5,000,000 views)" in prompt and "Never reuse their titles" in prompt
    assert "worked: horror 900" in prompt and "did not work: horror 5" in prompt
    assert "Knocked" not in learned.notes("facts")


@pytest.fixture
def youtube(monkeypatch):
    calls = []

    def handler(request):
        params = request.url.params
        calls.append((request.url.path.rsplit("/", 1)[1], params.get("q")))
        assert request.headers["Authorization"] == "Bearer token"
        if request.url.path.endswith("/search"):
            items = [{"id": {"videoId": i}, "snippet": {"title": f"T {i}", "channelTitle": "c"}} for i in ("a", "b", "p")]
            return httpx.Response(200, json={"items": items})
        views = {"a": "10", "b": "99", "p": "5", "mine": "42"}
        return httpx.Response(200, json={"items": [
            {"id": i, "statistics": {"viewCount": views[i]}, "status": {"privacyStatus": "private" if i == "p" else "public"}}
            for i in params["id"].split(",")
        ]})

    real = httpx.AsyncClient
    monkeypatch.setattr(insights.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    return calls


@pytest.fixture
async def login(async_db_session):
    account = YouTubeAccount(
        channel_id="UC_insights", channel_title="x", access_token=encrypt_token("token"),
        refresh_token=encrypt_token("r"), token_expiry=datetime.now(timezone.utc) + timedelta(hours=1),
    )
    async_db_session.add(account)
    await async_db_session.commit()
    yield account
    await async_db_session.execute(delete(YouTubeAccount).where(YouTubeAccount.channel_id == "UC_insights"))
    await async_db_session.commit()


async def test_a_run_studies_youtube_once_and_uses_real_views(async_db_session, fake_stories, login, youtube, monkeypatch):
    db = async_db_session
    channel = await add_channel(db, story_types=["horror"])
    monkeypatch.setattr(settings, "AUTOPILOT_MAX_VIDEOS_PER_RUN", 2)
    await Autopilot.run(db)
    assert youtube == [("search", "scary story #shorts"), ("videos", None)]
    assert [(v.title, v.views) for v in Autopilot._studied[channel.id].popular["horror"]] == [("T b", 99), ("T a", 10)]

    schedule = (await ChannelService.queue(db))[0][0]
    schedule.is_mock, schedule.youtube_video_id, schedule.status = False, "mine", "published"
    await db.commit()
    learned = await insights.study(db, channel, ["horror"])
    assert [(v.kind, v.views) for v in learned.own] == [("horror", 42)]


async def test_videos_are_still_made_when_youtube_cannot_be_read(async_db_session, fake_stories, login, monkeypatch):
    real = httpx.AsyncClient
    monkeypatch.setattr(
        insights.httpx, "AsyncClient",
        lambda **kw: real(transport=httpx.MockTransport(lambda r: httpx.Response(403)), **kw),
    )
    monkeypatch.setattr(settings, "AUTOPILOT_MAX_VIDEOS_PER_RUN", 1)
    await add_channel(async_db_session)
    run = await Autopilot.run(async_db_session)
    assert (run.status, run.videos_made) == ("ok", 1)


async def test_popular_videos_are_shown_for_any_channel(async_client, async_db_session, login, youtube):
    channel = await add_channel(async_db_session, content_mode="manual", hashtags="#gta6 #gaming", topic="space")
    shown = (await async_client.get(f"/api/v1/channels/{channel.id}/popular")).json()
    assert [v["title"] for v in shown] == ["T b", "T a"]
    assert youtube[0] == ("search", "gta6 gaming #shorts")


def test_the_description_is_only_a_teaser():
    scenes = [{"line": f"Line {i} " + "word " * 12, "shots": ["door"]} for i in range(6)]
    data = {"title": "T", "hook": "H", "scenes": scenes, "description": "Who knocked?\nSee https://x.y #ai"}
    assert stories.parse_story("horror", data, []).description == "Who knocked? See"
    del data["description"]
    assert stories.parse_story("horror", data, []).description.startswith("Line 0 word")


# ---------------- Original videos about a channel's topic ----------------

ARTICLE = (
    "Intro. " + "word " * 100 + "\n\n\n== Development ==\n" + "made " * 100 + "\n\n\n=== Map ===\n" + "road " * 100
    + "\n\n\n== Sales ==\n" + "sold " * 200 + "\n\n\n== Legacy ==\nshort\n"
)


async def test_topic_facts_come_from_article_parts(monkeypatch):
    busy = [{"error": {"code": "too-busy"}}]

    def handler(request):
        if busy:
            return httpx.Response(200, json=busy.pop())
        if request.url.params.get("list") == "search":
            assert request.url.params["srsearch"] == "GTA"
            return httpx.Response(200, json={"query": {"search": [{"title": "Game A"}, {"title": "Game B"}, {"title": "List of games"}]}})
        return httpx.Response(200, json={"query": {"pages": {"1": {"extract": ARTICLE}}}})

    real = httpx.AsyncClient
    monkeypatch.setattr(sources.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    monkeypatch.setattr(sources, "WIKI_WAITS", (0,))
    found = await sources.topic_material("GTA")
    assert sorted(m.topic for m in found) == ["Game A", "Game A: Development", "Game B", "Game B: Development"]
    development = next(m for m in found if m.topic == "Game A: Development")
    assert "road" in development.text and "=" not in development.text


async def test_a_topic_channel_writes_from_facts_about_its_topic(monkeypatch):
    asked = []

    async def material(topic):
        asked.append(topic)
        return [Material("Old", "x", "c"), Material("Game A: Development", "They mapped a whole city.", "c")]

    async def ask(prompt, **kwargs):
        asked.append(prompt)
        scenes = [{"line": "word " * 11, "shots": ["city night"]} for _ in range(6)]
        return {"item": 1, "title": "T", "hook": "H", "scenes": scenes}

    monkeypatch.setattr(sources, "topic_material", material)
    monkeypatch.setattr(stories, "ask_json", ask)
    story = await stories.write_story("topic", "GTA, ", ["old"])
    assert asked[0] == "GTA" and story.topic == "Game A: Development"
    assert "They mapped a whole city." in asked[1] and "never claim to show the real thing" in asked[1]
    assert "film or brand, because" not in asked[1]


async def test_a_topic_channel_needs_a_topic(async_db_session, fake_stories):
    await add_channel(async_db_session, story_types=["topic"], slots=["12:00"])
    run = await Autopilot.run(async_db_session)
    assert run.videos_made == 0 and "a topic for the channel" in run.problems[0]
    await async_db_session.execute(delete(Channel))
    await async_db_session.commit()
    await add_channel(async_db_session, story_types=["topic"], topic="GTA", slots=["12:00"])
    assert (await Autopilot.run(async_db_session)).videos_made >= 1
    assert set(fake_stories) == {"topic"}


async def test_two_games_in_the_library_are_compared_every_second_video(async_db_session, fake_stories, monkeypatch, tmp_path):
    db = async_db_session
    library = [Gameplay(tmp_path / "6", 60, "By Dope", "GTA 6"), Gameplay(tmp_path / "5", 60, "By Dope", "GTA 5")]
    compared = []

    async def fetch(db, channel_id, folder):
        return library

    async def write(paths, durations, names, about, notes):
        compared.append(names)
        return compare.Comparison(f"Cops {len(compared)}", "H", "Who wins?", "E", ["a"], [[0, 0]])

    async def film(plan, paths, durations, names, voice, destination):
        make_video(destination, "720x1280", 20)
        return 20.0

    async def notes(db, channel):
        return ""

    monkeypatch.setattr(service.recordings, "fetch_library", fetch)
    monkeypatch.setattr(service.insights, "owner_notes", notes)
    monkeypatch.setattr(compare, "write_comparison", write)
    monkeypatch.setattr(compare, "make_comparison_video", film)
    monkeypatch.setattr(settings, "AUTOPILOT_MAX_VIDEOS_PER_RUN", 4)
    await add_channel(db, story_types=["topic"], topic="GTA", hashtags="#gta6")
    run = await Autopilot.run(db)
    assert (run.videos_made, run.problems) == (4, [])
    assert compared == [["GTA 5", "GTA 6"]] * 2 and fake_stories == ["topic"] * 2
    texts = [s.description for s, _ in await ChannelService.queue(db) if s.title.startswith("Cops")]
    assert texts == ["Who wins?\n\nBy Dope\n\n#gta6 #Shorts"] * 2


async def test_every_video_is_also_posted_on_the_copying_channel(async_db_session, fake_stories):
    db = async_db_session
    first = await add_channel(db, name="Main", slots=["12:00"], hashtags="#mine")
    copy = {"platform": "instagram", "content_mode": "manual", "copy_from": first.id, "slots": ["12:00"]}
    await add_channel(db, name="Insta", hashtags="#reels", **copy)
    await add_channel(db, name="Paused", is_active=False, **copy)
    run = await Autopilot.run(db)
    queue = await ChannelService.queue(db)
    assert sorted({c.name for _, c in queue}) == ["Insta", "Main"] and len(queue) == run.videos_made * 2
    both = [(s, c) for s, c in queue if s.render_job_id == queue[0][0].render_job_id]
    assert len({s.scheduled_time for s, _ in both}) == 1 and {s.status for s, _ in both} == {"scheduled"}
    texts = {c.name: s.description for s, c in both}
    assert texts["Insta"].endswith("#reels #storytime") and texts["Main"].endswith("#mine #storytime #Shorts")


async def test_one_bad_video_does_not_stop_the_channel(async_db_session, fake_stories, monkeypatch):
    db = async_db_session
    db.add(Channel(platform="youtube", name="Tales", slots=["10:00", "14:00"], content_mode="stories", story_types=["crazy"], auto_approve=True))
    await db.commit()
    checks = []

    async def check(path):
        checks.append(path)
        if len(checks) == 1:
            raise service.audit.AuditError("The words are cut off.")

    monkeypatch.setattr(service.audit, "check", check)
    run = await Autopilot.run(db)
    assert run.videos_made >= 1 and run.problems == [] and len(checks) == run.videos_made + 1
