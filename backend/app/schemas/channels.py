"""Channel request and response schemas."""

import re
from datetime import datetime
from typing import List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.config import settings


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

    _slots = field_validator("slots")(_clean_slots)


class ChannelUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=128)
    hashtags: Optional[str] = Field(None, max_length=512)
    slots: Optional[List[str]] = Field(None, min_length=1, max_length=24)
    auto_approve: Optional[bool] = None
    visibility: Optional[Literal["public", "unlisted", "private"]] = None
    is_active: Optional[bool] = None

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

    model_config = ConfigDict(from_attributes=True)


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
    title: str = Field(..., min_length=1, max_length=100)


class ScheduleRequest(BaseModel):
    render_job_id: int
    channel_ids: List[int] = Field(..., min_length=1, max_length=50)
