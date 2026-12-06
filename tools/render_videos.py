#!/usr/bin/env python3
"""Render the day videos defined in tools/videos.py into site/videos/.

    python3 tools/render_videos.py                 # all videos
    python3 tools/render_videos.py --only v3       # one video
    python3 tools/render_videos.py --stills        # just PNG stills of each scene's final state, for review

Needs Pillow and ffmpeg. Frames are drawn at 2x and scaled down for smooth edges, piped to ffmpeg
as one H.264 file per scene (cross-fades live inside the scene files), then joined without re-encoding.
Captions are drawn on screen; there is no voice-over.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import yaml
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
from videos import VIDEOS  # noqa: E402

OUT = ROOT / "site" / "videos"
FONT_DIR = ROOT / "site" / "assets" / "fonts"
SITE = yaml.safe_load((ROOT / "content" / "site.yaml").read_text())
DAYS = {d["id"]: d for d in SITE["days"]}

W, H, S, FPS = 1280, 720, 2, 30
TRANSITION = 15  # frames
INK, MUTED, RULE, PANEL, PAPER = (23, 32, 46), (88, 98, 116), (216, 221, 229), (242, 244, 247), (255, 255, 255)
KINDS = {  # fill, stroke, text
    "aws": ((255, 242, 223), (242, 145, 0), (138, 71, 0)),
    "app": ((229, 239, 251), (26, 123, 216), (11, 79, 148)),
    "data": ((243, 234, 249), (123, 63, 160), (84, 36, 116)),
    "neutral": (PAPER, INK, INK),
    "user": (PANEL, MUTED, INK),
    "accent": (PAPER, INK, INK),  # stroke replaced by the day's colour
}
TINTED = ("aws", "app", "data")

_fonts: dict = {}


def font(weight: str, size: float) -> ImageFont.FreeTypeFont:
    key = (weight, size)
    if key not in _fonts:
        _fonts[key] = ImageFont.truetype(str(FONT_DIR / f"fira-{weight}.woff"), int(size * S))
    return _fonts[key]


def hex_rgb(h: str) -> tuple:
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def wrap(draw, text: str, f, max_w: float) -> list[str]:
    lines = []
    for para in text.split("\n"):
        cur = ""
        for word in para.split():
            trial = (cur + " " + word).strip()
            if draw.textlength(trial, font=f) <= max_w * S or not cur:
                cur = trial
            else:
                lines.append(cur)
                cur = word
        lines.append(cur)
    return lines


def sc(*v):
    return [x * S for x in v]


# ------------------------------------------------------------------ drawing

def frame_base(mod: dict) -> tuple[Image.Image, ImageDraw.ImageDraw]:
    img = Image.new("RGB", (W * S, H * S), PAPER)
    d = ImageDraw.Draw(img)
    color = hex_rgb(mod["color"])
    d.text(sc(64, 22), f"Day {mod['id']}: {mod['name']}", font=font("semibold", 21), fill=MUTED)
    label = SITE["short_title"]
    d.text(((1216 * S) - d.textlength(label, font=font("medium", 19)), 24 * S), label, font=font("medium", 19), fill=MUTED)
    d.rounded_rectangle(sc(64, 60, 1216, 66), radius=3 * S, fill=color)
    return img, d


def caption(d, text: str):
    d.rectangle(sc(0, 592, W, H), fill=PANEL)
    size = 29
    lines = wrap(d, text, font("medium", size), 1152)
    if len(lines) > 2:
        size = 25
        lines = wrap(d, text, font("medium", size), 1152)
    lh = size * 1.32
    y = 592 + (128 - lh * len(lines)) / 2
    for ln in lines:
        d.text(sc(64, y), ln, font=font("medium", size), fill=INK)
        y += lh


def heading(d, text: str):
    d.text(sc(64, 84), text, font=font("bold", 38), fill=INK)


def centered_line(d, cx, y, text, f, color):
    """Draw text centred at cx."""
    d.text((cx * S - d.textlength(text, font=f) / 2, y * S), text, font=f, fill=color)


def draw_node(d, node, mod_color):
    x, y, w, h, label, kind = node
    fill, stroke, text = KINDS[kind]
    if kind == "accent":
        stroke = mod_color
    d.rounded_rectangle(sc(x, y, x + w, y + h), radius=12 * S, fill=fill, outline=stroke, width=3 * S)
    first, *rest = label.split("\n")
    big = 24 if h >= 90 else 22
    small = 22 if h >= 200 else 19
    f1, f2 = font("semibold", big), font("regular", small)
    lines = [(ln, f1, text, big) for ln in wrap(d, first, f1, w - 28)]
    for r in rest:
        lines += [(ln, f2, MUTED if kind not in TINTED else text, small) for ln in wrap(d, r, f2, w - 28)]
    total = sum(sz * 1.3 for *_, sz in lines)
    cy = y + (h - total) / 2 - 2
    for ln, f, c, sz in lines:
        centered_line(d, x + w / 2, cy, ln, f, c)
        cy += sz * 1.3


def dashed_rect(d, x0, y0, x1, y1, color, dash=10, gap=7, width=2):
    for (ax, ay, bx, by) in [(x0, y0, x1, y0), (x1, y0, x1, y1), (x1, y1, x0, y1), (x0, y1, x0, y0)]:
        length = ((bx - ax) ** 2 + (by - ay) ** 2) ** 0.5
        n = int(length // (dash + gap)) + 1
        for i in range(n):
            s0 = i * (dash + gap) / length
            s1 = min(1, (i * (dash + gap) + dash) / length)
            if s0 >= 1:
                break
            d.line(sc(ax + (bx - ax) * s0, ay + (by - ay) * s0, ax + (bx - ax) * s1, ay + (by - ay) * s1), fill=color, width=width * S)


def draw_group(d, g):
    x, y, w, h, label, kind = g
    color = KINDS[kind][1] if kind in TINTED else MUTED
    dashed_rect(d, x, y, x + w, y + h, color)
    d.text(sc(x + 14, y + 8), label, font=font("semibold", 18), fill=KINDS[kind][2] if kind in TINTED else MUTED)


def clip(cx, cy, hw, hh, dx, dy):
    tx = hw / abs(dx) if dx else float("inf")
    ty = hh / abs(dy) if dy else float("inf")
    t = min(tx, ty)
    return cx + dx * t, cy + dy * t


def draw_edge(d, a, b, label):
    ax, ay, aw, ah = a[:4]
    bx, by, bw, bh = b[:4]
    acx, acy, bcx, bcy = ax + aw / 2, ay + ah / 2, bx + bw / 2, by + bh / 2
    dx, dy = bcx - acx, bcy - acy
    sx, sy = clip(acx, acy, aw / 2 + 4, ah / 2 + 4, dx, dy)
    ex, ey = clip(bcx, bcy, bw / 2 + 6, bh / 2 + 6, -dx, -dy)
    d.line(sc(sx, sy, ex, ey), fill=MUTED, width=3 * S)
    length = max(1e-6, ((ex - sx) ** 2 + (ey - sy) ** 2) ** 0.5)
    ux, uy = (ex - sx) / length, (ey - sy) / length
    size = 13
    p1 = (ex, ey)
    p2 = (ex - ux * size - uy * size * 0.55, ey - uy * size + ux * size * 0.55)
    p3 = (ex - ux * size + uy * size * 0.55, ey - uy * size - ux * size * 0.55)
    d.polygon([tuple(sc(*p)) for p in (p1, p2, p3)], fill=MUTED)
    if label:
        f = font("medium", 17)
        tw = d.textlength(label, font=f) / S
        mx, my = (sx + ex) / 2, (sy + ey) / 2
        if abs(ex - sx) > abs(ey - sy) and tw + 14 > length - 12:
            my -= 22  # not enough room on a short horizontal arrow: sit the label above it
        d.rounded_rectangle(sc(mx - tw / 2 - 7, my - 13, mx + tw / 2 + 7, my + 13), radius=6 * S, fill=PAPER)
        d.text(sc(mx - tw / 2, my - 11), label, font=f, fill=MUTED)


def draw_state(video: dict, si: int, k: int) -> Image.Image:
    mod = DAYS[video["day"]]
    color = hex_rgb(mod["color"])
    scene = video["scenes"][si]
    img, d = frame_base(mod)
    step = scene["steps"][k]
    say = step if isinstance(step, str) else step["say"]
    t = scene["type"]
    if t == "title":
        d.ellipse(sc(64, 170, 120, 226), fill=color)
        num = str(mod["id"])
        f = font("extrabold", 28)
        d.text(((92 * S) - d.textlength(num, font=f) / 2, 179 * S), num, font=f, fill=PAPER)
        d.text(sc(136, 180), f"Day {mod['id']}: {mod['name']}", font=font("semibold", 27), fill=INK)
        y = 252
        for ln in wrap(d, scene["heading"], font("extrabold", 66), 1120):
            d.text(sc(62, y), ln, font=font("extrabold", 66), fill=INK)
            y += 74
        d.text(sc(64, y + 22), scene["sub"], font=font("regular", 31), fill=MUTED)
        d.line(sc(64, 532, 1216, 532), fill=color, width=10 * S)
        for i in range(3):
            cx = 64 + 20 + i * (1152 - 40) / 2
            d.ellipse(sc(cx - 15, 517, cx + 15, 547), fill=PAPER, outline=color, width=6 * S)
    elif t == "compare":
        heading(d, scene["heading"])
        cols, rows = scene["cols"], scene["rows"][: k + 1]
        kinds = scene.get("col_kinds", [""] * len(cols))
        n = len(cols)
        first = {2: 0.36, 3: 0.30, 4: 0.27}[n]
        widths = [1152 * first] + [1152 * (1 - first) / (n - 1)] * (n - 1)
        xs = [64]
        for wdt in widths[:-1]:
            xs.append(xs[-1] + wdt)
        y = 156
        for i, c in enumerate(cols):
            fill, tc = PANEL, INK
            if kinds[i] in TINTED:
                fill, tc = KINDS[kinds[i]][0], KINDS[kinds[i]][2]
            d.rectangle(sc(xs[i], y, xs[i] + widths[i], y + 54), fill=fill)
            d.text(sc(xs[i] + 16, y + 12), c, font=font("bold", 23), fill=tc)
        y += 54
        row_h = 92 if n >= 4 else 86
        row_h = min(row_h, (574 - y) / len(scene["rows"]))   # all rows must fit above the caption
        for r in rows:
            for i, cell in enumerate(r):
                f = font("semibold" if i == 0 else "regular", 23 if n >= 4 else 24)
                tc = KINDS[kinds[i]][2] if kinds[i] in TINTED else INK
                lines = wrap(d, cell, f, widths[i] - 30)[:2]
                lh = (23 if n >= 4 else 24) * 1.3
                ty = y + (row_h - lh * len(lines)) / 2 - 2
                for ln in lines:
                    d.text(sc(xs[i] + 16, ty), ln, font=f, fill=tc)
                    ty += lh
            y += row_h
            d.line(sc(64, y, 1216, y), fill=RULE, width=2 * S)
    elif t == "bullets":
        heading(d, scene["heading"])
        n = step["n"]
        items = scene["items"]
        gap = min(70, 410 / max(1, len(items)))
        size = 30 if len(items) <= 5 else 28
        y = 168
        for i, item in enumerate(items[:n]):
            d.ellipse(sc(70, y + 12, 88, y + 30), fill=color)
            d.text(sc(110, y), item, font=font("medium", size), fill=INK)
            y += gap
    elif t == "diagram":
        heading(d, scene["heading"])
        shown = set()
        for st in scene["steps"][: k + 1]:
            shown.update(st["show"])
        for gid, g in scene.get("groups", {}).items():
            if gid in shown:
                draw_group(d, g)
        for key, label in scene.get("edges", {}).items():
            if key in shown:
                a, b = key.split(">")
                draw_edge(d, scene["nodes"][a], scene["nodes"][b], label)
        for nid, node in scene["nodes"].items():
            if nid in shown:
                draw_node(d, node, color)
    caption(d, say)
    return img.resize((W, H), Image.LANCZOS)


def hold_seconds(text: str) -> float:
    return max(3.2, len(text.split()) / 2.5 + 1.3)


# ------------------------------------------------------------------ rendering

def encode_scene(path: Path, frames_iter):
    tmp = path.with_suffix(".part.mp4")
    cmd = ["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}",
           "-framerate", str(FPS), "-i", "-", "-c:v", "libx264", "-preset", "veryfast", "-crf", "21",
           "-pix_fmt", "yuv420p", "-g", "60", str(tmp)]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    count = 0
    for frame_bytes in frames_iter:
        proc.stdin.write(frame_bytes)
        count += 1
    proc.stdin.close()
    if proc.wait() != 0:
        raise RuntimeError(f"ffmpeg failed for {path}")
    tmp.rename(path)
    return count


def smooth(t: float) -> float:
    return t * t * (3 - 2 * t)


def render_video(vid: str) -> str:
    video = next(v for v in VIDEOS if v["id"] == vid)
    OUT.mkdir(parents=True, exist_ok=True)
    total_frames = 0
    with tempfile.TemporaryDirectory() as tmpd:
        tmp = Path(tmpd)
        prev = None
        scene_files = []
        for si, scene in enumerate(video["scenes"]):
            states = [draw_state(video, si, k) for k in range(len(scene["steps"]))]
            if si == 0:
                states[0].save(OUT / f"{vid}.jpg", quality=86)
            last_scene = si == len(video["scenes"]) - 1

            def frames(states=states, prev=prev, scene=scene, last_scene=last_scene):
                for k, st in enumerate(states):
                    start = prev if k == 0 else states[k - 1]
                    step = scene["steps"][k]
                    say = step if isinstance(step, str) else step["say"]
                    hold = round(hold_seconds(say) * FPS)
                    if k == len(states) - 1:
                        hold += int(FPS * (1.8 if last_scene else 0.4))
                    used = 0
                    if start is not None:
                        for f in range(1, TRANSITION + 1):
                            yield Image.blend(start, st, smooth(f / TRANSITION)).tobytes()
                        used = TRANSITION
                    data = st.tobytes()
                    for _ in range(max(1, hold - used)):
                        yield data

            path = tmp / f"s{si:02d}.mp4"
            total_frames += encode_scene(path, frames())
            scene_files.append(path)
            prev = states[-1]
        lst = tmp / "list.txt"
        lst.write_text("".join(f"file '{p}'\n" for p in scene_files))
        final_tmp = OUT / f"{vid}.part.mp4"
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(lst),
                        "-c", "copy", "-movflags", "+faststart", str(final_tmp)], check=True)
        final_tmp.rename(OUT / f"{vid}.mp4")
    seconds = total_frames / FPS
    (OUT / f"{vid}.json").write_text(json.dumps({"seconds": round(seconds, 1), "frames": total_frames}))
    return f"{vid}: {seconds:.0f}s, {os.path.getsize(OUT / f'{vid}.mp4') / 1e6:.1f} MB"


def stills(only):
    out = ROOT / "build-stills"
    out.mkdir(exist_ok=True)
    for v in VIDEOS:
        if only and v["id"] not in only:
            continue
        for si, scene in enumerate(v["scenes"]):
            draw_state(v, si, len(scene["steps"]) - 1).save(out / f"{v['id']}-s{si}.png")
    print(f"Stills in {out}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", nargs="*", default=[])
    ap.add_argument("--stills", action="store_true")
    ap.add_argument("--jobs", type=int, default=max(1, (os.cpu_count() or 2) // 2))
    args = ap.parse_args()
    if args.stills:
        return stills(args.only)
    ids = [v["id"] for v in VIDEOS if not args.only or v["id"] in args.only]
    with ProcessPoolExecutor(max_workers=args.jobs) as ex:
        for line in ex.map(render_video, ids):
            print(line, flush=True)


if __name__ == "__main__":
    main()
