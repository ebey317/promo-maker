"""Behaviour tests: real footage, voice-matched timing, and model fallback."""

import json
import shutil
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import promo  # noqa: E402


def ffprobe(path, entries):
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", entries,
         "-of", "json", str(path)], capture_output=True, text=True, check=True
    )
    return json.loads(result.stdout)


@pytest.fixture
def voice_clip(tmp_path):
    path = tmp_path / "voice.mp3"
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi",
         "-i", "anullsrc=r=24000:cl=mono", "-t", "1.2", str(path)], check=True
    )
    return path


@pytest.fixture
def fake_voice(monkeypatch, voice_clip):
    async def _speak(text, voice, out):
        shutil.copyfile(voice_clip, out)

    monkeypatch.setattr(promo, "speak", _speak)
    return voice_clip


def still(tmp_path):
    path = tmp_path / "app.png"
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi",
         "-i", "color=c=navy:s=1080x1920", "-frames:v", "1", str(path)], check=True
    )
    return path


def recording(tmp_path):
    path = tmp_path / "screen.mp4"
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi",
         "-i", "testsrc=size=540x960:rate=15", "-t", "2",
         "-c:v", "libx264", "-pix_fmt", "yuv420p", str(path)], check=True
    )
    return path


def assert_vertical_av(path, expected_seconds):
    streams = ffprobe(path, "stream=codec_name,width,height,codec_type")["streams"]
    video = [s for s in streams if s["codec_type"] == "video"][0]
    audio = [s for s in streams if s["codec_type"] == "audio"][0]
    assert video["codec_name"] == "h264"
    assert (video["width"], video["height"]) == (1080, 1920)
    assert audio["codec_name"] == "aac"
    actual = float(ffprobe(path, "format=duration")["format"]["duration"])
    assert abs(actual - expected_seconds) < 0.7, (actual, expected_seconds)


def test_caption_band_never_covers_footage(tmp_path):
    from PIL import Image, ImageChops

    page = tmp_path / "app.html"
    page.write_text(
        "<html><body style='margin:0;background:#ff00ff'>"
        "<div style='position:fixed;left:0;right:0;bottom:0;height:200px;background:#00ff00'>"
        "MESSAGE BOX</div></body></html>"
    )
    scene = {"url": page.as_uri(), "title": "Watch the app"}
    with_caption, without = tmp_path / "with.png", tmp_path / "without.png"
    promo.screenshot_png(scene, with_caption)
    promo.screenshot_png({"url": page.as_uri(), "title": ""}, without)

    a, b = Image.open(with_caption).convert("RGB"), Image.open(without).convert("RGB")
    assert a.size == (1080, 1920)
    footage_h = 1920 - promo.CAPTION_H
    # Nothing drawn in the caption band touches the footage above it.
    top_diff = ImageChops.difference(
        a.crop((0, 0, 1080, footage_h)), b.crop((0, 0, 1080, footage_h))
    )
    assert top_diff.getbbox() is None
    # With no caption, the band is clean background — no message box there.
    band = b.crop((0, footage_h, 1080, 1920))
    assert set(band.getdata()) == {(7, 17, 13)}
    # Footage fills the frame; it is not a small image floating in empty space.
    top = b.crop((0, 0, 1080, footage_h))
    bg = sum(1 for px in top.getdata() if px == (7, 17, 13))
    assert bg / (1080 * footage_h) < 0.05


