"""Cover craft utilities: studio white-backdrop cutout, seamless photo scrim & ambient glow backdrops.

CLI usage (callable directly by the agent via shell inside the workspace):
  python3 -m ppt_agent.cover_craft cutout <input_img> <output.png> [--threshold 235]
  python3 -m ppt_agent.cover_craft scrim <input_img> <output.jpg> [--side left|right|bottom] [--color '#0F1311'] [--strength 0.84]
  python3 -m ppt_agent.cover_craft glow <output.png> --bg '#0B1324' --glow1 '#1E40AF' [--glow2 '#F59E0B'] [--pos right|center|top] [--grid]
"""
from __future__ import annotations

import argparse
import math
from collections import deque
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageOps, ImageStat


def _parse_hex(color: str) -> tuple[int, int, int]:
    h = color.strip().lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def is_white_backdrop(path: str | Path, threshold: int = 232) -> bool:
    """Return True if an image has an opaque bright-white/near-white studio backdrop around its perimeter."""
    p = Path(path)
    if not p.is_file():
        return False
    try:
        with Image.open(p) as raw:
            im = raw.convert("RGBA")
    except Exception:
        return False
    w, h = im.size
    if w < 40 or h < 40:
        return False
    # Sample perimeter points (4 corners + 6 points along each edge)
    samples = []
    for i in range(8):
        fx = min(w - 1, round(i * (w - 1) / 7))
        fy = min(h - 1, round(i * (h - 1) / 7))
        samples.extend([
            im.getpixel((fx, 2)),
            im.getpixel((fx, h - 3)),
            im.getpixel((2, fy)),
            im.getpixel((w - 3, fy)),
        ])
    opaque = [px for px in samples if px[3] >= 240]
    if len(opaque) < len(samples) * 0.85:
        return False  # already has transparency along edges
    bright_neutral = [
        px for px in opaque
        if min(px[0], px[1], px[2]) >= threshold and (max(px[0], px[1], px[2]) - min(px[0], px[1], px[2])) <= 24
    ]
    return len(bright_neutral) >= len(opaque) * 0.80


def cutout_white_bg(src: str | Path, dst: str | Path, threshold: int = 234, feather: float = 1.6) -> dict:
    """Remove an exterior white/near-white studio backdrop via edge-connected BFS flood fill,
    preserving interior white highlights/labels, with soft anti-aliased edge feathering."""
    src_p, dst_p = Path(src), Path(dst)
    with Image.open(src_p) as raw:
        im = raw.convert("RGBA")
    # Downscale huge photos slightly for crisp fast flood fill while keeping high Retina quality
    max_dim = 1600
    if max(im.size) > max_dim:
        scale = max_dim / max(im.size)
        im = im.resize((round(im.width * scale), round(im.height * scale)), Image.Resampling.LANCZOS)
    w, h = im.size
    px = im.load()

    def _is_bg(r: int, g: int, b: int, a: int) -> bool:
        if a < 20:
            return True
        return min(r, g, b) >= threshold and (max(r, g, b) - min(r, g, b)) <= 26

    visited = bytearray(w * h)
    q: deque[tuple[int, int]] = deque()
    for x in range(w):
        for y in (0, h - 1):
            idx = y * w + x
            if not visited[idx] and _is_bg(*px[x, y]):
                visited[idx] = 1
                q.append((x, y))
    for y in range(h):
        for x in (0, w - 1):
            idx = y * w + x
            if not visited[idx] and _is_bg(*px[x, y]):
                visited[idx] = 1
                q.append((x, y))

    while q:
        x, y = q.popleft()
        for nx, ny in ((x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)):
            if 0 <= nx < w and 0 <= ny < h:
                idx = ny * w + nx
                if not visited[idx] and _is_bg(*px[nx, ny]):
                    visited[idx] = 1
                    q.append((nx, ny))

    # Build alpha mask: 0 for exterior white, 255 for product subject; gently feather boundary
    alpha = Image.new("L", (w, h), 255)
    apx = alpha.load()
    for y in range(h):
        row = y * w
        for x in range(w):
            if visited[row + x]:
                apx[x, y] = 0
            else:
                # Softly attenuate bright near-white fringe pixels directly touching exterior background
                r, g, b, _ = px[x, y]
                if min(r, g, b) >= threshold - 18 and (max(r, g, b) - min(r, g, b)) <= 22:
                    if any(0 <= nx < w and 0 <= ny < h and visited[ny * w + nx]
                           for nx, ny in ((x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1))):
                        apx[x, y] = 90
    if feather > 0:
        blurred = alpha.filter(ImageFilter.GaussianBlur(radius=feather))
        # Preserve interior solid opacity while keeping feathered outer silhouette
        bpx = blurred.load()
        for y in range(h):
            row = y * w
            for x in range(w):
                if visited[row + x]:
                    apx[x, y] = min(bpx[x, y], 120) if bpx[x, y] > 10 else 0
                else:
                    apx[x, y] = min(apx[x, y], bpx[x, y]) if bpx[x, y] < 245 else apx[x, y]
    im.putalpha(alpha)
    bbox = alpha.getbbox()
    if bbox:
        pad = 14
        crop_box = (max(0, bbox[0] - pad), max(0, bbox[1] - pad),
                    min(w, bbox[2] + pad), min(h, bbox[3] + pad))
        im = im.crop(crop_box)
    dst_p.parent.mkdir(parents=True, exist_ok=True)
    im.save(dst_p, format="PNG", optimize=True)
    removed_pct = round(100.0 * sum(visited) / max(1, w * h), 1)
    return {"ok": True, "output": str(dst_p), "size": list(im.size), "removed_bg_pct": removed_pct}


