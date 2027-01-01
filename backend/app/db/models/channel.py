"""Publishing destinations (YouTube and Instagram channels)."""

from datetime import datetime
from typing import List, Optional

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin


class Channel(Base, TimestampMixin):
    """One YouTube or Instagram channel with its own slots, hashtags and approval rule."""

    __tablename__ = "channels"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    platform: Mapped[str] = mapped_column(String(16), index=True, nullable=False)  # youtube | instagram
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    hashtags: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    slots: Mapped[List[str]] = mapped_column(JSON, nullable=False)  # ["09:00", ...] in settings.TIMEZONE
    auto_approve: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    visibility: Mapped[str] = mapped_column(String(16), default="public", nullable=False)  # YouTube only
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    # What the autopilot makes for this channel
    content_mode: Mapped[str] = mapped_column(
        String(16), default="manual", server_default="manual", nullable=False
    )  # manual | clips | stories
    topic: Mapped[Optional[str]] = mapped_column(String(300), nullable=True)
    story_types: Mapped[Optional[List[str]]] = mapped_column(JSON, nullable=True)  # news | drama | horror | facts
    voice: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    copy_from: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)  # also post what this channel gets

    # Filled in when the channel is connected
    external_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    handle: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    youtube_account_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("youtube_accounts.id", ondelete="SET NULL"), nullable=True
    )
    access_token: Mapped[Optional[str]] = mapped_column(Text, nullable=True)  # Instagram, encrypted
    token_expiry: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    @property
    def is_connected(self) -> bool:
        return bool(self.external_id and (self.youtube_account_id or self.access_token))