def test_real_web_app_rendered_frame_has_clean_caption_band(tmp_path, fake_voice):
    import urllib.request
    from PIL import Image, ImageStat

    url = "http://100.101.249.96:18143/"
    try:
        urllib.request.urlopen(url, timeout=5).close()
    except Exception:
        pytest.skip("live web app is unavailable")
    out = tmp_path / "real.mp4"
    promo.make({"brand": "TAHUTI", "scenes": [
        {"type": "screenshot", "url": url, "title": "The real web app", "line": "Look here."}
    ]}, out)
    frame = tmp_path / "frame.png"
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-ss", "0.6", "-i", str(out),
         "-frames:v", "1", str(frame)], check=True
    )
    image = Image.open(frame).convert("RGB")
    assert image.size == (1080, 1920)
    footage_h = 1920 - promo.CAPTION_H
    top = image.crop((0, 0, 1080, footage_h))
    assert sum(ImageStat.Stat(top).var) > 20  # real UI, not empty space
    band = image.crop((0, footage_h, 1080, 1920))
    dark = sum(1 for r, g, b in band.getdata() if r < 60 and g < 60 and b < 60)
    assert dark / (1080 * promo.CAPTION_H) > 0.9  # caption over a dark band


SECRET = "VENICE_SECRET_9f7a3d21"


class FakeVenice(BaseHTTPRequestHandler):
    requests = []
    mode = "success"
    video = b""

    def log_message(self, *args):
        pass

    def _send(self, payload, content_type="application/json", status=200):
        body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
        type(self).requests.append((self.path, body, self.headers.get("Authorization", "")))
        if self.path.endswith("/video/quote"):
            self._send({"quote": 0.3065})
        elif self.path.endswith("/video/queue"):
            if type(self).mode == "bad_queue":
                self._send({"error": "insufficient balance"}, status=402)
            else:
                self._send({"model": body["model"], "queue_id": "queue-1",
                            "download_url": "http://127.0.0.1:%d/video/file" % self.server.server_port})
        elif self.path.endswith("/video/retrieve"):
            if type(self).mode == "failed_job":
                self._send({"status": "FAILED", "error": "content policy"})
            else:
                self._send({"status": "COMPLETED"})
        else:
            self._send({"error": "unknown path"}, status=404)

    def do_GET(self):
        type(self).requests.append((self.path, None, self.headers.get("Authorization", "")))
        if self.path == "/video/file":
            self._send(type(self).video, content_type="video/mp4")
        else:
            self._send({"error": "not found"}, status=404)


@pytest.fixture
def venice(tmp_path):
    video = tmp_path / "clip.mp4"
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi",
         "-i", "testsrc=size=540x960:rate=15", "-t", "1",
         "-c:v", "libx264", "-pix_fmt", "yuv420p", str(video)], check=True
    )
    FakeVenice.requests = []
    FakeVenice.mode = "success"
    FakeVenice.video = video.read_bytes()
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeVenice)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()
    thread.join(timeout=5)


def test_ai_clip_dry_run_makes_no_request(tmp_path, venice, capsys):
    out = tmp_path / "dry.mp4"
    result = promo.fetch_ai_clip(
        {"prompt": "A ninja opens a browser."}, out,
        confirm=False, base=venice, key=SECRET,
    )
    assert result is False and not out.exists()
    assert FakeVenice.requests == []
    printed = capsys.readouterr().out
    assert "A ninja opens a browser." in printed
    assert "no network call" in printed
    assert SECRET not in printed


def test_ai_clip_confirm_calls_quote_queue_poll_download(tmp_path, venice, capsys):
    out = tmp_path / "clip.mp4"
    result = promo.fetch_ai_clip(
        {"prompt": "A ninja opens a browser.", "resolution": "480p"}, out,
        confirm=True, base=venice, key=SECRET, sleep=lambda _: None,
    )
    assert result is True and out.read_bytes() == FakeVenice.video
    paths = [path for path, _body, _auth in FakeVenice.requests]
    assert paths == [
        "/video/quote", "/video/queue", "/video/retrieve", "/video/file"
    ]
    assert FakeVenice.requests[0][1]["resolution"] == "480p"
    assert FakeVenice.requests[1][1]["prompt"] == "A ninja opens a browser."
    assert all(auth == f"Bearer {SECRET}" for _p, _b, auth in FakeVenice.requests[:3])
    printed = capsys.readouterr().out
    assert "0.306" in printed
    assert SECRET not in printed


