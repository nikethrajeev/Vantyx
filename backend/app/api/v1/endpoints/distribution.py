"""VANTYX Distribution & YouTube Publishing Endpoints."""

import asyncio
from datetime import datetime, timezone
import urllib.parse
from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession
from app.core.config import settings
from app.core.logging import logger
from app.db.session import get_db
from app.modules.distribution.service import (
    DistributionService,
    PublishingEligibilityError,
    TimezoneHelper,
)
from app.schemas.distribution import (
    DailySlotsResponse,
    OAuthCallbackRequest,
    OAuthUrlResponse,
    PublishScheduleCreate,
    PublishScheduleResponse,
    PublishTriggerResponse,
    YouTubeAccountResponse,
)

router = APIRouter(prefix="/distribution", tags=["Distribution & Publishing"])


# ---------------- Google OAuth 2.0 Endpoints ----------------

@router.get(
    "/oauth/url",
    response_model=OAuthUrlResponse,
    summary="Get Google OAuth 2.0 Authorization URL",
)
async def get_oauth_url(
    state: Optional[str] = Query(None, description="Optional CSRF state token")
) -> OAuthUrlResponse:
    info = DistributionService.get_oauth_authorization_url(state=state)
    return OAuthUrlResponse(**info)


@router.get(
    "/oauth/callback",
    summary="Handle Google OAuth Authorization Callback via Browser Redirect",
)
async def oauth_callback_browser(
    code: Optional[str] = Query(None, description="Google OAuth authorization code"),
    state: Optional[str] = Query(None, description="CSRF state token"),
    error: Optional[str] = Query(None, description="Google OAuth error response"),
    request: Request = None,
    db: AsyncSession = Depends(get_db),
):
    """Processes browser redirects from Google's OAuth 2.0 authorization server.
    
    Upon successful consent, Google redirects the browser to this endpoint via HTTP GET with ?code=...&state=...
    Exchanges code for encrypted credentials and redirects back to the Distribution dashboard.
    """
    frontend_url = f"{settings.FRONTEND_URL.rstrip('/')}/distribution"

    # 0. A login started from the Channels page belongs to one specific channel
    from app.core import auth
    from app.modules.channels.service import ChannelService

    channel = await ChannelService.channel_from_state(db, state, "youtube")
    if channel:
        from app.api.v1.endpoints.channels import back_to_dashboard

        if error or not code:
            return back_to_dashboard(error="YouTube sign-in was cancelled.")
        name = channel.name
        try:
            account = await DistributionService.exchange_oauth_code(db, code=code, state=state)
            await ChannelService.attach_youtube(db, channel, account)
        except ValueError as exc:
            await db.rollback()
            return back_to_dashboard(error=str(exc))
        except Exception as exc:
            await db.rollback()
            logger.error(f"[Channels] YouTube connection failed: {type(exc).__name__}")
            return back_to_dashboard(error="Could not connect to YouTube. Try again.")
        return back_to_dashboard(connected=name)

    # This route is public, so only accept logins that this server started
    if auth.is_auth_required() and state not in DistributionService._oauth_states:
        return RedirectResponse(url=f"{frontend_url}?error=expired_login", status_code=status.HTTP_302_FOUND)

    # 1. Handle error response returned by Google (e.g. access_denied)
    if error:
        logger.warning(f"Google OAuth authorization denied or failed: {error}")
        if request and "application/json" in request.headers.get("accept", "") and "text/html" not in request.headers.get("accept", ""):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Google OAuth authorization rejected: {error}",
            )
        return RedirectResponse(
            url=f"{frontend_url}?error={urllib.parse.quote(error)}",
            status_code=status.HTTP_302_FOUND,
        )

    # 2. Handle missing code parameter
    if not code:
        if request and "application/json" in request.headers.get("accept", "") and "text/html" not in request.headers.get("accept", ""):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Missing authorization code in OAuth callback",
            )
        return RedirectResponse(
            url=f"{frontend_url}?error=missing_code",
            status_code=status.HTTP_302_FOUND,
        )

    # 3. Exchange code for credentials and channel metadata
    try:
        account = await DistributionService.exchange_oauth_code(db, code=code, state=state)
        # If client explicitly requested JSON (programmatic integration test), return model
        if request and "application/json" in request.headers.get("accept", "") and "text/html" not in request.headers.get("accept", ""):
            return YouTubeAccountResponse.model_validate(account)
        # Otherwise redirect the user's browser back to the distribution dashboard
        return RedirectResponse(
            url=f"{frontend_url}?connected=true",
            status_code=status.HTTP_302_FOUND,
        )
    except Exception as exc:
        logger.error(f"Distribution OAuth exchange failed: {exc}", exc_info=True)
        if request and "application/json" in request.headers.get("accept", "") and "text/html" not in request.headers.get("accept", ""):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"OAuth code exchange failed: {exc}",
            )
        err_msg = urllib.parse.quote(str(exc))
        return RedirectResponse(
            url=f"{frontend_url}?error={err_msg}",
            status_code=status.HTTP_302_FOUND,
        )


