"""Multi-channel routing, approval, publishing and owner sign-in."""

import json
import uuid
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from sqlalchemy import delete, select

from app.core import auth
from app.core.config import settings
from app.core.security import decrypt_token, encrypt_token
from app.db.models.channel import Channel
from app.db.models.distribution import PublishSchedule, YouTubeAccount
from app.db.models.production import RenderJob
from app.db.models.rights import RightsRecord
from app.db.models.selection import CandidateClip
from app.db.models.source import VideoSource
from app.db.session import get_async_engine
from app.modules.channels import publishers
from app.modules.channels.publishers import InstagramClient, PublishError, PublishResult
from app.modules.channels.service import ChannelService
from app.modules.distribution.service import DistributionService
from app.modules.storage.persistent_storage import PersistentStorageService

API = "/api/v1/channels"


def open_connections() -> int:
    """Free databases hang up on idle connections, so slow work must not hold one."""
    return get_async_engine().pool.checkedout()


@pytest.fixture(autouse=True)
async def clean_channels(async_db_session, monkeypatch):
    monkeypatch.setattr(settings, "MOCK_YOUTUBE_PUBLISHING", True)
    monkeypatch.setattr(settings, "MOCK_INSTAGRAM_PUBLISHING", True)
    yield
    await async_db_session.rollback()
    await async_db_session.execute(delete(PublishSchedule))
    await async_db_session.execute(delete(Channel))
    await async_db_session.commit()


@pytest.fixture
async def video(async_db_session, tmp_path):
    db = async_db_session
    path = tmp_path / "short.mp4"
    path.write_bytes(b"0" * 4096)
    source = VideoSource(video_id=uuid.uuid4().hex[:11], title="Heist", source_url="https://youtu.be/x")
    db.add(source)
    await db.flush()
    db.add(RightsRecord(source_id=source.id, permission_status="own_gameplay", commercial_use_allowed=True))
    clip = CandidateClip(
        source_id=source.id, start_time=0, end_time=25, duration_seconds=25,
        title_suggestion="GTA 6: Vault Escape #Shorts", overall_score=90,
    )
    db.add(clip)
    await db.flush()
    job = RenderJob(
        candidate_id=clip.id, source_id=source.id, status="completed",
        output_file_path=str(path), storage_key="renders/short.mp4",
    )
    db.add(job)
    await db.commit()
    return job


async def make_channel(client, platform="youtube", **extra):
    body = {"platform": platform, "name": f"{platform}-{uuid.uuid4().hex[:5]}", **extra}
    response = await client.post(API, json=body)
    assert response.status_code == 201, response.text
    return response.json()


async def queue(client, job, *channels):
    return await client.post(
        f"{API}/queue", json={"render_job_id": job.id, "channel_ids": [c["id"] for c in channels]}
    )


async def make_due(db, schedule_id):
    schedule = await db.get(PublishSchedule, schedule_id, populate_existing=True)
    schedule.scheduled_time = datetime.now(timezone.utc) - timedelta(minutes=1)
    await db.commit()
    return schedule


async def test_one_video_goes_to_each_chosen_channel_with_its_own_details(async_client, video):
    yt = await make_channel(async_client, hashtags="GTA6 gaming", slots=["10:30"])
    ig = await make_channel(async_client, "instagram", hashtags="#reels", slots=["18:00"], auto_approve=True)
    await make_channel(async_client)  # not chosen

    items = (await queue(async_client, video, yt, ig)).json()

    assert {i["channel_id"] for i in items} == {yt["id"], ig["id"]}
    by_platform = {i["platform"]: i for i in items}
    assert by_platform["youtube"]["status"] == "awaiting_approval"
    assert by_platform["instagram"]["status"] == "scheduled"
    assert by_platform["youtube"]["description"].endswith("#GTA6 #gaming #Shorts")
    assert by_platform["instagram"]["description"].endswith("#reels")
    assert "AstroRebel" not in by_platform["instagram"]["description"]


