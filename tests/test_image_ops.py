"""Selected decorative hues change without altering the rest of the image."""
import colorsys
import sys
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime"))
from ppt_agent.image_ops import recolor_image


def test_recolor_retains_shading_alpha_and_unselected_pixels(tmp_path) -> None:
    colors = [(255, 128, 0, 255), (128, 64, 0, 128), (255, 191, 128, 255),
              (255, 255, 255, 255), (71, 71, 71, 255), (0, 220, 20, 255), (255, 128, 0, 0)]
    source = tmp_path / "orange.png"
    image = Image.new("RGBA", (len(colors), 1)); image.putdata(colors); image.save(source)
    original_bytes = source.read_bytes()
    result = recolor_image(source, tmp_path / "blue.png", "#FF8000", "#0044FF")
    with Image.open(result["path"]) as output:
        actual = [output.getpixel((i, 0)) for i in range(output.width)]
        assert output.size == image.size and output.mode == "RGBA"
    assert result["changed_pixels"] == 3
    assert actual[3:] == colors[3:]
    assert [c[3] for c in actual] == [c[3] for c in colors]
    for before, after in zip(colors[:3], actual[:3]):
        old = colorsys.rgb_to_hsv(*(v / 255 for v in before[:3]))
        new = colorsys.rgb_to_hsv(*(v / 255 for v in after[:3]))
        assert new[0] == pytest.approx(colorsys.rgb_to_hsv(0, 68 / 255, 1)[0], abs=0.01)
        assert new[1:] == pytest.approx(old[1:], abs=0.01)
    assert source.read_bytes() == original_bytes


def test_hue_wrap_and_smooth_boundary(tmp_path) -> None:
    # Orange and magenta sit on opposite sides of red in the circular hue scale.
    hues = [0, 10, 20, 28, 34, 40, 350]
    pixels = [tuple(round(c * 255) for c in colorsys.hsv_to_rgb(h / 360, 1, 1)) for h in hues]
    image = Image.new("RGB", (len(pixels), 1)); image.putdata(pixels)
    source = tmp_path / "red.png"; image.save(source)
    recolor_image(source, tmp_path / "green.png", "#FF0000", "#00FF00", hue_tolerance=35)
    with Image.open(tmp_path / "green.png") as output:
        converted = output.convert("RGB")
        actual = [converted.getpixel((i, 0)) for i in range(converted.width)]
    shifted_hues = [colorsys.rgb_to_hsv(*(c / 255 for c in p))[0] * 360 for p in actual]
    assert shifted_hues[0] == pytest.approx(120, abs=2)
    assert shifted_hues[-1] == pytest.approx(110, abs=3)  # wraps across red
    assert actual[-2] == pixels[-2]                   # outside selection remains exact
    assert shifted_hues[2] - hues[2] > shifted_hues[3] - hues[3] > shifted_hues[4] - hues[4] >= 0


def test_pale_texture_crossing_saturation_threshold_stays_smooth(tmp_path) -> None:
    # Tiny beige texture variations used to flip between untouched beige and
    # fully blue at S=26, making an otherwise subtle paper texture look noisy.
    colors = [(255, 255 - round(s / 2), 255 - s, 180) for s in range(20, 112)]
    source = tmp_path / "paper.png"
    image = Image.new("RGBA", (len(colors), 1)); image.putdata(colors); image.save(source)
    recolor_image(source, tmp_path / "blue-paper.png", "#FF8000", "#0044FF")
    with Image.open(tmp_path / "blue-paper.png") as output:
        actual = [output.getpixel((i, 0)) for i in range(output.width)]
    assert actual[:7] == colors[:7]  # S<=26 remains byte-for-byte neutral
    assert max(abs(a - b) for left, right in zip(actual, actual[1:])
               for a, b in zip(left[:3], right[:3])) <= 4
    assert all(pixel[3] == 180 for pixel in actual)
    assert actual[-1][2] == 255 and actual[-1][0] < 160  # strong end still turns fully blue