@router.post(
    "/oauth/callback",
    response_model=YouTubeAccountResponse,
    summary="Handle OAuth Authorization Callback",
)
async def oauth_callback(
    data: OAuthCallbackRequest,
    db: AsyncSession = Depends(get_db),
) -> YouTubeAccountResponse:
    try:
        account = await DistributionService.exchange_oauth_code(db, code=data.code, state=data.state)
        return YouTubeAccountResponse.model_validate(account)
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"OAuth code exchange failed: {exc}",
        )


@router.get(
    "/oauth/status",
    summary="Get Connected YouTube Channel Identity",
)
@router.get(
    "/channel",
    summary="Get Connected YouTube Channel Identity (Alias)",
)
async def get_channel_status(
    db: AsyncSession = Depends(get_db),
):
    from app.core.config import settings

    account = await DistributionService.get_connected_account(db)
    target_name = settings.PRIMARY_CHANNEL_NAME
    target_id = settings.PRIMARY_CHANNEL_ID
    target_handle = settings.PRIMARY_CHANNEL_HANDLE

    if not account:
        return {
            "authorized": False,
            "channel": None,
            "target_channel": {
                "name": target_name,
                "handle": target_handle,
                "channel_id": target_id,
            },
            "is_target_channel_matched": False,
            "message": f"No active YouTube channel connected. Authorize {target_name} to enable publishing.",
        }

    is_matched = bool(
        account.channel_id == target_id
        or (account.channel_handle and account.channel_handle.lower() == target_handle.lower())
        or target_name.lower() in account.channel_title.lower()
    )

    return {
        "authorized": bool(account.is_active),
        "channel": YouTubeAccountResponse.model_validate(account),
        "target_channel": {
            "name": target_name,
            "handle": target_handle,
            "channel_id": target_id,
        },
        "is_target_channel_matched": is_matched,
        "message": (
            f"Connected to {account.channel_title} ({account.channel_handle or account.channel_id})"
            if is_matched
            else f"Channel Mismatch: Connected to '{account.channel_title}' ({account.channel_handle or account.channel_id}), but target channel is '{target_name}' ({target_handle}). Authorize {target_name} to publish."
        ),
    }


@router.get(
    "/accounts",
    summary="List All Authorized YouTube Channels",
)
@router.get(
    "/channels",
    summary="List All Authorized YouTube Channels (Alias)",
)
async def list_authorized_channels(
    db: AsyncSession = Depends(get_db),
):
    from app.core.config import settings

    accounts = await DistributionService.list_authorized_accounts(db)
    return {
        "target_channel": {
            "name": settings.PRIMARY_CHANNEL_NAME,
            "handle": settings.PRIMARY_CHANNEL_HANDLE,
            "channel_id": settings.PRIMARY_CHANNEL_ID,
        },
        "accounts": [
            {
                **YouTubeAccountResponse.model_validate(acc).model_dump(),
                "is_target_match": bool(
                    acc.channel_id == settings.PRIMARY_CHANNEL_ID
                    or (acc.channel_handle and acc.channel_handle.lower() == settings.PRIMARY_CHANNEL_HANDLE.lower())
                    or settings.PRIMARY_CHANNEL_NAME.lower() in acc.channel_title.lower()
                ),
            }
            for acc in accounts
        ],
    }


