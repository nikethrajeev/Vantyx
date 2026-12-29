"""Unit tests for Cloud Media Ingestion and Persistent Video Storage (Phase 2 Blocker Resolution)."""

import os
import tempfile
from pathlib import Path
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.models.selection import CandidateClip
from app.db.models.intake import IntakeBatch
from app.db.models.production import RenderJob
from app.db.models.rights import RightsRecord
from app.db.models.source import VideoSource
from app.modules.media_resolution.media_resolver import (
    AuthorizedStreamAcquisitionResolver,
    CompositeAuthorizedMediaResolver,
)
from app.modules.storage.persistent_storage import (
    AwsSigV4Client,
    PersistentStorageService,
    SupabaseStorageClient,
    _infer_s3_region,
)


@pytest.mark.asyncio
async def test_persistent_storage_local_fallback(async_db_session: AsyncSession):
    """Test that PersistentStorageService handles local fallback safely when cloud is not configured."""
    assert not PersistentStorageService.is_cloud_storage_configured()

    job = RenderJob(
        candidate_id=1,
        source_id=1,
        status="completed",
        progress_pct=100.0,
        output_file_path=None,
    )
    async_db_session.add(job)
    await async_db_session.commit()
    await async_db_session.refresh(job)

    # Missing file raises FileNotFoundError
    with pytest.raises(FileNotFoundError):
        await PersistentStorageService.upload_render_artifacts(job, "non_existent_file.mp4")

    # When cloud is not configured, upload returns None without errors
    with tempfile.NamedTemporaryFile(suffix=".mp4", delete=False) as f:
        f.write(b"\x00" * 2048)
        dummy_mp4 = f.name

    try:
        s_key, s_url, thumb_key = await PersistentStorageService.upload_render_artifacts(
            job, dummy_mp4
        )
        assert s_key is None
        assert s_url is None
        assert thumb_key is None

        # Ensure local media returns existing path
        job.output_file_path = dummy_mp4
        retrieved = await PersistentStorageService.ensure_local_media_available(job)
        assert retrieved == dummy_mp4
    finally:
        if os.path.exists(dummy_mp4):
            os.remove(dummy_mp4)


@pytest.mark.asyncio
async def test_authorized_stream_acquisition_resolver_rights_check(async_db_session: AsyncSession):
    """Test that AuthorizedStreamAcquisitionResolver blocks unauthorized sources."""
    resolver = AuthorizedStreamAcquisitionResolver()

    # 1. Source with no rights record
    unauth_source = VideoSource(
        source_url="https://www.youtube.com/watch?v=unauthorized1",
        title="Unauthorized Video",
        video_id="unauth12345",
        discovery_method="manual_import",
    )
    async_db_session.add(unauth_source)
    await async_db_session.commit()
    await async_db_session.refresh(unauth_source)

    res = await resolver.resolve_media(async_db_session, unauth_source)
    assert not res.resolved
    assert res.status == "blocked"
    assert "No rights record registered" in res.message

    # 2. Source with unpermitted rights status
    rights = RightsRecord(
        source_id=unauth_source.id,
        permission_status="public_domain",  # Not own_gameplay or authorized
        commercial_use_allowed=False,
    )
    async_db_session.add(rights)
    await async_db_session.commit()

    res2 = await resolver.resolve_media(async_db_session, unauth_source)
    assert not res2.resolved
    assert res2.status == "blocked"
    assert "not authorized for acquisition" in res2.message


@pytest.mark.asyncio
async def test_composite_media_resolver_includes_stream_acquisition(async_db_session: AsyncSession):
    """Verify that CompositeAuthorizedMediaResolver has the stream acquisition resolver registered."""
    composite = CompositeAuthorizedMediaResolver()
    assert hasattr(composite, "stream_acquisition_resolver")
    assert isinstance(composite.stream_acquisition_resolver, AuthorizedStreamAcquisitionResolver)


def test_aws_sigv4_client_construction():
    """Verify standard library SigV4 client builds valid request structures."""
    client = AwsSigV4Client(
        endpoint_url="https://test-account.r2.cloudflarestorage.com",
        bucket_name="test-bucket",
        access_key="test-access-key",
        secret_key="test-secret-key",
        region="auto",
    )
    assert client.endpoint_url == "https://test-account.r2.cloudflarestorage.com"
    assert client.bucket_name == "test-bucket"
    # Verify signing key generation
    sig_key = client._get_signature_key("20261128")
    assert isinstance(sig_key, bytes)
    assert len(sig_key) == 32