async def test_same_video_cannot_be_queued_twice_on_a_channel(async_client, video):
    channel = await make_channel(async_client)
    assert (await queue(async_client, video, channel)).status_code == 201
    assert (await queue(async_client, video, channel)).status_code == 400


async def test_channels_do_not_compete_for_slots(async_client, video):
    a = await make_channel(async_client, slots=["12:00"])
    b = await make_channel(async_client, slots=["12:00"])
    items = (await queue(async_client, video, a, b)).json()
    assert items[0]["scheduled_time"] == items[1]["scheduled_time"]


async def test_nothing_is_posted_before_approval(async_client, async_db_session, video):
    channel = await make_channel(async_client)
    item = (await queue(async_client, video, channel)).json()[0]
    await make_due(async_db_session, item["id"])

    assert (await async_client.post("/api/v1/distribution/publish-due")).json()["total_due"] == 0
    forced = await async_client.post(f"/api/v1/distribution/publish/{item['id']}?force_live=true")
    assert forced.status_code == 400

    approved = (await async_client.post(f"{API}/queue/{item['id']}/approve")).json()
    assert approved["status"] == "scheduled"
    assert datetime.fromisoformat(approved["scheduled_time"]).replace(tzinfo=timezone.utc) > datetime.now(timezone.utc)

    await make_due(async_db_session, item["id"])
    result = (await async_client.post("/api/v1/distribution/publish-due")).json()
    assert [r["status"] for r in result["results"]] == ["published"]
    assert result["results"][0]["is_mock"] is True


async def test_unconnected_channel_fails_instead_of_pretending(async_client, async_db_session, video, monkeypatch):
    monkeypatch.setattr(settings, "MOCK_YOUTUBE_PUBLISHING", False)
    channel = await make_channel(async_client, auto_approve=True)
    item = (await queue(async_client, video, channel)).json()[0]
    published = await ChannelService.publish(async_db_session, await make_due(async_db_session, item["id"]))
    assert published.status == "failed"
    assert "Connect" in published.error_message


async def test_each_youtube_channel_uses_its_own_login(async_client, async_db_session, video, monkeypatch):
    monkeypatch.setattr(settings, "MOCK_YOUTUBE_PUBLISHING", False)
    db = async_db_session
    sent = []

    async def fake_upload(token, path, title, description, tags, visibility, ai_generated=False, publish_at=None):
        assert open_connections() == 0
        sent.append((token, visibility))
        return PublishResult(f"vid{len(sent)}", "https://youtube.com/shorts/x")

    monkeypatch.setattr("app.modules.channels.service.publish_youtube", fake_upload)
    for n in ("one", "two"):
        channel = await make_channel(async_client, auto_approve=True)
        account = YouTubeAccount(
            channel_id=f"UC_{n}_{uuid.uuid4().hex[:6]}", channel_title=n, is_active=False,
            access_token=encrypt_token(f"token-{n}"), token_expiry=datetime.now(timezone.utc) + timedelta(hours=1),
        )
        db.add(account)
        await db.commit()
        await ChannelService.attach_youtube(db, await db.get(Channel, channel["id"]), account)
        item = (await queue(async_client, video, channel)).json()[0]
        assert (await ChannelService.publish(db, await make_due(db, item["id"]))).status == "published"

    assert sent == [("token-one", "public"), ("token-two", "public")]


async def test_a_video_is_only_claimed_once(async_client, async_db_session, video):
    channel = await make_channel(async_client, auto_approve=True)
    item = (await queue(async_client, video, channel)).json()[0]
    schedule = await make_due(async_db_session, item["id"])
    await ChannelService.publish(async_db_session, schedule)
    with pytest.raises(ValueError):
        await ChannelService.publish(async_db_session, schedule)