@router.post(
    "/channel/select",
    summary="Select Active YouTube Channel for Publishing",
)
@router.post(
    "/accounts/select",
    summary="Select Active YouTube Channel for Publishing (Alias)",
)
async def select_channel(
    channel_id: str = Query(..., description="Channel ID to activate"),
    db: AsyncSession = Depends(get_db),
):
    account = await DistributionService.select_active_account(db, channel_id=channel_id)
    if not account:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Channel {channel_id} is not among authorized accounts.",
        )
    return {
        "success": True,
        "active_channel": YouTubeAccountResponse.model_validate(account),
        "message": f"Switched active channel to {account.channel_title} ({account.channel_id}).",
    }


@router.post(
    "/oauth/disconnect",
    summary="Disconnect YouTube Channel",
)
@router.post(
    "/disconnect",
    summary="Disconnect YouTube Channel (Alias)",
)
async def disconnect_channel(
    db: AsyncSession = Depends(get_db),
):
    disconnected = await DistributionService.disconnect_account(db)
    return {"success": disconnected, "message": "Channel disconnected successfully." if disconnected else "No active channel found."}


# ---------------- Scheduling Calendar Endpoints ----------------

@router.get(
    "/schedule/slots",
    response_model=DailySlotsResponse,
    summary="Get Daily Publishing Slots in Asia/Kolkata",
)
@router.get(
    "/slots",
    response_model=DailySlotsResponse,
    summary="Get Daily Publishing Slots in Asia/Kolkata (Alias)",
)
async def get_daily_slots(
    date: Optional[str] = Query(
        None,
        description="Target date in YYYY-MM-DD (defaults to today in Asia/Kolkata)",
    ),
    target_date: Optional[str] = Query(
        None,
        description="Alias for date parameter (target_date)",
    ),
    db: AsyncSession = Depends(get_db),
) -> DailySlotsResponse:
    target = date or target_date
    if not target:
        now_kolkata = datetime.now(TimezoneHelper.KOLKATA_TZ)
        target = now_kolkata.strftime("%Y-%m-%d")

    return await DistributionService.get_daily_slots(db, target)


@router.post(
    "/schedule",
    response_model=PublishScheduleResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Schedule an Eligible Short for Release",
)
async def create_schedule(
    request: PublishScheduleCreate,
    db: AsyncSession = Depends(get_db),
) -> PublishScheduleResponse:
    try:
        schedule = await DistributionService.create_schedule(db, request)
        return PublishScheduleResponse.model_validate(schedule)
    except PublishingEligibilityError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"Scheduling failed: {exc}")