def make_ambient_backdrop(
    dst: str | Path,
    bg: str = "#0B1324",
    glow1: str = "#1D4ED8",
    glow2: str | None = "#F59E0B",
    pos: str = "right",
    grid: bool = False,
    size: tuple[int, int] = (1920, 1080),
) -> dict:
    """Render a smooth Linear/Vercel/Stripe-inspired studio ambient glow backdrop PNG.
    Native editable PPTD typography and transparent product cutouts float cleanly on top."""
    w, h = size
    bg_rgb = _parse_hex(bg)
    is_dark = (0.2126 * bg_rgb[0] + 0.7152 * bg_rgb[1] + 0.0722 * bg_rgb[2]) / 255.0 < 0.35
    canvas = Image.new("RGBA", (w, h), (*bg_rgb, 255))

    # Draw large diffused radial orbs onto a lower-res buffer then upscale smoothly (ultra-fast Gaussian mesh!)
    lw, lh = w // 4, h // 4
    orb_layer = Image.new("RGBA", (lw, lh), (0, 0, 0, 0))
    odraw = ImageDraw.Draw(orb_layer)
    g1 = _parse_hex(glow1)
    a1 = 88 if is_dark else 52
    if pos == "center":
        c1 = (int(lw * 0.50), int(lh * 0.42), int(lw * 0.34), int(lh * 0.44))
        c2 = (int(lw * 0.76), int(lh * 0.74), int(lw * 0.24), int(lh * 0.30))
    elif pos == "top":
        c1 = (int(lw * 0.50), int(lh * 0.14), int(lw * 0.44), int(lh * 0.36))
        c2 = (int(lw * 0.80), int(lh * 0.82), int(lw * 0.26), int(lh * 0.28))
    else:  # right (ideal behind hero product cutout or asymmetric headline!)
        c1 = (int(lw * 0.74), int(lh * 0.46), int(lw * 0.30), int(lh * 0.42))
        c2 = (int(lw * 0.84), int(lh * 0.16), int(lw * 0.20), int(lh * 0.28))
    odraw.ellipse((c1[0] - c1[2], c1[1] - c1[3], c1[0] + c1[2], c1[1] + c1[3]), fill=(*g1, a1))
    if glow2:
        g2 = _parse_hex(glow2)
        a2 = 52 if is_dark else 36
        odraw.ellipse((c2[0] - c2[2], c2[1] - c2[3], c2[0] + c2[2], c2[1] + c2[3]), fill=(*g2, a2))
    orb_layer = orb_layer.filter(ImageFilter.GaussianBlur(radius=56))
    orb_full = orb_layer.resize((w, h), Image.Resampling.BICUBIC)
    canvas = Image.alpha_composite(canvas, orb_full)

    if grid:
        grid_layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        gdraw = ImageDraw.Draw(grid_layer)
        line_col = (255, 255, 255, 13) if is_dark else (15, 23, 42, 12)
        step = 64
        for x in range(step, w, step):
            gdraw.line([(x, 0), (x, h)], fill=line_col, width=1)
        for y in range(step, h, step):
            gdraw.line([(0, y), (w, y)], fill=line_col, width=1)
        canvas = Image.alpha_composite(canvas, grid_layer)

    out = canvas.convert("RGB")
    dst_p = Path(dst)
    dst_p.parent.mkdir(parents=True, exist_ok=True)
    out.save(dst_p, format="PNG", optimize=True)
    return {"ok": True, "output": str(dst_p), "size": [w, h]}


