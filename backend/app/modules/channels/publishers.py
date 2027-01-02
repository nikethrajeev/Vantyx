"""Platform upload clients. Both use the free official APIs."""

import asyncio
import os
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, AsyncIterator, Dict, Optional, Tuple
from urllib.parse import urlencode

import httpx

from app.core.config import settings

RETRYABLE = (429, 500, 502, 503, 504)


@dataclass
class PublishResult:
    external_id: str
    url: str


class PublishError(RuntimeError):
    """An upload failed for a reason worth showing to the owner."""


class DailyLimitError(PublishError):
    """YouTube accepts no more videos from this channel today. Trying again later helps."""


# ---------------- YouTube ----------------

async def _file_chunks(path: str, size: int = 1024 * 1024) -> AsyncIterator[bytes]:
    with open(path, "rb") as f:
        while chunk := await asyncio.to_thread(f.read, size):
            yield chunk


async def publish_youtube(
    access_token: str, path: str, title: str, description: str, tags: list[str], visibility: str,
    ai_generated: bool = False, publish_at: Optional[datetime] = None,
) -> PublishResult:
    """Upload a video. With `publish_at`, YouTube keeps it private and makes it public at that moment."""
    size = os.path.getsize(path)
    metadata = {
        "snippet": {
            "title": title,
            "description": description,
            "tags": tags,
            "categoryId": "20",  # Gaming
        },
        "status": {
            "privacyStatus": visibility,
            "selfDeclaredMadeForKids": False,
            "containsSyntheticMedia": ai_generated,
        },
    }
    if publish_at:
        metadata["status"]["privacyStatus"] = "private"  # required by YouTube for scheduled videos
        metadata["status"]["publishAt"] = publish_at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    headers = {
        "Authorization": f"Bearer {access_token}",
        "X-Upload-Content-Type": "video/mp4",
        "X-Upload-Content-Length": str(size),
    }
    async with httpx.AsyncClient(timeout=30.0) as client:
        for attempt in range(3):
            start = await client.post(
                "https://www.googleapis.com/upload/youtube/v3/videos"
                "?uploadType=resumable&part=snippet,status",
                headers=headers,
                json=metadata,
            )
            if start.status_code not in RETRYABLE:
                break
            await asyncio.sleep(2**attempt)
        if start.status_code != 200 or "Location" not in start.headers:
            if "uploadLimitExceeded" in start.text or "quotaExceeded" in start.text:
                raise DailyLimitError("YouTube takes no more videos today. VANTYX tries again by itself.")
            raise PublishError(f"YouTube refused the upload: {start.text[:300]}")

        # Not retried: a dropped response could mean the video was already created.
        done = await client.put(
            start.headers["Location"],
            headers={"Content-Type": "video/mp4", "Content-Length": str(size)},
            content=_file_chunks(path),
            timeout=600.0,
        )
    if done.status_code not in (200, 201):
        raise PublishError(f"YouTube upload failed: {done.text[:300]}")
    video_id = done.json().get("id")
    if not video_id:
        raise PublishError("YouTube did not return a video ID.")
    return PublishResult(video_id, f"https://youtube.com/shorts/{video_id}")


async def edit_youtube_description(access_token: str, video_id: str, description: str) -> None:
    """Change only the description. YouTube replaces the whole snippet, so the rest is sent back as it was."""
    url = "https://www.googleapis.com/youtube/v3/videos"
    async with httpx.AsyncClient(timeout=30.0, headers={"Authorization": f"Bearer {access_token}"}) as client:
        found = await client.get(url, params={"part": "snippet", "id": video_id})
        if found.status_code != 200:
            raise PublishError(f"YouTube did not show the video: {found.text[:200]}")
        items = found.json().get("items") or []
        if not items:
            raise PublishError("This video is no longer on YouTube.")
        old = items[0]["snippet"]
        keep = ("title", "categoryId", "tags", "defaultLanguage", "defaultAudioLanguage")
        snippet = {key: old[key] for key in keep if key in old} | {"description": description}
        saved = await client.put(url, params={"part": "snippet"}, json={"id": video_id, "snippet": snippet})
        if saved.status_code != 200:
            raise PublishError(f"YouTube refused the change: {saved.text[:200]}")


async def planned_youtube_videos(access_token: str, video_ids: list[str]) -> set[str]:
    """Which of these videos still exist and will become public, or already are."""
    async with httpx.AsyncClient(timeout=20.0, headers={"Authorization": f"Bearer {access_token}"}) as client:
        response = await client.get(
            "https://www.googleapis.com/youtube/v3/videos", params={"part": "status", "id": ",".join(video_ids[:50])}
        )
    if response.status_code != 200:
        raise PublishError(f"YouTube did not show the videos: HTTP {response.status_code}")
    return {
        item["id"] for item in response.json().get("items", [])
        if item["status"].get("publishAt") or item["status"].get("privacyStatus") != "private"
    }


# ---------------- Instagram (API with Instagram Login) ----------------