def test_ai_clip_failed_job_is_a_plain_error(tmp_path, venice, capsys):
    FakeVenice.mode = "failed_job"
    try:
        promo.fetch_ai_clip(
            {"prompt": "A ninja opens a browser."}, tmp_path / "failed.mp4",
            confirm=True, base=venice, key=SECRET, sleep=lambda _: None,
        )
    except RuntimeError as exc:
        assert str(exc) == "Venice video job failed"
        assert SECRET not in str(exc)
    else:
        raise AssertionError("a failed job must raise")
    assert SECRET not in capsys.readouterr().out


def test_ai_clip_scene_renders_with_caption_and_voice(tmp_path, fake_voice, venice, capsys):
    spec = {"brand": "TAHUTI", "scenes": [{
        "type": "ai_clip", "prompt": "A ninja opens a browser.", "title": "AI clip",
        "line": "Watch this."
    }]}
    out = tmp_path / "ai_scene.mp4"
    promo.make(spec, out)  # no --confirm-spend: dry run, no network
    assert_vertical_av(out, promo.duration(fake_voice) + promo.BREATH_S)
    assert FakeVenice.requests == []
    assert "DRY RUN" in capsys.readouterr().out


def test_title_screenshot_and_recording_match_voice(tmp_path, fake_voice):
    image, video = still(tmp_path), recording(tmp_path)
    spec = {
        "brand": "TAHUTI", "voice": "en-US-JennyNeural",
        "scenes": [
            {"type": "title", "title": "Talk", "line": "Tahuti listens."},
            {"type": "screenshot", "path": str(image), "title": "Real app", "line": "Here is the app."},
            {"type": "recording", "path": str(video), "title": "Live", "line": "Watch it work."},
        ],
    }
    out = tmp_path / "out.mp4"
    promo.make(spec, out)
    expected = len(spec["scenes"]) * (promo.duration(fake_voice) + promo.BREATH_S)
    assert_vertical_av(out, expected)


def test_screenshot_from_a_live_page_url(tmp_path, fake_voice):
    page = tmp_path / "app.html"
    page.write_text("<html><body style='background:green'>TAHUTI APP</body></html>")
    spec = {"brand": "TAHUTI", "scenes": [
        {"type": "screenshot", "url": page.as_uri(), "title": "Web app", "line": "The real app."}
    ]}
    out = tmp_path / "url.mp4"
    promo.make(spec, out)
    assert_vertical_av(out, promo.duration(fake_voice) + promo.BREATH_S)


def test_script_uses_model_setting_then_free_fallback(tmp_path, monkeypatch):
    calls = []
    reply = json.dumps({"brand": "TAHUTI", "voice": "en-US-JennyNeural",
                        "scenes": [{"type": "title", "title": "Fast", "line": "It gets things done."}]})

    def fake_call(prompt, model):
        calls.append((prompt, model))
        if model == promo.DEFAULT_MODEL:
            raise RuntimeError("Ollama Cloud unavailable")
        return "```json\n" + reply + "\n```"

    monkeypatch.setattr(promo, "call_model", fake_call)
    out = tmp_path / "scenes.json"
    path, used = promo.write_script("A voice agent that does the work.", out)
    assert used == promo.FALLBACK_MODEL
    assert [model for _prompt, model in calls] == [promo.DEFAULT_MODEL, promo.FALLBACK_MODEL]
    assert "Claude" not in calls[0][0]
    assert "voice agent that does the work" in calls[0][0]
    assert json.loads(path.read_text())["brand"] == "TAHUTI"


def test_script_honours_an_explicit_model(tmp_path, monkeypatch):
    calls = []
    reply = json.dumps({"scenes": [{"line": "Hello."}]})

    def fake_call(prompt, model):
        calls.append(model)
        return reply

    monkeypatch.setattr(promo, "call_model", fake_call)
    path, used = promo.write_script("A product.", tmp_path / "explicit.json",
                                    model="openrouter:some/free-model")
    assert used == "openrouter:some/free-model"
    assert calls[0] == "openrouter:some/free-model"
    assert json.loads(path.read_text())["voice"] == promo.DEFAULT_VOICE