async def test_instagram_gets_a_temporary_link_and_refreshes_its_login(
    async_client, async_db_session, video, monkeypatch
):
    monkeypatch.setattr(settings, "MOCK_INSTAGRAM_PUBLISHING", False)
    db = async_db_session
    channel = await make_channel(async_client, "instagram", auto_approve=True)
    row = await db.get(Channel, channel["id"])
    row.external_id, row.access_token = "178", encrypt_token("old")
    row.token_expiry = datetime.now(timezone.utc) + timedelta(days=3)
    await db.commit()
    sent = []

    async def refresh(token):
        return "new", datetime.now(timezone.utc) + timedelta(days=60)

    async def publish(token, user_id, url, caption, ai_generated=False):
        assert open_connections() == 0
        sent.append((token, user_id, url, caption))
        return PublishResult("9", "https://instagram.com/reel/9")

    async def link(job, expires_seconds=3600):
        return "https://files.example/short.mp4?sig=1"

    monkeypatch.setattr(InstagramClient, "refresh", refresh)
    monkeypatch.setattr(InstagramClient, "publish_reel", publish)
    monkeypatch.setattr(PersistentStorageService, "temporary_url", link)
    item = (await queue(async_client, video, channel)).json()[0]
    result = await ChannelService.publish(db, await make_due(db, item["id"]))

    assert result.status == "published", result.error_message
    assert sent[0][:3] == ("new", "178", "https://files.example/short.mp4?sig=1")
    assert "Vault Escape" in sent[0][3]
    await db.refresh(row)
    assert decrypt_token(row.access_token) == "new"


async def test_instagram_reel_flow_waits_for_processing(monkeypatch):
    calls = []
    states = iter(["IN_PROGRESS", "FINISHED"])

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        if request.url.path.endswith("/media"):
            return httpx.Response(200, json={"id": "c1"})
        if request.url.path.endswith("/c1"):
            return httpx.Response(200, json={"status_code": next(states)})
        if request.url.path.endswith("/media_publish"):
            return httpx.Response(200, json={"id": "m1"})
        return httpx.Response(500)  # link lookup fails, yet the reel is live

    real = httpx.AsyncClient
    monkeypatch.setattr(
        publishers.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw)
    )
    monkeypatch.setattr(InstagramClient, "POLL_SECONDS", 0)
    result = await InstagramClient.publish_reel("t", "178", "https://x/v.mp4", "hi")
    assert result.external_id == "m1"
    assert [path.rsplit("/", 1)[1] for _, path in calls] == ["media", "c1", "c1", "media_publish", "m1"]


async def test_youtube_upload_sends_the_file_and_visibility(monkeypatch, tmp_path):
    path = tmp_path / "v.mp4"
    path.write_bytes(b"abc" * 1000)
    seen = {}

    async def handler(request: httpx.Request) -> httpx.Response:
        body = await request.aread()
        if request.method == "POST":
            seen["metadata"] = body
            return httpx.Response(200, headers={"Location": "https://upload.example/session"})
        seen["file"] = body
        return httpx.Response(200, json={"id": "abc123"})

    real = httpx.AsyncClient
    monkeypatch.setattr(
        publishers.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw)
    )
    result = await publishers.publish_youtube("t", str(path), "T", "D", ["a"], "public")
    assert result.url.endswith("/abc123")
    assert b'"privacyStatus":"public"' in seen["metadata"].replace(b" ", b"")
    assert seen["file"] == path.read_bytes()


async def test_login_link_connects_only_the_channel_it_was_made_for(async_client, async_db_session, monkeypatch):
    monkeypatch.setattr(settings, "YOUTUBE_CLIENT_ID", "id")
    monkeypatch.setattr(settings, "YOUTUBE_CLIENT_SECRET", "secret")
    channel = await make_channel(async_client)
    url = (await async_client.post(f"{API}/{channel['id']}/connect")).json()["auth_url"]
    state = parse_qs(urlparse(url).query)["state"][0]
    response = await async_client.get(
        "/api/v1/distribution/oauth/callback", params={"code": "mock_auth_code_1", "state": state}
    )
    assert "connected=" in response.headers["location"]
    listed = (await async_client.get(API)).json()
    assert [c["is_connected"] for c in listed] == [True]
    assert "token" not in str(listed).lower()
    assert await ChannelService.channel_from_state(async_db_session, state + "x", "youtube") is None


