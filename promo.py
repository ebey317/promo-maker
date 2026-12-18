"""Make a short vertical promo video from a script, using only local tools.

    python3 promo.py scenes.json out.mp4
    python3 promo.py script "one sentence about the product" scenes.json

Scenes are title cards, screenshots of a real app (local image or live URL),
or a screen recording, each paired with one edge-tts voice line held for the
exact length of that voice. ffmpeg joins the clips.

The script step calls the model named by MODEL (default: Ollama Cloud GLM),
with a free OpenRouter model as fallback. It is never hard-wired to a vendor.
"""
import argparse
import asyncio
import html
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

W, H = 1080, 1920
# Phone-shaped capture keeps the web app at the size it was designed for;
# the caption gets its own band, so it can never cover the message box.
PHONE_W, PHONE_H = 430, 932
CAPTION_H = 260
BREATH_S = 0.4
DEFAULT_MODEL = os.environ.get("PROMO_MODEL", "ollama-cloud:glm-5.3-flash")
FALLBACK_MODEL = os.environ.get("PROMO_FALLBACK_MODEL", "openrouter:z-ai/glm-5.2:free")
DEFAULT_VOICE = "en-US-JennyNeural"

CARD = """<html><body style="margin:0;width:{W}px;height:{H}px;background:
radial-gradient(circle at 50% 30%,#12382c,#07110d 70%);display:flex;flex-direction:column;
justify-content:center;align-items:center;font-family:'DejaVu Sans',sans-serif;color:#f3ecd2;text-align:center">
<div style="font-size:38px;letter-spacing:8px;color:#d9b45a;margin-bottom:70px">{brand}</div>
<div style="font-size:92px;font-weight:700;line-height:1.15;padding:0 90px">{title}</div>
</body></html>"""

def card_png(brand, title, out):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_page(viewport={"width": W, "height": H})
        pg.set_content(
            CARD.format(W=W, H=H, brand=html.escape(brand), title=html.escape(title))
        )
        pg.screenshot(path=str(out))
        b.close()


def _screenshot_bytes(scene):
    """PNG bytes of a real app screenshot: local file or live URL."""
    if scene.get("path"):
        return Path(scene["path"]).read_bytes()
    url = scene.get("url")
    if not url:
        raise ValueError("screenshot scene needs 'path' or 'url'")
    if not (url.startswith("http://") or url.startswith("https://")
            or url.startswith("file://")):
        raise ValueError("screenshot url must be http(s) or file")
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_page(
            viewport={"width": PHONE_W, "height": PHONE_H}, device_scale_factor=2
        )
        pg.goto(url, wait_until="domcontentloaded", timeout=30000)
        pg.wait_for_timeout(500)
        data = pg.screenshot()
        b.close()
    return data


def _caption_lines(text, font, draw, max_width):
    lines, current = [], ""
    for word in str(text or "").split():
        candidate = f"{current} {word}".strip()
        if not current or draw.textlength(candidate, font=font) <= max_width:
            current = candidate
        else:
            lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines[:3]


def screenshot_png(scene, out):
    """Fill the footage area edge to edge; caption lives in its own band."""
    from PIL import Image, ImageDraw, ImageFont, ImageOps

    source = Image.open(io.BytesIO(_screenshot_bytes(scene))).convert("RGB")
    footage = ImageOps.fit(
        source, (W, H - CAPTION_H), method=Image.Resampling.LANCZOS,
        centering=(0.5, 0.35),  # keep the useful upper UI, drop the bottom tray
    )
    frame = Image.new("RGB", (W, H), (7, 17, 13))
    frame.paste(footage, (0, 0))
    draw = ImageDraw.Draw(frame)
    try:
        font = ImageFont.truetype(
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 58
        )
    except OSError:
        font = ImageFont.load_default()
    lines = _caption_lines(scene.get("title", ""), font, draw, W - 120)
    line_h = 70
    top = H - CAPTION_H + max(0, (CAPTION_H - len(lines) * line_h) // 2)
    for index, line in enumerate(lines):
        box = draw.textbbox((0, 0), line, font=font)
        draw.text(
            ((W - (box[2] - box[0])) // 2, top + index * line_h),
            line, font=font, fill=(242, 234, 217),
        )
    frame.save(out)


async def speak(text, voice, out):
    import edge_tts

    await edge_tts.Communicate(text, voice).save(str(out))


def duration(path):
    r = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "csv=p=0", str(path)], capture_output=True, text=True, check=True
    )
    return float(r.stdout.strip())


def _image_clip(still, mp3, seconds, out):
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-loop", "1", "-i", str(still),
         "-i", str(mp3), "-t", f"{seconds:.2f}", "-vf", "format=yuv420p", "-r", "30",
         "-c:v", "libx264", "-c:a", "aac", "-af", "apad", "-shortest", str(out)],
        check=True,
    )


def _recording_clip(source, mp3, seconds, out):
    """Use real screen-recording footage, cropped to a vertical 1080x1920 frame."""
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-i", str(source), "-i", str(mp3),
         "-t", f"{seconds:.2f}",
         "-vf", f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},format=yuv420p",
         "-r", "30", "-c:v", "libx264", "-c:a", "aac", "-af", "apad", "-shortest", str(out)],
        check=True,
    )


def make(spec, out):
    tmp = Path(tempfile.mkdtemp(prefix="promo_"))
    clips = []
    for i, s in enumerate(spec["scenes"]):
        png, mp3, mp4 = tmp / f"{i}.png", tmp / f"{i}.mp3", tmp / f"{i}.mp4"
        kind = s.get("type", "title")
        asyncio.run(speak(s["line"], spec.get("voice", DEFAULT_VOICE), mp3))
        seconds = duration(mp3) + BREATH_S
        if kind == "recording":
            _recording_clip(s["path"], mp3, seconds, mp4)
        else:
            if kind == "screenshot":
                screenshot_png(s, png)
            else:
                card_png(spec.get("brand", ""), s.get("title", ""), png)
            _image_clip(png, mp3, seconds, mp4)
        clips.append(mp4)
    lst = tmp / "list.txt"
    lst.write_text("".join(f"file '{c}'\n" for c in clips))
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0",
         "-i", str(lst), "-c", "copy", str(out)], check=True
    )
    return out


