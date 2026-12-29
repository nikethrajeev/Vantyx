"""Production Readiness Repair Verification Tests.

Verifies:
1. Cloudflare R2 persistent storage enforcement in production (refuses silent ephemeral fallback).
2. Gemini AI provider real invocation path (header auth, no query-param secret leakage, truthful fallback).
3. YouTube OAuth Render callback URL, Fernet token encryption at rest, and Astro Rebel channel safety lock.
4. Scheduler remains stopped when ORCHESTRATION_ENABLED=false.
"""

import os
import tempfile
from unittest.mock import AsyncMock, MagicMock, patch
import pytest

from app.core.config import settings
from app.core.security import decrypt_token, encrypt_token
from app.db.models.production import RenderJob
from app.db.models.source import VideoSource
from app.modules.distribution.service import DistributionService
from app.modules.intelligence.service import GeminiAIProvider, HeuristicAIProvider, IntelligenceService
from app.modules.storage.persistent_storage import PersistentStorageError, PersistentStorageService


@pytest.mark.asyncio
async def test_production_refuses_ephemeral_local_storage_without_r2(monkeypatch):
    """In production, missing R2/cloud storage credentials must raise PersistentStorageError."""
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    monkeypatch.setattr(settings, "STORAGE_PROVIDER", "r2")
    monkeypatch.setattr(settings, "R2_ACCOUNT_ID", "")
    monkeypatch.setattr(settings, "R2_ACCESS_KEY_ID", "")
    monkeypatch.setattr(settings, "R2_SECRET_ACCESS_KEY", "")
    monkeypatch.setattr(settings, "S3_ENDPOINT_URL", "")
    monkeypatch.setattr(settings, "S3_ACCESS_KEY_ID", "")
    monkeypatch.setattr(settings, "S3_SECRET_ACCESS_KEY", "")
    monkeypatch.setattr(settings, "SUPABASE_URL", "")
    monkeypatch.setattr(settings, "SUPABASE_SERVICE_ROLE_KEY", "")

    status = PersistentStorageService.get_storage_status()
    assert status["is_persistent"] is False
    assert status["status"] == "ephemeral_local"

    ok, msg = PersistentStorageService.test_connection()
    assert ok is False
    assert "not configured" in msg.lower()

    job = RenderJob(candidate_id=1, source_id=1, status="rendering", progress_pct=90.0)
    with tempfile.NamedTemporaryFile(suffix=".mp4", delete=False) as f:
        f.write(b"\x00" * 2048)
        tmp_mp4 = f.name

    try:
        with pytest.raises(PersistentStorageError, match="Persistent object storage"):
            await PersistentStorageService.upload_render_artifacts(job, tmp_mp4)
    finally:
        if os.path.exists(tmp_mp4):
            os.remove(tmp_mp4)


@pytest.mark.asyncio
async def test_r2_upload_and_distribution_retrieval_handoff(monkeypatch, tmp_path):
    """Verify R2 client config, video + thumbnail upload keys, and on-demand retrieval."""
    monkeypatch.setattr(settings, "STORAGE_PROVIDER", "r2")
    monkeypatch.setattr(settings, "R2_ACCOUNT_ID", "0123456789abcdef0123456789abcdef")
    monkeypatch.setattr(settings, "R2_ACCESS_KEY_ID", "r2_test_access")
    monkeypatch.setattr(settings, "R2_SECRET_ACCESS_KEY", "r2_test_secret")
    monkeypatch.setattr(settings, "R2_BUCKET_NAME", "vantyx-renders")
    monkeypatch.setattr(settings, "EXPORT_DIR", str(tmp_path / "exports"))

    assert PersistentStorageService.get_active_provider() == "r2"
    st = PersistentStorageService.get_storage_status()
    assert st["is_persistent"] is True
    assert st["status"] == "healthy"
    assert "Cloudflare R2" in st["message"]

    mp4_file = tmp_path / "short_42.mp4"
    mp4_file.write_bytes(b"MP4_TEST_PAYLOAD" * 200)
    thumb_file = tmp_path / "thumb_42.jpg"
    thumb_file.write_bytes(b"JPG_TEST_PAYLOAD" * 50)

    uploaded_store = {}

    def fake_upload(self, local_path, key, content_type="application/octet-stream"):
        uploaded_store[key] = open(local_path, "rb").read()
        return f"{self.endpoint_url}/{self.bucket_name}/{key}"

    def fake_download(self, key, dest_path):
        os.makedirs(os.path.dirname(dest_path), exist_ok=True)
        with open(dest_path, "wb") as out:
            out.write(uploaded_store[key])

    job = RenderJob(id=42, candidate_id=1, source_id=1, status="completed", progress_pct=100.0)
    with patch("app.modules.storage.persistent_storage.AwsSigV4Client.upload_file", fake_upload), \
         patch("app.modules.storage.persistent_storage.AwsSigV4Client.download_file", fake_download):
        v_key, v_url, t_key = await PersistentStorageService.upload_render_artifacts(
            job, str(mp4_file), str(thumb_file), require_persistent=True
        )
        assert v_key is not None and v_key.endswith("short_42.mp4")
        assert t_key is not None and t_key.endswith("thumb_42.jpg")
        assert "0123456789abcdef0123456789abcdef.r2.cloudflarestorage.com" in v_url

        # Simulate Render container without local file
        job.output_file_path = "/ephemeral/runner/gone/short_42.mp4"
        job.thumbnail_path = "/ephemeral/runner/gone/thumb_42.jpg"
        job.storage_key = v_key
        job.thumbnail_storage_key = t_key

        retrieved_mp4 = await PersistentStorageService.ensure_local_media_available(job)
        retrieved_thumb = await PersistentStorageService.ensure_local_thumbnail_available(job)
        assert retrieved_mp4 is not None and os.path.exists(retrieved_mp4)
        assert open(retrieved_mp4, "rb").read() == mp4_file.read_bytes()
        assert retrieved_thumb is not None and os.path.exists(retrieved_thumb)
        assert open(retrieved_thumb, "rb").read() == thumb_file.read_bytes()


