"""Serves the built dashboard and the public information pages from the API server."""

from html import escape
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles

from app.core.config import settings

ABOUT = """
<h1>VANTYX</h1>
<p>VANTYX is a private tool that helps its owner make short videos and publish them to the owner's own YouTube and
Instagram channels. It is not a public service, and nobody else can sign up.</p>
<h2>How it uses YouTube</h2>
<p>The owner connects a YouTube channel with Google sign-in. VANTYX then uses YouTube API Services to read that
channel's name and its videos' titles and view counts, to upload the owner's videos to it, and to correct the
descriptions of videos it uploaded when the owner asks. It never deletes videos or changes anything else.</p>
<p><a href="/privacy">Privacy policy</a> · <a href="/terms">Terms</a> · <a href="/">Owner sign-in</a></p>
"""

PRIVACY = """
<h1>VANTYX privacy policy</h1>
<p>Last updated: 30 December 2026</p>
<p>VANTYX is used only by its owner, with the owner's own channels.</p>
<h2>What is stored</h2>
<ul>
<li>The ID, name, handle and picture of each connected YouTube or Instagram channel.</li>
<li>The access tokens those services issue, encrypted, so approved videos can be posted.</li>
<li>The videos VANTYX makes, with their titles, descriptions and posting times.</li>
</ul>
<h2>How it is used</h2>
<p>Only to upload the owner's videos to the owner's channels, correct their descriptions, and see which of the owner's
videos do well. Video titles and view counts are sent to Google's Gemini when it helps write or pick the next video. Data from Google or Instagram accounts is never sold,
shared, used for advertising, or used to train AI models. The database, server and file storage are run by hosting
providers on the owner's behalf.</p>
<h2>Google and YouTube</h2>
<p>VANTYX uses YouTube API Services. The <a href="https://www.youtube.com/t/terms">YouTube Terms of Service</a> and the
<a href="https://policies.google.com/privacy">Google Privacy Policy</a> apply. VANTYX's use of information received from
Google APIs follows the <a href="https://developers.google.com/terms/api-services-user-data-policy">Google API Services
User Data Policy</a>, including its Limited Use requirements.</p>
<h2>Removing access</h2>
<p>Pressing Disconnect on a channel deletes its stored tokens. Access can also be removed at any time in
<a href="https://myaccount.google.com/connections">Google account settings</a> or in Instagram's settings.</p>
<h2>Contact</h2>
<p><a href="{contact}">{contact}</a></p>
"""

TERMS = """
<h1>VANTYX terms</h1>
<p>VANTYX is a private tool for its owner's own use and is provided as it is, without any warranty. Videos are published
under the <a href="https://www.youtube.com/t/terms">YouTube Terms of Service</a> and
<a href="https://help.instagram.com/581066165581870">Instagram Terms of Use</a>.</p>
<p><a href="/about">About VANTYX</a> · <a href="/privacy">Privacy policy</a></p>
"""

PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>VANTYX</title><style>body{{max-width:42rem;margin:3rem auto;padding:0 1.25rem;font:1rem/1.6 system-ui,sans-serif;
background:#090909;color:#eae8e3}}a{{color:#d49a45}}h1,h2{{line-height:1.25}}</style></head><body>{body}</body></html>"""


def _add_page(app: FastAPI, path: str, body: str) -> None:
    html = PAGE.format(body=body.replace("{contact}", escape(settings.CONTACT_URL, quote=True)))

    @app.get(path, response_class=HTMLResponse, include_in_schema=False)
    async def page() -> str:
        return html


def add_website(app: FastAPI) -> bool:
    """Add the public pages, and the dashboard when it was built. Call after every API route is registered."""
    _add_page(app, "/about", ABOUT)
    _add_page(app, "/privacy", PRIVACY)
    _add_page(app, "/terms", TERMS)

    if not settings.DASHBOARD_DIR:
        return False
    folder = Path(settings.DASHBOARD_DIR).resolve()
    index = folder / "index.html"
    if not index.is_file():
        return False
    app.mount("/assets", StaticFiles(directory=folder / "assets"), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    async def dashboard(path: str) -> FileResponse:
        # Every other address is a screen inside the dashboard, but a mistyped API address stays an error
        if path == "api" or path.startswith("api/"):
            raise HTTPException(status_code=404, detail="Not Found")
        return FileResponse(index, headers={"Cache-Control": "no-cache"})

    return True