# ── Script step: one sentence -> scenes.json, via a configurable model ────

SCRIPT_PROMPT = """Write a JSON promo script for a 1080x1920 vertical video.
Product sentence: {sentence}
Return ONLY JSON of this shape, with 3 to 5 short scenes and spoken lines under 18 words each:
{{"brand":"short brand name","voice":"{voice}","scenes":[{{"type":"title","title":"short on-screen line","line":"spoken sentence"}}]}}
Use type 'title' for text scenes. Do not mention any AI vendor or assistant name."""


def _read_keys():
    path = Path.home() / ".master_ai_keys"
    try:
        text = path.read_text()
    except OSError:
        return {}
    try:
        data = json.loads(text)
        if isinstance(data, dict):
            return {str(k): str(v) for k, v in data.items() if v and not str(v).startswith("***")}
    except Exception:
        pass
    keys = {}
    for line in text.splitlines():
        match = re.match(r"^\s*(?:export\s+)?([A-Za-z0-9_]+)=(.*)$", line)
        if match:
            value = match.group(2).strip().strip("\"'")
            if len(value) > 10 and not value.startswith("***"):
                keys[match.group(1)] = value
    return keys


def _ollama_cloud_key():
    key = os.environ.get("OLLAMA_API_KEY", "").strip()
    if key:
        return key
    for line in (Path.home() / ".hermes" / ".env").read_text().splitlines():
        match = re.match(r"^\s*(?:export\s+)?OLLAMA_API_KEY=(.*)$", line)
        if match:
            return match.group(1).strip().strip("\"'")
    return ""


def call_model(prompt, model):
    """One chat-completions call for a 'provider:model' setting. No key in errors."""
    provider, sep, name = str(model).partition(":")
    if not sep:
        raise ValueError("MODEL must be 'provider:model'")
    if provider == "ollama-cloud":
        url, key = "https://ollama.com/v1/chat/completions", _ollama_cloud_key()
    elif provider == "openrouter":
        url = "https://openrouter.ai/api/v1/chat/completions"
        key = os.environ.get("OPENROUTER_API_KEY", "") or _read_keys().get("OPENROUTER_API_KEY", "")
    else:
        raise ValueError(f"unsupported model provider: {provider}")
    if not key:
        raise RuntimeError(f"no API key for {provider}")
    body = json.dumps(
        {"model": name, "messages": [{"role": "user", "content": prompt}], "temperature": 0.3}
    ).encode()
    req = urllib.request.Request(
        url, data=body,
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=90) as response:
        data = json.loads(response.read())
    return data["choices"][0]["message"]["content"]


def parse_script(text):
    """Parse a model reply into a scenes spec; reject anything not usable."""
    raw = str(text or "")
    raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip())
    start, end = raw.find("{"), raw.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("model reply has no JSON object")
    spec = json.loads(raw[start:end + 1])
    scenes = spec.get("scenes")
    if not isinstance(scenes, list) or not scenes:
        raise ValueError("script has no scenes")
    for scene in scenes:
        if not isinstance(scene, dict) or not str(scene.get("line", "")).strip():
            raise ValueError("every scene needs a spoken line")
    return spec


def write_script(sentence, out, model=None, voice=DEFAULT_VOICE):
    """Ask the MODEL model for scenes, fall back to a free model, write JSON."""
    prompt = SCRIPT_PROMPT.format(sentence=sentence, voice=voice)
    candidates = [model or DEFAULT_MODEL, FALLBACK_MODEL]
    seen, errors = set(), []
    for candidate in candidates:
        if candidate in seen:
            continue
        seen.add(candidate)
        try:
            spec = parse_script(call_model(prompt, candidate))
        except Exception as exc:
            errors.append(f"{candidate.split(':')[0]}: {type(exc).__name__}")
            continue
        spec.setdefault("voice", voice)
        Path(out).write_text(json.dumps(spec, indent=2), encoding="utf-8")
        return Path(out), candidate
    raise RuntimeError("script generation failed: " + "; ".join(errors))


def main(argv=None):
    parser = argparse.ArgumentParser(description="Make a vertical promo video")
    sub = parser.add_subparsers(dest="command")
    make_cmd = sub.add_parser("make", help="render scenes.json to mp4")
    make_cmd.add_argument("script")
    make_cmd.add_argument("output")
    script_cmd = sub.add_parser("script", help="write scenes.json from one sentence")
    script_cmd.add_argument("sentence")
    script_cmd.add_argument("output")
    script_cmd.add_argument("--model", default=None, help="override MODEL setting")
    args = parser.parse_args(argv)
    if args.command == "script":
        path, used = write_script(args.sentence, args.output, model=args.model)
        print(f"wrote {path} using {used}")
    else:
        # Legacy bare invocation: python3 promo.py scenes.json out.mp4
        script = getattr(args, "script", None) or (argv or [None, None])[0]
        output = getattr(args, "output", None) or (argv or [None, None])[1]
        make(json.loads(Path(script).read_text()), output)


if __name__ == "__main__":
    # Keep the original two-argument invocation working.
    if len(sys.argv) > 1 and sys.argv[1] not in ("make", "script", "-h", "--help"):
        make(json.loads(Path(sys.argv[1]).read_text()), sys.argv[2])
    else:
        main()
