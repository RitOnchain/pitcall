"""Compose the README animation from frames filmed by capture.py.

    python scripts/film/compose.py /tmp/film assets/pitcall-demo.gif assets/pitcall-demo.mp4

Layers that do not change (background, window shadow, captions, end card) are
drawn once; each output frame is one paste of the scaled screenshot. Frames
are piped to ffmpeg as raw video, so there is no image file per frame.

Needs Pillow, ffmpeg and the Inter fonts (INTER below).
"""

import bisect
import json
import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

W, H, FPS = 1000, 850, 12
WIN_W, WIN_H, WIN_X, WIN_Y, RADIUS = 780, 592, 110, 160, 16
INK, SOFT, FAINT, ACCENT = (28, 28, 30), (107, 114, 128), (154, 161, 173), (58, 91, 255)
INTER = "/usr/share/fonts/opentype/inter/Inter-{}.otf"
# (seconds from the start of the film, caption)
CAPTIONS = [(0.0, "You talk."), (2.7, "It does the research."), (7.6, "It trades.")]
REPO = "github.com/RitOnchain/pitcall"
END_SECONDS = 2.6


def font(weight: str, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(INTER.format(weight), size)


def centred(d: ImageDraw.ImageDraw, text: str, f: ImageFont.FreeTypeFont, y: float, fill: tuple) -> None:
    d.text(((W - d.textlength(text, font=f)) / 2, y), text, font=f, fill=fill)


def background() -> Image.Image:
    """A faint wash of the cockpit's own colours: almost white above, mint
    below. Drawn small and blurred, then scaled up, so it stays smooth."""
    small = Image.new("RGB", (W // 4, H // 4))
    d = ImageDraw.Draw(small)
    top, middle, bottom = (246, 247, 255), (234, 244, 249), (190, 236, 221)
    for y in range(small.height):
        k = y / (small.height - 1)
        a, b, j = (top, middle, k / 0.5) if k < 0.5 else (middle, bottom, (k - 0.5) / 0.5)
        d.line([(0, y), (small.width, y)], fill=tuple(round(p + (q - p) * j) for p, q in zip(a, b, strict=True)))
    glow = Image.new("RGBA", small.size, (0, 0, 0, 0))
    g = ImageDraw.Draw(glow)
    g.ellipse([120, 150, 330, 280], fill=(146, 226, 198, 150))  # mint, bottom right
    g.ellipse([-80, 140, 90, 270], fill=(214, 240, 232, 140))  # pale mint, bottom left
    small = Image.alpha_composite(small.convert("RGBA"), glow.filter(ImageFilter.GaussianBlur(30))).convert("RGB")
    return small.filter(ImageFilter.GaussianBlur(6)).resize((W, H), Image.BICUBIC)


def with_window(bg: Image.Image) -> Image.Image:
    """The background with the window's soft shadow and white plate."""
    shadow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    box = [WIN_X, WIN_Y + 10, WIN_X + WIN_W, WIN_Y + WIN_H + 10]
    ImageDraw.Draw(shadow).rounded_rectangle(box, RADIUS, fill=(20, 50, 70, 64))
    out = bg.convert("RGBA")
    out.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(26)))
    plate = [WIN_X - 1, WIN_Y - 1, WIN_X + WIN_W, WIN_Y + WIN_H]
    ImageDraw.Draw(out).rounded_rectangle(plate, RADIUS, fill=(255, 255, 255, 255), outline=(226, 229, 235, 255))
    return out.convert("RGB")


def draw_mark(d: ImageDraw.ImageDraw, x: float, y: float, s: float, color: tuple) -> None:
    """The Pitcall mark: a bar and two voice arcs."""
    lw = max(2, round(s * 0.092))
    d.line([(x + s * 0.27, y + s * 0.17), (x + s * 0.27, y + s * 0.83)], fill=color, width=lw)
    cx, cy = x + s * 0.46, y + s * 0.5
    for r in (0.165, 0.33):
        d.arc([cx - s * r, cy - s * r, cx + s * r, cy + s * r], -90, 90, fill=color, width=lw)
    for py in (0.17, 0.83):
        px = x + s * 0.27
        d.ellipse([px - lw / 2, y + s * py - lw / 2, px + lw / 2, y + s * py + lw / 2], fill=color)


def end_card(bg: Image.Image) -> Image.Image:
    im = bg.copy()
    d = ImageDraw.Draw(im)
    title, size = font("SemiBold", 76), 84
    x0 = (W - (size + 14 + d.textlength("Pitcall", font=title))) / 2
    draw_mark(d, x0, 286, size, ACCENT)
    d.text((x0 + size + 14, 282), "Pitcall", font=title, fill=INK)
    centred(d, "Talk, it trades.", font("Regular", 30), 406, INK)
    centred(d, "#SkydiveForTrading", font("Medium", 24), 466, ACCENT)
    centred(d, REPO, font("Medium", 24), 512, SOFT)
    centred(d, "Paper trading only. Not financial advice.", font("Regular", 15), H - 46, SOFT)
    return im


def main(frames_dir: str, out_gif: str, out_mp4: str) -> None:
    frames = Path(frames_dir)
    times = json.loads((frames / "times.json").read_text())
    bg = background()
    base = with_window(bg)
    plates = {}
    for _, text in CAPTIONS:
        plate = base.copy()
        centred(ImageDraw.Draw(plate), text, font("SemiBold", 58), 52, INK)
        plates[text] = plate
    mask = Image.new("L", (WIN_W, WIN_H), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, WIN_W - 1, WIN_H - 1], RADIUS - 1, fill=255)
    ending = end_card(bg)

    n_film, n_end = int(times[-1] * FPS), int(END_SECONDS * FPS)
    part = str(out_mp4).replace(".mp4", ".part.mp4")
    raw = ["-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-"]
    x264 = ["-c:v", "libx264", "-crf", "18", "-preset", "veryfast", "-pix_fmt", "yuv420p", "-movflags", "+faststart"]
    enc = subprocess.Popen(["ffmpeg", "-y", "-loglevel", "error", *raw, *x264, part], stdin=subprocess.PIPE)
    for k in range(n_film + n_end):
        if k < n_film:
            t = k / FPS
            i = min(len(times) - 1, bisect.bisect_left(times, t))
            shot = Image.open(frames / f"f{i:04d}.jpg").convert("RGB").resize((WIN_W, WIN_H), Image.LANCZOS)
            frame = plates[[c for at, c in CAPTIONS if at <= t][-1]].copy()
            frame.paste(shot, (WIN_X, WIN_Y), mask)
        else:
            frame = ending
        enc.stdin.write(frame.tobytes())
    enc.stdin.close()
    if enc.wait() != 0:
        raise SystemExit("ffmpeg failed")
    Path(part).rename(out_mp4)  # only a finished render gets the real name
    palette = (
        f"fps={FPS},split[a][b];[a]palettegen=max_colors=224:stats_mode=diff[p];"
        "[b][p]paletteuse=dither=bayer:bayer_scale=4:diff_mode=rectangle"
    )
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(out_mp4), "-vf", palette, str(out_gif)], check=True)
    print(f"{n_film + n_end} frames, {(n_film + n_end) / FPS:.1f} seconds")


if __name__ == "__main__":
    main(*sys.argv[1:4])
