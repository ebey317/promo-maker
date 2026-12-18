"""Behaviour tests: real footage, voice-matched timing, and model fallback."""

import json
import shutil
import subprocess
import sys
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