async def test_batches_remember_their_channels(async_client, async_db_session, video):
    channel = await make_channel(async_client)
    url = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
    bad = await async_client.post("/api/v1/discovery/sources/batch", json={"urls": [url], "channel_ids": [99999]})
    assert bad.status_code == 400
    ok = await async_client.post(
        "/api/v1/discovery/sources/batch", json={"urls": [url], "channel_ids": [channel["id"]]}
    )
    assert ok.status_code == 201
    # Nothing chosen: the video is kept but not sent to a channel by accident
    assert await DistributionService.allocate_daily_slots_for_renders(async_db_session, [video]) == []
    queued = await DistributionService.allocate_daily_slots_for_renders(
        async_db_session, [video], channel_ids=[channel["id"]]
    )
    assert [s.channel_id for s in queued] == [channel["id"]]


async def test_interrupted_upload_is_flagged_not_repeated(async_client, async_db_session, video):
    channel = await make_channel(async_client, auto_approve=True)
    item = (await queue(async_client, video, channel)).json()[0]
    schedule = await async_db_session.get(PublishSchedule, item["id"])
    schedule.status = "publishing"
    schedule.updated_at = datetime.now(timezone.utc) - timedelta(hours=1)
    await async_db_session.commit()
    await ChannelService.fail_interrupted(async_db_session)
    await async_db_session.refresh(schedule)
    assert schedule.status == "failed"


async def test_youtube_gets_approved_videos_early_and_publishes_them_itself(
    async_client, async_db_session, video, monkeypatch
):
    monkeypatch.setattr(settings, "MOCK_YOUTUBE_PUBLISHING", False)
    db = async_db_session
    sent = []

    async def fake_upload(*args, ai_generated=False, publish_at=None):
        sent.append(publish_at)
        return PublishResult("vid", "https://youtube.com/shorts/vid")

    monkeypatch.setattr("app.modules.channels.service.publish_youtube", fake_upload)
    soon = await make_channel(async_client, auto_approve=True)
    waiting = await make_channel(async_client)
    unlisted = await make_channel(async_client, auto_approve=True, visibility="unlisted")
    instagram = await make_channel(async_client, "instagram", auto_approve=True)
    account = YouTubeAccount(
        channel_id=f"UC_{uuid.uuid4().hex[:8]}", channel_title="x", access_token=encrypt_token("t"),
        token_expiry=datetime.now(timezone.utc) + timedelta(hours=1),
    )
    db.add(account)
    await db.commit()
    await ChannelService.attach_youtube(db, await db.get(Channel, soon["id"]), account)
    items = (await queue(async_client, video, soon, waiting, unlisted, instagram)).json()
    first = await db.get(PublishSchedule, next(i["id"] for i in items if i["channel_id"] == soon["id"]))
    first.scheduled_time = datetime.now(timezone.utc) + timedelta(hours=5)
    await db.commit()
    when = first.scheduled_time

    result = (await async_client.post("/api/v1/distribution/publish-due")).json()
    assert [r["status"] for r in result["results"]] == ["uploaded"]  # only the approved public YouTube one
    assert sent == [when]
    assert (await async_client.post("/api/v1/distribution/publish-due")).json()["total_due"] == 0

    await make_due(db, first.id)
    states = {i["channel_id"]: i["status"] for i in (await async_client.get(f"{API}/queue")).json()}
    assert states[soon["id"]] == "published"
    assert states[waiting["id"]] == "awaiting_approval"
    assert states[unlisted["id"]] == states[instagram["id"]] == "scheduled"
    assert len(sent) == 1