class InstagramClient:
    GRAPH = "https://graph.instagram.com"
    SCOPES = "instagram_business_basic,instagram_business_content_publish"
    POLL_SECONDS = 5
    MAX_POLLS = 72  # 6 minutes of processing

    @classmethod
    def is_configured(cls) -> bool:
        return bool(settings.INSTAGRAM_APP_ID and settings.INSTAGRAM_APP_SECRET)

    @classmethod
    def authorization_url(cls, state: str) -> str:
        return "https://www.instagram.com/oauth/authorize?" + urlencode(
            {
                "client_id": settings.INSTAGRAM_APP_ID,
                "redirect_uri": settings.INSTAGRAM_REDIRECT_URI,
                "response_type": "code",
                "scope": cls.SCOPES,
                "state": state,
                "force_reauth": "true",  # lets the owner pick a different account each time
            }
        )

    @staticmethod
    def _json(response: httpx.Response, action: str) -> Dict[str, Any]:
        try:
            body = response.json()
        except ValueError:
            body = {}
        if response.status_code != 200 or "error" in body:
            error = body.get("error")
            detail = error.get("message") if isinstance(error, dict) else body.get("error_message")
            raise PublishError(f"Instagram {action} failed: {detail or f'HTTP {response.status_code}'}")
        return body

    @staticmethod
    def _expiry(body: Dict[str, Any]) -> datetime:
        return datetime.now(timezone.utc) + timedelta(seconds=int(body.get("expires_in", 5_184_000)))

    @classmethod
    async def connect(cls, code: str) -> Tuple[str, str, str, datetime]:
        """Exchange a login code. Returns (user_id, username, token, expiry)."""
        async with httpx.AsyncClient(timeout=20.0) as client:
            body = cls._json(
                await client.post(
                    "https://api.instagram.com/oauth/access_token",
                    data={
                        "client_id": settings.INSTAGRAM_APP_ID,
                        "client_secret": settings.INSTAGRAM_APP_SECRET,
                        "grant_type": "authorization_code",
                        "redirect_uri": settings.INSTAGRAM_REDIRECT_URI,
                        "code": code.removesuffix("#_"),
                    },
                ),
                "sign-in",
            )
            short = (body.get("data") or [body])[0]
            granted = short.get("permissions") or ""
            if "instagram_business_content_publish" not in granted:
                raise PublishError("Instagram did not grant permission to publish. Allow it and try again.")
            long_lived = cls._json(
                await client.get(
                    f"{cls.GRAPH}/access_token",
                    params={
                        "grant_type": "ig_exchange_token",
                        "client_secret": settings.INSTAGRAM_APP_SECRET,
                        "access_token": short["access_token"],
                    },
                ),
                "token exchange",
            )
            token = long_lived["access_token"]
            me = cls._json(
                await client.get(
                    f"{cls.GRAPH}/{settings.INSTAGRAM_API_VERSION}/me",
                    params={"fields": "user_id,username", "access_token": token},
                ),
                "profile lookup",
            )
        profile = (me.get("data") or [me])[0]
        return str(profile["user_id"]), profile["username"], token, cls._expiry(long_lived)

    @classmethod
    async def refresh(cls, token: str) -> Tuple[str, datetime]:
        async with httpx.AsyncClient(timeout=20.0) as client:
            body = cls._json(
                await client.get(
                    f"{cls.GRAPH}/refresh_access_token",
                    params={"grant_type": "ig_refresh_token", "access_token": token},
                ),
                "token refresh",
            )
        return body["access_token"], cls._expiry(body)

    @classmethod
    async def publish_reel(
        cls, token: str, user_id: str, video_url: str, caption: str, ai_generated: bool = False
    ) -> PublishResult:
        base = f"{cls.GRAPH}/{settings.INSTAGRAM_API_VERSION}"
        headers = {"Authorization": f"Bearer {token}"}
        async with httpx.AsyncClient(timeout=30.0, headers=headers) as client:
            container = cls._json(
                await client.post(
                    f"{base}/{user_id}/media",
                    json={
                        "media_type": "REELS",
                        "video_url": video_url,
                        "caption": caption,
                        "is_ai_generated": ai_generated,
                    },
                ),
                "upload",
            )["id"]

            for _ in range(cls.MAX_POLLS):
                state = cls._json(
                    await client.get(f"{base}/{container}", params={"fields": "status_code,status"}),
                    "processing check",
                )
                if state.get("status_code") == "FINISHED":
                    break
                if state.get("status_code") in ("ERROR", "EXPIRED"):
                    raise PublishError(f"Instagram could not process the video: {state.get('status')}")
                await asyncio.sleep(cls.POLL_SECONDS)
            else:
                raise PublishError("Instagram took too long to process the video. Try again later.")

            media_id = cls._json(
                await client.post(f"{base}/{user_id}/media_publish", json={"creation_id": container}),
                "publish",
            )["id"]
            url = await cls._permalink(client, f"{base}/{media_id}")
        return PublishResult(str(media_id), url or "https://www.instagram.com/")

    @classmethod
    async def _permalink(cls, client: httpx.AsyncClient, media_url: str) -> Optional[str]:
        # The reel is already live here, so a lookup problem must not report a failure.
        try:
            return cls._json(await client.get(media_url, params={"fields": "permalink"}), "link").get("permalink")
        except (PublishError, httpx.HTTPError):
            return None