@pytest.mark.parametrize("kwargs", [
    {"source_color": "orange"}, {"target_color": "#888888"}, {"source_color": "#FFFFFF"},
    {"hue_tolerance": 0}, {"hue_tolerance": 100}, {"hue_tolerance": float("nan")},
])
def test_invalid_adjustment_does_not_write(tmp_path, kwargs) -> None:
    source = tmp_path / "source.png"; Image.new("RGB", (2, 2), "orange").save(source)
    arguments = {"source_color": "#FF8000", "target_color": "#0044FF", **kwargs}
    with pytest.raises(ValueError):
        recolor_image(source, tmp_path / "nested" / "output.png", **arguments)
    assert not (tmp_path / "nested").exists()


def test_protects_source_existing_output_and_no_match(tmp_path) -> None:
    source = tmp_path / "green.png"; Image.new("RGB", (2, 2), "#00FF00").save(source)
    original_bytes = source.read_bytes()
    with pytest.raises(ValueError, match="must differ"):
        recolor_image(source, source, "#FF8000", "#0044FF")
    existing = tmp_path / "existing.png"; existing.write_bytes(b"keep me")
    with pytest.raises(ValueError, match="already exists"):
        recolor_image(source, existing, "#FF8000", "#0044FF")
    with pytest.raises(ValueError, match="No visible pixels"):
        recolor_image(source, tmp_path / "none.png", "#FF8000", "#0044FF")
    with pytest.raises(ValueError, match="must be a PNG"):
        recolor_image(source, tmp_path / "lossy.jpg", "#00FF00", "#0044FF")
    assert source.read_bytes() == original_bytes and existing.read_bytes() == b"keep me"
    assert not (tmp_path / "none.png").exists() and not (tmp_path / "lossy.jpg").exists()


@pytest.mark.parametrize("image_format", ["JPEG", "WEBP"])
def test_static_raster_formats_are_supported(tmp_path, image_format) -> None:
    source = tmp_path / ("source." + image_format.lower())
    Image.new("RGB", (8, 8), "#FF8000").save(source, format=image_format)
    result = recolor_image(source, tmp_path / "blue.png", "#FF8000", "#0044FF")
    assert result["changed_pixels"] == 64
    with Image.open(tmp_path / "blue.png") as output:
        assert output.format == "PNG" and output.getpixel((0, 0))[2] > 240


def test_animated_images_are_rejected(tmp_path) -> None:
    source = tmp_path / "animated.png"
    Image.new("RGB", (4, 4), "orange").save(source, save_all=True,
        append_images=[Image.new("RGB", (4, 4), "red")], duration=100, loop=0)
    with pytest.raises(ValueError, match="Animated"):
        recolor_image(source, tmp_path / "output.png", "#FF8000", "#0044FF")
    assert not (tmp_path / "output.png").exists()


def test_failed_png_save_keeps_source_and_publishes_nothing(tmp_path, monkeypatch) -> None:
    source = tmp_path / "original.jpg"; Image.new("RGB", (8, 8), "#FF8000").save(source)
    original_bytes = source.read_bytes()

    def fail_save(self, stream, **kwargs) -> None:
        stream.write(b"partial PNG")
        raise OSError("disk failure")

    monkeypatch.setattr(Image.Image, "save", fail_save)
    with pytest.raises(OSError, match="disk failure"):
        recolor_image(source, tmp_path / "new.png", "#FF8000", "#0044FF")
    assert source.read_bytes() == original_bytes
    assert set(tmp_path.iterdir()) == {source}


def test_atomic_install_does_not_overwrite_concurrent_output(tmp_path, monkeypatch) -> None:
    import ppt_agent.image_ops as image_ops
    source = tmp_path / "source.png"; Image.new("RGB", (8, 8), "#FF8000").save(source)
    target = tmp_path / "new.png"
    original_link = image_ops.os.link

    def racing_link(temporary, output) -> Any:
        target.write_bytes(b"another writer")
        return original_link(temporary, output)

    monkeypatch.setattr(image_ops.os, "link", racing_link)
    with pytest.raises(ValueError, match="already exists"):
        recolor_image(source, target, "#FF8000", "#0044FF")
    assert target.read_bytes() == b"another writer"
    assert set(tmp_path.iterdir()) == {source, target}