def test_backblaze_b2_region_inference_and_detection(monkeypatch):
    """Verify Backblaze B2 S3 endpoint auto-infers region and reports persistent storage."""
    assert _infer_s3_region("https://s3.us-west-004.backblazeb2.com") == "us-west-004"
    assert _infer_s3_region("https://s3.eu-central-003.backblazeb2.com") == "eu-central-003"
    assert _infer_s3_region("https://s3.us-west-004.backblazeb2.com", "us-east-005") == "us-east-005"

    monkeypatch.setattr(settings, "STORAGE_PROVIDER", "b2")
    monkeypatch.setattr(settings, "S3_ENDPOINT_URL", "https://s3.us-west-004.backblazeb2.com")
    monkeypatch.setattr(settings, "S3_BUCKET_NAME", "vantyx-private")
    monkeypatch.setattr(settings, "S3_ACCESS_KEY_ID", "004testkeyid")
    monkeypatch.setattr(settings, "S3_SECRET_ACCESS_KEY", "K004testsecretkey")

    assert PersistentStorageService.get_active_provider() == "b2"
    assert PersistentStorageService.is_cloud_storage_configured() is True
    st = PersistentStorageService.get_storage_status()
    assert st["is_persistent"] is True
    assert st["status"] == "healthy"
    assert st["region"] == "us-west-004"
    assert "Backblaze B2" in st["message"]


def test_supabase_storage_provider_detection(monkeypatch):
    """Verify Supabase Storage provider detection and client construction (no credit card option)."""
    monkeypatch.setattr(settings, "STORAGE_PROVIDER", "supabase")
    monkeypatch.setattr(settings, "SUPABASE_URL", "https://abc123.supabase.co")
    monkeypatch.setattr(settings, "SUPABASE_SERVICE_ROLE_KEY", "eyJ_test_service_role")
    monkeypatch.setattr(settings, "SUPABASE_STORAGE_BUCKET", "vantyx-renders")

    assert PersistentStorageService.get_active_provider() == "supabase"
    client = PersistentStorageService._get_client()
    assert isinstance(client, SupabaseStorageClient)
    st = PersistentStorageService.get_storage_status()
    assert st["is_persistent"] is True
    assert st["active_provider"] == "supabase"


def test_production_local_storage_reported_as_ephemeral(monkeypatch):
    """Verify production with local disk only is truthfully flagged as ephemeral_local."""
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    monkeypatch.setattr(settings, "STORAGE_PROVIDER", "local")
    monkeypatch.setattr(settings, "S3_ENDPOINT_URL", "")
    monkeypatch.setattr(settings, "S3_ACCESS_KEY_ID", "")
    monkeypatch.setattr(settings, "S3_SECRET_ACCESS_KEY", "")
    monkeypatch.setattr(settings, "R2_ACCOUNT_ID", "")
    monkeypatch.setattr(settings, "R2_ACCESS_KEY_ID", "")
    monkeypatch.setattr(settings, "R2_SECRET_ACCESS_KEY", "")
    monkeypatch.setattr(settings, "SUPABASE_URL", "")
    monkeypatch.setattr(settings, "SUPABASE_SERVICE_ROLE_KEY", "")

    st = PersistentStorageService.get_storage_status()
    assert st["is_persistent"] is False
    assert st["status"] == "ephemeral_local"
    assert "ephemeral" in st["message"].lower()


@pytest.mark.asyncio
async def test_quarantine_preserves_cloud_persisted_render_jobs(async_db_session: AsyncSession):
    """Verify Render stateless containers do NOT quarantine completed renders stored in cloud."""
    from app.modules.production.service import ProductionService

    cloud_job = RenderJob(
        candidate_id=1,
        source_id=1,
        status="completed",
        progress_pct=100.0,
        output_file_path="/nonexistent/runner/path/short.mp4",
        storage_key="renders/2026-12-01/short.mp4",
        storage_url="https://s3.us-west-004.backblazeb2.com/vantyx-renders/renders/2026-12-01/short.mp4",
    )
    local_orphan = RenderJob(
        candidate_id=1,
        source_id=1,
        status="completed",
        progress_pct=100.0,
        output_file_path="/nonexistent/local/orphan.mp4",
        storage_key=None,
    )
    async_db_session.add_all([cloud_job, local_orphan])
    await async_db_session.commit()
    await async_db_session.refresh(cloud_job)
    await async_db_session.refresh(local_orphan)

    quarantined = await ProductionService.quarantine_orphaned_jobs(async_db_session)
    await async_db_session.refresh(cloud_job)
    await async_db_session.refresh(local_orphan)

    assert quarantined >= 1
    assert cloud_job.status == "completed"
    assert local_orphan.status == "failed"
