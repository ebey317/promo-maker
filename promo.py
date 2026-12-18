"""Make a short vertical promo video from a script, using only local tools.

Each scene = one title card (HTML -> PNG via Playwright) + one voice line
(edge-tts) held for exactly as long as the voice speaks. ffmpeg joins them.

    python3 promo.py scenes.json out.mp4
scenes.json: {"voice": "en-US-JennyNeural", "brand": "Tahuti",
              "scenes": [{"title": "...", "line": "spoken text"}]}
"""
import asyncio, html, json, subprocess, sys, tempfile
from pathlib import Path

W, H = 1080, 1920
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
        pg.set_content(CARD.format(W=W, H=H, brand=html.escape(brand), title=html.escape(title)))
        pg.screenshot(path=str(out))
        b.close()


async def speak(text, voice, out):
    import edge_tts
    await edge_tts.Communicate(text, voice).save(str(out))


def duration(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                        "-of", "csv=p=0", str(path)], capture_output=True, text=True, check=True)
    return float(r.stdout.strip())


def make(spec, out):
    tmp = Path(tempfile.mkdtemp(prefix="promo_"))
    clips = []
    for i, s in enumerate(spec["scenes"]):
        png, mp3, mp4 = tmp / f"{i}.png", tmp / f"{i}.mp3", tmp / f"{i}.mp4"
        card_png(spec.get("brand", ""), s["title"], png)
        asyncio.run(speak(s["line"], spec.get("voice", "en-US-JennyNeural"), mp3))
        d = duration(mp3) + 0.4  # a short breath after each line
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-loop", "1", "-i", str(png),
                        "-i", str(mp3), "-t", f"{d:.2f}", "-vf", "format=yuv420p", "-r", "30",
                        "-c:v", "libx264", "-c:a", "aac", "-af", "apad", "-shortest", str(mp4)],
                       check=True)
        clips.append(mp4)
    lst = tmp / "list.txt"
    lst.write_text("".join(f"file '{c}'\n" for c in clips))
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0",
                    "-i", str(lst), "-c", "copy", str(out)], check=True)
    return out


if __name__ == "__main__":
    make(json.loads(Path(sys.argv[1]).read_text()), sys.argv[2])
