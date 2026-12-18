"""Deterministic image adjustments for decorative assets in existing slides."""
from __future__ import annotations

import colorsys
import math
import os
import re
import tempfile
from pathlib import Path

from PIL import Image, ImageChops


def _hue(color: str) -> float:
    if not isinstance(color, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
        raise ValueError("Colors must use #RRGGBB")
    rgb = tuple(int(color[i:i + 2], 16) / 255 for i in (1, 3, 5))
    hue, saturation, _ = colorsys.rgb_to_hsv(*rgb)
    if saturation < 0.1:
        raise ValueError("source_color and target_color need a chromatic hue; gray/white/black cannot be hue-shifted")
    return hue


def recolor_image(source: Path, output: Path, source_color: str, target_color: str,
                  hue_tolerance: float = 35) -> dict:
    """Shift a decorative image's selected hue, retaining saturation, value and alpha.

    The two representative colors specify *hues*, not exact RGB replacements.
    Colors within half the tolerance receive the full shift; a smoothstep falloff
    reaches zero at the tolerance boundary. Near-neutral colors blend smoothly
    into the adjustment (HSV saturation 26..102), avoiding speckles in paper
    textures. Neutral and transparent pixels are untouched. Fully selected
    chromatic pixels retain saturation/value apart from rounding differences.
    """
    source, output = Path(source).resolve(), Path(output).resolve()
    if source == output:
        raise ValueError("Write a new image; source and output must differ")
    if output.exists():
        raise ValueError("Output already exists; choose a new PNG path")
    if output.suffix.lower() != ".png":
        raise ValueError("Output must be a PNG to preserve alpha and avoid lossy recompression")
    if (isinstance(hue_tolerance, bool) or not isinstance(hue_tolerance, (int, float))
            or not math.isfinite(hue_tolerance) or not 1 <= hue_tolerance <= 90):
        raise ValueError("hue_tolerance must be between 1 and 90 degrees")
    source_hue, target_hue = _hue(source_color), _hue(target_color)
    delta = (target_hue - source_hue + 0.5) % 1 - 0.5
    if abs(delta) < 1e-9:
        raise ValueError("source_color and target_color have the same hue; no color change requested")

    with Image.open(source) as image:
        if image.format not in {"PNG", "JPEG", "WEBP"}:
            raise ValueError("Only PNG, JPEG and WebP images are supported")
        if getattr(image, "n_frames", 1) != 1:
            raise ValueError("Animated images are unsupported; use a static image")
        image.load()
        rgba = image.convert("RGBA")
    rgb, alpha = rgba.convert("RGB"), rgba.getchannel("A")
    hue, saturation, value = rgb.convert("HSV").split()
    lut = []
    for index in range(256):
        angle = index / 255
        distance = abs((angle - source_hue + 0.5) % 1 - 0.5) * 360
        progress = max(0.0, min(1.0, 2 * (1 - distance / hue_tolerance)))
        weight = progress * progress * (3 - 2 * progress)
        lut.append(round(((angle + delta * weight) % 1) * 255) if weight else index)
    shifted = Image.merge("HSV", (hue.point(lut), saturation, value)).convert("RGB")
    # Composite only pixels whose hue actually changes. Unselected RGB colors
    # must survive byte-for-byte, avoiding quantisation of the whole asset.
    mask = hue.point([255 if lut[i] != i else 0 for i in range(256)])
    saturation_lut = []
    for index in range(256):
        progress = max(0.0, min(1.0, (index - 26) / (102 - 26)))
        saturation_lut.append(round(255 * progress * progress * (3 - 2 * progress)))
    mask = ImageChops.multiply(mask, saturation.point(saturation_lut))
    mask = ImageChops.multiply(mask, alpha.point([0] + [255] * 255))
    recolored = Image.composite(shifted, rgb, mask)
    difference = ImageChops.difference(recolored, rgb)
    red, green, blue = difference.split()
    changed = ImageChops.lighter(ImageChops.lighter(red, green), blue).point([0] + [255] * 255)
    changed_pixels = changed.histogram()[255]
    if not changed_pixels:
        raise ValueError("No visible pixels matched the source hue; inspect the image or choose another source_color")
    recolored.putalpha(alpha)
    output.parent.mkdir(parents=True, exist_ok=True)
    # Complete the PNG before publishing its name. A hard link provides atomic
    # exclusive installation: rename/replace would overwrite a concurrent file.
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=output.parent, prefix=f".{output.name}.", suffix=".tmp",
                                         delete=False) as stream:
            temporary = Path(stream.name)
            recolored.save(stream, format="PNG")
        os.link(temporary, output)
    except FileExistsError:
        raise ValueError("Output already exists; choose a new PNG path") from None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return {"path": str(output), "size": list(recolored.size), "bytes": output.stat().st_size,
            "mode": "hue_shift", "source_color": source_color, "target_color": target_color,
            "hue_tolerance": hue_tolerance, "changed_pixels": changed_pixels,
            "changed_fraction": round(changed_pixels / (recolored.width * recolored.height), 6),
            "note": "Colors specify hues only; chromatic shading and alpha are retained, with a smooth blend for near-neutral texture."}