def has_hard_edge_bar(path: str | Path) -> str | None:
    """Detect an artificial flat solid-color vertical bar on the left or right edge of a full-bleed cover photo
    (e.g. a custom script pasting a photo shifted right by 140px onto a dark canvas, leaving a hard seam)."""
    p = Path(path)
    if not p.is_file():
        return None
    try:
        with Image.open(p) as raw:
            im = raw.convert("RGB")
    except Exception:
        return None
    w, h = im.size
    if w < 300 or h < 150:
        return None
    # Downsample width to 240px for instant deterministic column-profile inspection
    sw, sh = 240, max(60, round(h * 240 / w))
    small = im.resize((sw, sh), Image.Resampling.BILINEAR)
    y0, y1 = int(sh * 0.12), int(sh * 0.88)
    col_std = []
    for x in range(sw):
        strip = small.crop((x, y0, x + 1, y1))
        col_std.append(sum(ImageStat.Stat(strip).stddev) / 3.0)
    # Check left edge (x=0..22%) and right edge (x=78%..100%)
    for side, indices in (("left", range(0, int(sw * 0.24))), ("right", range(sw - 1, int(sw * 0.76) - 1, -1))):
        flat_run = 0
        for x in indices:
            if col_std[x] <= 1.5:
                flat_run += 1
            else:
                break
        # A flat uniform band 3%..21% wide that abruptly jumps into textured photo (even under an 80% dark scrim!)
        if int(sw * 0.03) <= flat_run <= int(sw * 0.21):
            next_start = flat_run + 1 if side == "left" else sw - 1 - flat_run - 1
            probe = [col_std[next_start + (k if side == "left" else -k)] for k in range(1, 7)
                     if 0 <= next_start + (k if side == "left" else -k) < sw]
            if probe and (sum(probe) / len(probe)) >= 6.0:
                return f"{side} edge has a {round(100 * flat_run / sw)}% flat solid bar with a hard vertical seam"
    return None


