"""VANTYX Health Check Endpoints.

Provides /health for basic service liveness and /health/ready for
verifying dependency readiness (database connectivity, Redis, Celery, AI, OAuth, disk storage).
"""

import os
import shutil
import time
from datetime import datetime, timezone
from fastapi import APIRouter, status
import redis

from app.core.celery_app import check_celery_worker_availability
from app.core.config import settings
from app.db.session import check_db_connectivity, get_async_session_maker
from app.schemas.health import ComponentHealth, HealthResponse, ReadinessResponse

router = APIRouter()


def _get_execution_mode_label() -> str:
    if settings.is_github_actions_execution:
        return "DISTRIBUTED GITHUB_ACTIONS"
    if settings.is_local_task_execution:
        return "LOCAL IN-PROCESS"
    return "DISTRIBUTED CELERY"


@router.get(
    "/health",
    response_model=HealthResponse,
    status_code=status.HTTP_200_OK,
    summary="Liveness Probe",
    description="Returns basic liveness and application runtime metadata.",
)
async def liveness_probe() -> HealthResponse:
    """Check basic API liveness."""
    return HealthResponse(
        status="ok",
        app=settings.PROJECT_NAME,
        version="0.1.0",
        environment=settings.ENVIRONMENT,
        execution_mode=_get_execution_mode_label(),
        timestamp=datetime.now(timezone.utc),
    )


@router.get(
    "/health/ready",
    response_model=ReadinessResponse,
    status_code=status.HTTP_200_OK,
    summary="Readiness Probe",
    description="Probes internal dependencies (PostgreSQL, Redis, Celery, Storage, External APIs) to verify overall readiness.",
)
async def readiness_probe() -> ReadinessResponse:
    """Check readiness of all system dependencies and external integration boundaries."""
    # 1. Database Connectivity
    start_time = time.perf_counter()
    is_db_connected, db_message = await check_db_connectivity()
    db_latency_ms = round((time.perf_counter() - start_time) * 1000, 2)
    db_health = ComponentHealth(
        status="healthy" if is_db_connected else "unreachable",
        message=db_message,
        latency_ms=db_latency_ms if is_db_connected else None,
    )

    # 2. Redis Cache & Queue Broker
    redis_start = time.perf_counter()
    real_redis_connected = False
    redis_latency = None
    redis_err_msg = None
    try:
        r = redis.from_url(settings.REDIS_URL, socket_connect_timeout=0.2, socket_timeout=0.2)
        r.ping()
        real_redis_connected = True
        redis_latency = round((time.perf_counter() - redis_start) * 1000, 2)
    except Exception as exc:
        redis_err_msg = type(exc).__name__

    if real_redis_connected:
        redis_health = ComponentHealth(
            status="healthy",
            message=f"Redis broker online at {settings.REDIS_URL}",
            latency_ms=redis_latency,
        )
    elif settings.is_github_actions_execution:
        redis_health = ComponentHealth(
            status="offline",
            message="Redis not required (distributed tasks offloaded to GitHub Actions runner).",
            latency_ms=None,
        )
    else:
        # NEVER report Redis as healthy or online unless a real connection succeeds
        if settings.is_local_task_execution and not settings.is_production:
            redis_health = ComponentHealth(
                status="offline",
                message=f"Redis broker offline ({redis_err_msg or 'Unreachable'}). Not required for local in-process execution.",
                latency_ms=None,
            )
        else:
            redis_health = ComponentHealth(
                status="unreachable" if settings.is_production else "degraded",
                message=f"Redis broker offline ({redis_err_msg or 'Unreachable'}).",
                latency_ms=None,
            )

    # 3. Celery Worker Pool
    worker_info = check_celery_worker_availability()
    worker_health = ComponentHealth(
        status=worker_info["status"],
        message=worker_info["message"],
        latency_ms=None,
    )

    # 4. YouTube OAuth Integration Status
    from app.modules.distribution.service import DistributionService
    oauth_client_id, oauth_client_secret, _ = DistributionService.get_oauth_client_config()
    oauth_configured = bool(oauth_client_id and oauth_client_secret)
    if oauth_configured and not settings.MOCK_YOUTUBE_PUBLISHING:
        oauth_status = "healthy"
        oauth_msg = "OAuth credentials configured (Live YouTube publishing enabled)"
    elif oauth_configured and settings.MOCK_YOUTUBE_PUBLISHING:
        oauth_status = "mock_mode"
        oauth_msg = "OAuth credentials configured, but MOCK_YOUTUBE_PUBLISHING=true (safe mock mode active)"
    else:
        oauth_status = "mock_mode"
        oauth_msg = "OAuth credentials missing (set YOUTUBE_CLIENT_ID & YOUTUBE_CLIENT_SECRET; mock publishing active)"
    oauth_health = ComponentHealth(
        status=oauth_status,
        message=oauth_msg,
        latency_ms=None,
    )

    # 5. Multimodal AI Provider
    ai_configured = bool(settings.GEMINI_API_KEY and settings.GEMINI_API_KEY.strip())
    ai_health = ComponentHealth(
        status="healthy" if ai_configured else "heuristic_fallback",
        message=(
            "Google Gemini Multimodal API active (gemini-2.5-flash)"
            if ai_configured
            else "GEMINI_API_KEY unset: Heuristic rule-based segmentation engine active (visual frame AI disabled)"
        ),
        latency_ms=None,
    )

    # 6. Persistent Storage & Disk Capacity
    try:
        from app.modules.storage.persistent_storage import PersistentStorageService
        storage_info = PersistentStorageService.get_storage_status()
        if storage_info["is_persistent"]:
            storage_health = ComponentHealth(
                status="healthy",
                message=storage_info["message"],
                latency_ms=None,
            )
        elif settings.is_production:
            storage_health = ComponentHealth(
                status="ephemeral_local",
                message=storage_info["message"],
                latency_ms=None,
            )
        else:
            data_dir = os.path.abspath(settings.DATA_DIR)
            os.makedirs(data_dir, exist_ok=True)
            total, used, free = shutil.disk_usage(data_dir)
            free_gb = round(free / (1024**3), 2)
            is_disk_ok = free_gb > 1.0  # Require > 1 GB free space for video rendering
            storage_health = ComponentHealth(
                status="healthy" if is_disk_ok else "degraded",
                message=f"Storage path {data_dir}: {free_gb} GB free",
                latency_ms=None,
            )
    except Exception as exc:
        storage_health = ComponentHealth(
            status="degraded",
            message=f"Storage inspection error: {exc}",
            latency_ms=None,
        )

    # Compute overall readiness
    mode_str = _get_execution_mode_label()

    if settings.is_github_actions_execution:
        critical_healthy = is_db_connected and storage_health.status == "healthy" and worker_health.status == "healthy"
    elif settings.is_local_task_execution and not settings.is_production:
        critical_healthy = is_db_connected and storage_health.status == "healthy"
    else:
        critical_healthy = is_db_connected and redis_health.status == "healthy" and worker_health.status == "healthy"

    overall_status = "ready" if critical_healthy else "degraded"

    return ReadinessResponse(
        status=overall_status,
        execution_mode=mode_str,
        timestamp=datetime.now(timezone.utc),
        components={
            "database": db_health,
            "redis": redis_health,
            "celery_worker": worker_health,
            "youtube_oauth": oauth_health,
            "ai_provider": ai_health,
            "storage": storage_health,
        },
    )