@pytest.mark.asyncio
async def test_gemini_provider_uses_header_auth_and_never_leaks_key_in_url(monkeypatch):
    """Verify Gemini provider invokes the configured model with x-goog-api-key header (not URL query string)."""
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "")
    assert isinstance(IntelligenceService.get_provider(), HeuristicAIProvider)

    monkeypatch.setattr(settings, "GEMINI_API_KEY", "AIza_test_header_key_12345")
    provider = IntelligenceService.get_provider()
    assert isinstance(provider, GeminiAIProvider)

    source = VideoSource(
        id=99,
        video_id="dQw4w9WgXcQ",
        title="GTA 6 Heist Gameplay",
        source_url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        duration_seconds=120,
    )

    captured = {}

    class FakeResponse:
        status_code = 200
        def json(self):
            return {
                "candidates": [{
                    "content": {
                        "parts": [{
                            "text": '{"scenes": [{"start_time": 10, "end_time": 36, "scene_label": "Vault Breach", "description": "Action peak", "action_intensity": 0.92, "excitement_score": 0.88, "tags": ["heist"]}]}'
                        }]
                    }
                }]
            }

    async def fake_post(self, url, headers=None, json=None):
        captured["url"] = url
        captured["headers"] = headers or {}
        return FakeResponse()

    with patch("httpx.AsyncClient.post", fake_post):
        scenes = await provider.analyze_video(source, scene_cuts=[10.0, 36.0, 80.0])

    assert "key=" not in captured["url"]
    assert captured["url"].endswith(f"/models/{settings.GEMINI_MODEL}:generateContent")
    assert captured["headers"].get("x-goog-api-key") == "AIza_test_header_key_12345"
    assert provider.last_used_provider == "gemini"
    assert len(scenes) == 1
    assert scenes[0]["provider_used"] == "gemini"
    assert scenes[0]["start_time"] == 10.0
    assert scenes[0]["end_time"] == 36.0


def test_youtube_oauth_render_callback_encryption_and_astro_rebel_binding(monkeypatch):
    """Verify Render OAuth callback URL, Fernet token encryption, and Astro Rebel Channel ID."""
    monkeypatch.setattr(settings, "YOUTUBE_CLIENT_ID", "test-client-id.apps.googleusercontent.com")
    monkeypatch.setattr(settings, "YOUTUBE_CLIENT_SECRET", "test-client-secret")
    monkeypatch.setattr(
        settings,
        "YOUTUBE_REDIRECT_URI",
        "https://vantyx-xni7.onrender.com/api/v1/distribution/oauth/callback",
    )

    info = DistributionService.get_oauth_authorization_url()
    assert info["configured"] is True
    assert "https%3A%2F%2Fvantyx-xni7.onrender.com%2Fapi%2Fv1%2Fdistribution%2Foauth%2Fcallback" in info["auth_url"]
    assert "youtube.upload" in info["auth_url"]
    assert settings.PRIMARY_CHANNEL_ID == "UCNnzSZVbCPwVtluQZNfiiWg"

    # Verify Fernet token encryption round-trip
    raw_tok = "ya29.sample_oauth_token_value_123456"
    enc = encrypt_token(raw_tok)
    assert enc != raw_tok
    assert decrypt_token(enc) == raw_tok


@pytest.mark.asyncio
async def test_scheduler_does_not_start_when_orchestration_disabled(monkeypatch):
    """Verify FastAPI lifespan does not start AutonomousScheduler when ORCHESTRATION_ENABLED=false."""
    from app.core.scheduler import AutonomousScheduler
    from app.main import create_application

    AutonomousScheduler.stop()
    monkeypatch.setattr(settings, "ORCHESTRATION_ENABLED", False)

    app = create_application()
    async with app.router.lifespan_context(app):
        assert AutonomousScheduler.get_status()["is_running"] is False