def make_photo_scrim(
    src: str | Path,
    dst: str | Path,
    side: str = "left",
    color: str = "#0F1311",
    strength: float = 0.84,
    span: float = 0.58,
    size: tuple[int, int] = (1920, 1080),
) -> dict:
    """Fit a cover photo strictly edge-to-edge (1920x1080, zero offset bar or vertical seam) and apply a
    smooth cosine-eased readability scrim from the chosen text side."""
    w, h = size
    centering = (0.62, 0.50) if side == "left" else (0.38, 0.50) if side == "right" else (0.50, 0.42)
    with Image.open(src) as raw:
        photo = ImageOps.fit(raw.convert("RGB"), (w, h), method=Image.Resampling.LANCZOS, centering=centering)
    tint = Image.new("RGB", (w, h), _parse_hex(color))
    strength = max(0.0, min(0.95, float(strength)))
    span = max(0.25, min(0.90, float(span)))
    # Build 1D cosine-eased alpha ramp then scale to full size (instant & perfectly smooth!)
    if side in ("left", "right"):
        ramp = Image.new("L", (w, 1), 0)
        rpx = ramp.load()
        limit = max(1, int(w * span))
        for x in range(w):
            dist = x if side == "left" else (w - 1 - x)
            t = min(1.0, dist / limit)
            a = int(round(255 * strength * (0.5 * (1.0 + math.cos(math.pi * t))) ** 1.15))
            rpx[x, 0] = a
        mask = ramp.resize((w, h), Image.Resampling.NEAREST)
    else:  # bottom
        ramp = Image.new("L", (1, h), 0)
        rpx = ramp.load()
        limit = max(1, int(h * span))
        for y in range(h):
            dist = h - 1 - y
            t = min(1.0, dist / limit)
            a = int(round(255 * strength * (0.5 * (1.0 + math.cos(math.pi * t))) ** 1.15))
            rpx[0, y] = a
        mask = ramp.resize((w, h), Image.Resampling.NEAREST)
    out = Image.composite(tint, photo, mask)
    dst_p = Path(dst)
    dst_p.parent.mkdir(parents=True, exist_ok=True)
    if dst_p.suffix.lower() in (".jpg", ".jpeg"):
        out.save(dst_p, format="JPEG", quality=93, optimize=True)
    else:
        out.save(dst_p, format="PNG", optimize=True)
    return {"ok": True, "output": str(dst_p), "size": [w, h], "side": side, "seamless": True}


def main() -> None:
    ap = argparse.ArgumentParser(description="Cover craft helpers for PPT Agent")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_cut = sub.add_parser("cutout", help="Remove solid white studio backdrop to transparent PNG")
    p_cut.add_argument("src")
    p_cut.add_argument("dst")
    p_cut.add_argument("--threshold", type=int, default=234)
    p_cut.add_argument("--feather", type=float, default=1.6)

    p_scrim = sub.add_parser("scrim", help="Edge-to-edge 16:9 cover photo crop with seamless readability scrim")
    p_scrim.add_argument("src")
    p_scrim.add_argument("dst")
    p_scrim.add_argument("--side", choices=["left", "right", "bottom"], default="left")
    p_scrim.add_argument("--color", default="#0F1311")
    p_scrim.add_argument("--strength", type=float, default=0.84)
    p_scrim.add_argument("--span", type=float, default=0.58)

    p_glow = sub.add_parser("glow", help="Generate Linear/Stripe studio ambient glow backdrop PNG")
    p_glow.add_argument("dst")
    p_glow.add_argument("--bg", default="#0B1324")
    p_glow.add_argument("--glow1", default="#1D4ED8")
    p_glow.add_argument("--glow2", default="#F59E0B")
    p_glow.add_argument("--pos", choices=["right", "center", "top"], default="right")
    p_glow.add_argument("--grid", action="store_true")

    args = ap.parse_args()
    import json
    if args.cmd == "cutout":
        res = cutout_white_bg(args.src, args.dst, threshold=args.threshold, feather=args.feather)
    elif args.cmd == "scrim":
        res = make_photo_scrim(args.src, args.dst, side=args.side, color=args.color,
                               strength=args.strength, span=args.span)
    else:
        g2 = None if str(args.glow2).lower() in ("", "none") else args.glow2
        res = make_ambient_backdrop(args.dst, bg=args.bg, glow1=args.glow1, glow2=g2, pos=args.pos, grid=args.grid)
    print(json.dumps(res, ensure_ascii=False))


if __name__ == "__main__":
    main()