async def test_scheduled_youtube_uploads_are_private_until_their_time(monkeypatch, tmp_path):
    seen = []

    async def handler(request: httpx.Request) -> httpx.Response:
        seen.append((await request.aread()).replace(b" ", b""))
        if request.method == "POST":
            return httpx.Response(200, headers={"Location": "https://upload.example/s"})
        return httpx.Response(200, json={"id": "v"})

    real = httpx.AsyncClient
    monkeypatch.setattr(
        publishers.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw)
    )
    path = tmp_path / "v.mp4"
    path.write_bytes(b"x")
    india = timezone(timedelta(hours=5, minutes=30))
    await publishers.publish_youtube(
        "t", str(path), "T", "D", [], "public", publish_at=datetime(2027, 1, 1, 10, 0, tzinfo=india)
    )
    assert b'"privacyStatus":"private"' in seen[0] and b'"publishAt":"2027-01-01T04:30:00Z"' in seen[0]


async def test_descriptions_can_be_corrected_on_youtube(async_client, async_db_session, video, monkeypatch):
    db, saved = async_db_session, []
    old = {"title": "T", "categoryId": "20", "tags": ["a"], "description": "old", "channelId": "x"}

    def handler(request: httpx.Request) -> httpx.Response:
        assert open_connections() == 0
        if request.method == "PUT":
            assert request.url.params["part"] == "snippet"  # leaves the planned public time alone
            saved.append(json.loads(request.content))
            return httpx.Response(200, json={})
        return httpx.Response(200, json={"items": [{"snippet": old}]})

    real = httpx.AsyncClient
    monkeypatch.setattr(
        publishers.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw)
    )
    channel = await make_channel(async_client)
    item = (await async_client.post(f"{API}/queue", json={"render_job_id": video.id, "channel_ids": [channel["id"]]})).json()[0]
    url = f"{API}/queue/{item['id']}"
    assert (await async_client.patch(url, json={"description": "before upload"})).json()["description"] == "before upload"
    assert not saved

    account = YouTubeAccount(
        channel_id=uuid.uuid4().hex, channel_title="x", access_token=encrypt_token("t"), refresh_token=encrypt_token("r"),
        token_expiry=datetime.now(timezone.utc) + timedelta(hours=1), scopes="youtube.upload",
    )
    db.add(account)
    await db.flush()
    row = await db.get(Channel, channel["id"])
    row.youtube_account_id, row.external_id, row.handle = account.id, account.channel_id, "@mine"
    schedule = await db.get(PublishSchedule, item["id"])
    schedule.status, schedule.is_mock, schedule.youtube_video_id = "uploaded", False, "vid"
    await db.commit()
    refused = await async_client.patch(url, json={"description": "new"})
    assert refused.status_code == 400 and "Reconnect" in refused.text

    account.scopes = "https://www.googleapis.com/auth/youtube.force-ssl"
    await db.commit()
    assert (await async_client.patch(url, json={"description": "new"})).json()["description"] == "new"
    assert saved == [{"id": "vid", "snippet": {"title": "T", "categoryId": "20", "tags": ["a"], "description": "new"}}]
    assert (await async_client.patch(url, json={"title": "x"})).status_code == 400

    other = YouTubeAccount(channel_id="another", channel_title="y", access_token="x")
    with pytest.raises(ValueError, match="choose @mine"):
        await ChannelService.attach_youtube(db, row, other)