@router.get(
    "/schedule",
    response_model=List[PublishScheduleResponse],
    summary="List Scheduled Publications",
)
@router.get(
    "/schedules",
    response_model=List[PublishScheduleResponse],
    summary="List Scheduled Publications (Alias)",
)
async def list_schedules(
    status: Optional[str] = Query(None, description="scheduled | publishing | published | failed | cancelled"),
    limit: int = Query(50, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
) -> List[PublishScheduleResponse]:
    schedules = await DistributionService.list_schedules(db, status=status, limit=limit)
    return [PublishScheduleResponse.model_validate(s) for s in schedules]


@router.get(
    "/schedule/{schedule_id}",
    response_model=PublishScheduleResponse,
    summary="Get Schedule Details",
)
async def get_schedule(
    schedule_id: int,
    db: AsyncSession = Depends(get_db),
) -> PublishScheduleResponse:
    schedule = await DistributionService.get_schedule(db, schedule_id)
    if not schedule:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Schedule not found")
    return PublishScheduleResponse.model_validate(schedule)


@router.delete(
    "/schedule/{schedule_id}",
    response_model=PublishScheduleResponse,
    summary="Cancel Publication Schedule",
)
async def cancel_schedule(
    schedule_id: int,
    db: AsyncSession = Depends(get_db),
) -> PublishScheduleResponse:
    try:
        schedule = await DistributionService.cancel_schedule(db, schedule_id)
        if not schedule:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Schedule not found")
        return PublishScheduleResponse.model_validate(schedule)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


# ---------------- Video Upload & Publishing Endpoints ----------------

@router.post(
    "/publish/{schedule_id}",
    response_model=PublishTriggerResponse,
    summary="Execute YouTube Video Upload and Scheduled Publishing",
)
async def publish_video(
    schedule_id: int,
    force_mock: bool = Query(False, description="Force mock upload execution"),
    force_live: bool = Query(False, description="Force live YouTube upload execution with explicit operator consent"),
    db: AsyncSession = Depends(get_db),
) -> PublishTriggerResponse:
    try:
        schedule = await DistributionService.execute_publishing_upload(
            db=db, schedule_id=schedule_id, force_mock=force_mock, force_live=force_live
        )
        return PublishTriggerResponse(
            schedule_id=schedule.id,
            status=schedule.status,
            youtube_video_id=schedule.youtube_video_id,
            publish_url=schedule.publish_url,
            is_mock=schedule.is_mock,
            message="Publication executed successfully" if schedule.status == "published" else f"Publication failed: {schedule.error_message}",
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"Upload failed: {exc}")


@router.post(
    "/publish-due",
    summary="Execute due publishing slots triggered by external cron-job.org heartbeat",
)
async def publish_due_schedules(
    request: Request,
    background: bool = Query(False, description="Return at once, then publish and start a video run if needed (use this from cron services)"),
    db: AsyncSession = Depends(get_db),
):
    """Executes publishing uploads that are currently due according to IST time slots.
    
    Protected by X-Cron-Secret header when settings.CRON_SECRET is configured.
    Enables zero-cost external cron services (e.g. cron-job.org) to drive precise
    slot publication at 09:00, 13:00, 17:00, and 21:00 IST without local machine dependence.
    """
    from app.core import auth

    signed_in = auth.read_token(request.headers.get("Authorization", "").removeprefix("Bearer ")) == auth.SESSION_SCOPE
    if settings.CRON_SECRET and not signed_in:
        provided_secret = request.headers.get("X-Cron-Secret") or request.query_params.get("secret")
        if not provided_secret or provided_secret != settings.CRON_SECRET:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or missing X-Cron-Secret header",
            )

    if background:
        # Instagram can take minutes to process a video, longer than cron services wait
        task = asyncio.create_task(_publish_due_in_background())
        _background_tasks.add(task)
        task.add_done_callback(_background_tasks.discard)
        return {"accepted": True}
    return await _publish_due(db)


_background_tasks: set = set()


async def _publish_due_in_background() -> None:
    from app.db.session import get_async_session_maker

    try:
        async with get_async_session_maker()() as db:
            await _publish_due(db)
            from app.modules.autopilot.service import start_if_needed

            await start_if_needed(db)
    except Exception as exc:
        logger.error(f"[Publish-Due] Background run failed: {exc}")


async def _publish_due(db: AsyncSession) -> dict:
    from app.modules.channels.service import ChannelService

    await ChannelService.fail_interrupted(db)
    await ChannelService.settle_uploaded(db)
    now_utc = datetime.now(timezone.utc)
    due_schedules = await ChannelService.due_schedules(db)
    results = []
    full = set()  # channels that YouTube takes nothing more from today

    for schedule in due_schedules:
        if schedule.channel_id in full:
            continue
        try:
            updated = await DistributionService.execute_publishing_upload(db=db, schedule_id=schedule.id)
            if updated.channel_id and updated.status == "scheduled":
                full.add(updated.channel_id)
            results.append({
                "schedule_id": schedule.id,
                "slot_name": schedule.slot_name,
                "title": schedule.title,
                "status": updated.status,
                "youtube_video_id": updated.youtube_video_id,
                "publish_url": updated.publish_url,
                "is_mock": updated.is_mock,
            })
        except Exception as exc:
            logger.error(f"[Publish-Due] Failed to publish schedule #{schedule.id}: {exc}")
            results.append({
                "schedule_id": schedule.id,
                "slot_name": schedule.slot_name,
                "status": "failed",
                "error": str(exc),
            })

    return {
        "executed_at": now_utc.isoformat(),
        "total_due": len(due_schedules),
        "results": results,
    }

