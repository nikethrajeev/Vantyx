"""Channel request and response schemas."""

import re
from datetime import datetime
from typing import Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.config import settings

ContentMode = Literal["manual", "clips", "stories"]
StoryType = Literal["news", "drama", "horror", "facts", "topic", "animated", "crazy"]


def _clean_slots(slots: List[str]) -> List[str]:
    for slot in slots:
        if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", slot):
            raise ValueError(f"'{slot}' is not a time like 09:00")
    return sorted(set(slots))


class ChannelCreate(BaseModel):
    platform: Literal["youtube", "instagram"]
    name: str = Field(..., min_length=1, max_length=128)
    hashtags: Optional[str] = Field(None, max_length=512)
    slots: List[str] = Field(
        default_factory=lambda: list(settings.DEFAULT_PUBLISH_SLOTS), min_length=1, max_length=24
    )
    auto_approve: bool = False
    visibility: Literal["public", "unlisted", "private"] = "public"
    content_mode: ContentMode = "manual"
    topic: Optional[str] = Field(None, max_length=300)
    story_types: List[StoryType] = []
    voice: Optional[str] = Field(None, max_length=32)
    copy_from: Optional[int] = None

    _slots = field_validator("slots")(_clean_slots)


class ChannelUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=128)
    hashtags: Optional[str] = Field(None, max_length=512)
    slots: Optional[List[str]] = Field(None, min_length=1, max_length=24)
    auto_approve: Optional[bool] = None
    visibility: Optional[Literal["public", "unlisted", "private"]] = None
    is_active: Optional[bool] = None
    content_mode: Optional[ContentMode] = None
    topic: Optional[str] = Field(None, max_length=300)
    story_types: Optional[List[StoryType]] = None
    voice: Optional[str] = Field(None, max_length=32)
    copy_from: Optional[int] = None

    @field_validator("slots")
    @classmethod
    def _slots(cls, value: Optional[List[str]]) -> Optional[List[str]]:
        return _clean_slots(value) if value else value


class ChannelResponse(BaseModel):
    """Never includes tokens."""

    id: int
    platform: str
    name: str
    hashtags: Optional[str] = None
    slots: List[str]
    auto_approve: bool
    visibility: str
    is_active: bool
    is_connected: bool
    handle: Optional[str] = None
    is_mock: bool = False
    content_mode: str = "manual"
    topic: Optional[str] = None
    story_types: Optional[List[str]] = None
    voice: Optional[str] = None
    copy_from: Optional[int] = None

    model_config = ConfigDict(from_attributes=True)


class SetupItem(BaseModel):
    name: str
    ready: bool
    help: str


class AutopilotStatus(BaseModel):
    setup: List[SetupItem]
    voices: Dict[str, str]
    can_start: bool
    last_run_at: Optional[datetime] = None
    last_run_status: Optional[str] = None
    videos_made: int = 0
    problems: List[str] = []


class PopularShort(BaseModel):
    title: str
    views: int
    url: str
    channel: str

    model_config = ConfigDict(from_attributes=True)


class VideoNumbers(BaseModel):
    title: str
    url: str
    published_at: datetime
    views: int
    likes: int
    comments: int


class ChannelNumbers(BaseModel):
    subscribers: int
    views: int
    videos: List[VideoNumbers]


class QueueItem(BaseModel):
    id: int
    channel_id: int
    channel_name: str
    platform: str
    render_job_id: int
    title: str
    description: Optional[str] = None
    scheduled_time: datetime
    status: str
    publish_url: Optional[str] = None
    error_message: Optional[str] = None
    is_mock: bool = False


class QueueItemUpdate(BaseModel):
    title: Optional[str] = Field(None, min_length=1, max_length=100)
    scheduled_time: Optional[datetime] = None
    description: Optional[str] = Field(None, max_length=2000)


class RecordingCreate(BaseModel):
    filename: str = Field(..., min_length=1, max_length=255)
    size: int = Field(..., gt=0)
    note: str = Field("", max_length=300)
    label: str = Field("", max_length=24)
    compare_to: Optional[int] = None
    library: bool = False
    credit: str = Field("", max_length=300)


class Recording(BaseModel):
    id: int
    channel_id: int
    name: str
    status: str  # uploading | waiting | working | done | failed | library
    credit: str = ""
    clips: int = 0
    problem: Optional[str] = None
    part_bytes: int


class ScheduleRequest(BaseModel):
    render_job_id: int
    channel_ids: List[int] = Field(..., min_length=1, max_length=50)
