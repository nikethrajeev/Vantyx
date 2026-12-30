"""The dashboard and public pages are served next to the API."""

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

from app.core.config import Settings, settings
from app.main import create_application
from app.web import add_website


@pytest.fixture
def site(monkeypatch, tmp_path):
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets" / "app.js").write_text("ok")
    (tmp_path / "index.html").write_text("<p>dashboard</p>")
    (tmp_path.parent / "secret.txt").write_text("secret")
    monkeypatch.setattr(settings, "DASHBOARD_DIR", str(tmp_path))
    return TestClient(create_application())


def test_dashboard_screens_and_files_load(site):
    for path in ("/", "/channels", "/channels?connected=x"):
        assert "dashboard" in site.get(path).text
    assert site.get("/assets/app.js").text == "ok"


def test_api_still_answers_and_stays_locked(site, monkeypatch):
    assert site.get("/api/v1/health").json()["status"] == "ok"
    assert site.get("/api/v1/not-a-route").status_code == 404
    monkeypatch.setattr(settings, "OWNER_PASSWORD", "a long test password")
    assert site.get("/api/v1/channels").status_code == 401
    assert site.get("/").status_code == 200


def test_files_outside_the_dashboard_are_not_served(site):
    for path in ("/assets/../../secret.txt", "/assets/%2e%2e/%2e%2e/secret.txt", "/..%2fsecret.txt"):
        assert "secret" not in site.get(path).text


def test_public_pages_need_no_dashboard(monkeypatch):
    monkeypatch.setattr(settings, "DASHBOARD_DIR", "")
    app = FastAPI()
    assert add_website(app) is False
    page = TestClient(app).get("/privacy").text
    assert "Limited Use" in page and settings.CONTACT_URL in page


def test_public_address_replaces_localhost_only():
    online = Settings(
        _env_file=None, RENDER_EXTERNAL_URL="https://x.onrender.com", DASHBOARD_DIR="/app/dashboard",
        FRONTEND_URL="http://localhost:5173", YOUTUBE_REDIRECT_URI="http://localhost:8000/api/v1/distribution/oauth/callback",
        INSTAGRAM_REDIRECT_URI="https://custom.example/cb",
    )
    assert online.FRONTEND_URL == "https://x.onrender.com"
    assert online.YOUTUBE_REDIRECT_URI == "https://x.onrender.com/api/v1/distribution/oauth/callback"
    assert online.INSTAGRAM_REDIRECT_URI == "https://custom.example/cb"