async def test_times_of_videos_removed_on_youtube_are_free_again(async_client, async_db_session, video, monkeypatch):
    db = async_db_session
    status = {"kept": {"privacyStatus": "private", "publishAt": "2030-01-01T00:00:00Z"}, "hidden": {"privacyStatus": "private"}}
    answers = [httpx.Response(200, json={"items": [{"id": k, "status": v} for k, v in status.items()]}), httpx.Response(500)]

    def handler(request: httpx.Request) -> httpx.Response:
        assert open_connections() == 0 and request.url.params["id"] == "deleted,hidden,kept"
        return answers[0]

    real = httpx.AsyncClient
    monkeypatch.setattr(
        publishers.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw)
    )
    channel = await make_channel(async_client)
    account = YouTubeAccount(
        channel_id=uuid.uuid4().hex, channel_title="x", access_token=encrypt_token("t"), refresh_token=encrypt_token("r"),
        token_expiry=datetime.now(timezone.utc) + timedelta(hours=1),
    )
    db.add(account)
    await db.flush()
    row = await db.get(Channel, channel["id"])
    row.youtube_account_id, row.external_id = account.id, account.channel_id
    await db.commit()
    for day, name in enumerate(("kept", "hidden", "deleted"), 1):
        db.add(PublishSchedule(
            candidate_id=video.candidate_id, render_job_id=video.id, channel_id=row.id, platform="youtube", title="T",
            scheduled_time=datetime.now(timezone.utc) + timedelta(days=day), slot_name="09:00", timezone="Asia/Kolkata",
            target_channel="x", privacy_status="public", status="published" if name == "hidden" else "uploaded", is_mock=False, youtube_video_id=name,
        ))
        await db.commit()

    async def states():
        rows = await db.execute(select(PublishSchedule.youtube_video_id, PublishSchedule.status))
        return dict(rows.all())

    answers.reverse()
    with pytest.raises(PublishError):  # no answer is not the same as no videos
        await ChannelService.forget_removed(db, row)
    assert set((await states()).values()) == {"uploaded", "published"}
    answers.reverse()
    await db.refresh(row)
    assert await ChannelService.forget_removed(db, row) == 2
    assert await states() == {"kept": "uploaded", "hidden": "cancelled", "deleted": "cancelled"}


# ---------------- Sign-in ----------------

async def test_password_protects_the_api(async_client, monkeypatch):
    monkeypatch.setattr(settings, "OWNER_PASSWORD", "correct horse battery")
    monkeypatch.setattr(settings, "CRON_SECRET", "cron-secret")
    assert (await async_client.get(API)).status_code == 401
    assert (await async_client.get("/api/v1/health")).status_code == 200
    assert (await async_client.post("/api/v1/auth/login", json={"password": "nope"})).status_code == 401

    tokens = (await async_client.post("/api/v1/auth/login", json={"password": "correct horse battery"})).json()
    signed_in = {"Authorization": f"Bearer {tokens['token']}"}
    assert (await async_client.get(API, headers=signed_in)).status_code == 200

    # The media token opens videos and nothing else
    media = {"token": tokens["media_token"]}
    assert (await async_client.get("/api/v1/production/jobs/999999/stream", params=media)).status_code == 404
    assert (await async_client.get(API, params=media)).status_code == 401
    assert (await async_client.get(API, headers={"Authorization": f"Bearer {media['token']}"})).status_code == 401

    due = "/api/v1/distribution/publish-due"
    assert (await async_client.post(due)).status_code == 401
    assert (await async_client.post(due, headers={"X-Cron-Secret": "cron-secret"})).status_code == 200
    assert (await async_client.post(due, headers=signed_in)).status_code == 200

    # Nobody else can attach their account through the public callback
    callback = await async_client.get(
        "/api/v1/distribution/oauth/callback", params={"code": "mock_auth_code_1", "state": "made-up"}
    )
    assert "expired_login" in callback.headers["location"]

    monkeypatch.setattr(settings, "OWNER_PASSWORD", "a different password")
    assert (await async_client.get(API, headers=signed_in)).status_code == 401


async def test_production_without_a_password_is_closed(async_client, monkeypatch):
    monkeypatch.setattr(auth.settings, "OWNER_PASSWORD", "")
    monkeypatch.setenv("APP_ENV", "production")
    assert (await async_client.get(API)).status_code == 503
    assert (await async_client.post("/api/v1/auth/login", json={"password": ""})).status_code == 503


async def test_expired_token_is_rejected():
    assert auth.read_token(auth.create_token("session", -1)) is None
    assert auth.read_token(auth.create_token("session", 60)) == "session"


async def test_instagram_errors_reach_the_owner():
    with pytest.raises(PublishError, match="bad video"):
        InstagramClient._json(httpx.Response(400, json={"error": {"message": "bad video"}}), "upload")


