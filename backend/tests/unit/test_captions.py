"""Caption layout and presigned storage links."""

import subprocess

from app.core.config import settings
from app.modules.production.captions import Word, build_ass, hook_from_title
from app.modules.production.hd_rendering_engine import HDRenderConfig, HDRenderingEngine
from app.modules.storage.persistent_storage import AwsSigV4Client


def test_automatic_labels_never_become_hooks():
    assert hook_from_title("GTA 6: Vault Escape #Shorts") == "Vault Escape"
    assert hook_from_title("GTA 6: Segment #3 [00:10 - 00:36] #Shorts") is None
    assert hook_from_title("GTA 6: Unreal Moment #Shorts") is None


def test_nothing_to_show_means_no_subtitles():
    assert build_ass([], None, 1080, 1920) is None


def test_each_word_is_highlighted_in_turn_and_braces_are_escaped():
    ass = build_ass([Word(0.0, 0.4, "look"), Word(0.5, 0.9, "{\\b1}out")], "Big heist", 1080, 1920)
    events = [line for line in ass.splitlines() if line.startswith("Dialogue")]
    assert len(events) == 3
    assert "BIG HEIST" in events[0]
    assert ",0:00:00.00,0:00:00.50," in events[1]
    assert "(/b1)out" in events[2]


def test_captions_change_the_rendered_picture(tmp_path):
    folder = tmp_path / "it's a folder"
    folder.mkdir()
    ffmpeg = settings.get_ffmpeg_executable()
    clip = folder / "in.mp4"
    subprocess.run(
        [ffmpeg, "-y", "-f", "lavfi", "-i", "color=black:s=640x360:r=10:d=2", "-f", "lavfi", "-i",
         "sine=d=2", "-shortest", str(clip)], capture_output=True, check=True,
    )
    ass = folder / "captions.ass"
    ass.write_text(build_ass([Word(0.0, 1.5, "hello")], "Hook", 720, 1280), encoding="utf-8")

    def brightest(subtitle_file):
        out = folder / f"out_{bool(subtitle_file)}.mp4"
        result = HDRenderingEngine.execute_render(
            str(clip), str(out), 0, 2,
            HDRenderConfig(resolution="720x1280", preset="ultrafast", subtitle_file=subtitle_file),
        )
        assert result.is_success, result.error_message
        frame = subprocess.run(
            [ffmpeg, "-ss", "0.5", "-i", str(out), "-vframes", "1", "-f", "rawvideo", "-pix_fmt", "gray", "-"],
            capture_output=True, check=True,
        ).stdout
        return max(frame)

    assert brightest(None) < 40
    assert brightest(str(ass)) > 200


def test_presigned_url_matches_the_aws_documentation_example(monkeypatch):
    """Check the signature against the worked example in the AWS SigV4 query-string docs."""
    from datetime import datetime, timezone

    import app.modules.storage.persistent_storage as storage

    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2013, 5, 24, tzinfo=timezone.utc)

    monkeypatch.setattr(storage, "datetime", Frozen)
    client = AwsSigV4Client(
        endpoint_url="https://examplebucket.s3.amazonaws.com", bucket_name="",
        access_key="AKIAIOSFODNN7EXAMPLE", secret_key="wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY", region="us-east-1",
    )
    monkeypatch.setattr(client, "_object_path", lambda key: f"/{key}")  # the example has no bucket in its path
    url = client.presigned_url("test.txt", 86400)
    assert url.endswith("X-Amz-Signature=aeeed9bbccd4d02ee5c0109b86d86835f995330da4c265957d157751f604d404")