async def test_youtubes_daily_limit_makes_videos_wait_instead_of_fail(async_client, async_db_session, video, monkeypatch):
    monkeypatch.setattr(settings, "MOCK_YOUTUBE_PUBLISHING", False)
    db = async_db_session
    tries = []

    async def fake_upload(*args, ai_generated=False, publish_at=None):
        tries.append(publish_at)
        if len(tries) == 1:
            raise publishers.DailyLimitError("No more today.")
        return PublishResult(f"vid{len(tries)}", "https://youtube.com/shorts/vid")

    monkeypatch.setattr("app.modules.channels.service.publish_youtube", fake_upload)
    channel = await make_channel(async_client, auto_approve=True)
    account = YouTubeAccount(
        channel_id=f"UC_{uuid.uuid4().hex[:8]}", channel_title="x", access_token=encrypt_token("t"),
        token_expiry=datetime.now(timezone.utc) + timedelta(hours=1),
    )
    db.add(account)
    await db.commit()
    await ChannelService.attach_youtube(db, await db.get(Channel, channel["id"]), account)
    first = await db.get(PublishSchedule, (await queue(async_client, video, channel)).json()[0]["id"])
    copied = {c.key: getattr(first, c.key) for c in PublishSchedule.__table__.columns if c.key not in ("id", "created_at", "updated_at")}
    db.add(PublishSchedule(**{**copied, "scheduled_time": first.scheduled_time + timedelta(hours=1)}))
    await db.commit()

    async def post():
        return (await async_client.post("/api/v1/distribution/publish-due")).json()["results"]

    assert [r["status"] for r in await post()] == ["scheduled"]  # the second video is not even tried
    assert await post() == [] and len(tries) == 1  # the channel rests first
    for schedule in (await db.execute(select(PublishSchedule))).scalars():
        schedule.updated_at = datetime.now(timezone.utc) - timedelta(hours=4)
    await db.commit()
    assert [r["status"] for r in await post()] == ["uploaded", "uploaded"]


async def test_the_numbers_page_shows_only_what_youtube_counts(async_client, async_db_session, monkeypatch):
    from app.modules.autopilot import insights

    def answer(request):
        kind = request.url.path.rsplit("/", 1)[1]
        video = {"snippet": {"title": "Lemons &amp; banks", "publishedAt": "2027-01-02T08:30:00Z"}}
        return httpx.Response(200, json={"items": {
            "channels": [{"statistics": {"subscriberCount": "3", "viewCount": "40"}, "contentDetails": {"relatedPlaylists": {"uploads": "UU"}}}],
            "playlistItems": [{"contentDetails": {"videoId": v}} for v in ("a", "b")],
            "videos": [
                {"id": "a", **video, "statistics": {"viewCount": "40", "likeCount": "2"}, "status": {"privacyStatus": "public"}},
                {"id": "b", **video, "statistics": {}, "status": {"privacyStatus": "private"}},
            ],
        }[kind]})

    monkeypatch.setattr(insights, "client_for", lambda token: httpx.AsyncClient(transport=httpx.MockTransport(answer)))
    db = async_db_session
    channel = await make_channel(async_client)
    assert (await async_client.get(f"{API}/{channel['id']}/numbers")).status_code == 400  # not connected yet
    account = YouTubeAccount(
        channel_id=f"UC_{uuid.uuid4().hex[:8]}", channel_title="x", access_token=encrypt_token("t"),
        token_expiry=datetime.now(timezone.utc) + timedelta(hours=1),
    )
    db.add(account)
    await db.commit()
    await ChannelService.attach_youtube(db, await db.get(Channel, channel["id"]), account)
    numbers = (await async_client.get(f"{API}/{channel['id']}/numbers")).json()
    assert numbers["subscribers"] == 3 and numbers["views"] == 40
    assert [(v["title"], v["views"], v["likes"], v["comments"]) for v in numbers["videos"]] == [("Lemons & banks", 40, 2, 0)]
