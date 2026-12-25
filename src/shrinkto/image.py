"""Shrinking an image: lower the quality first, then the dimensions."""

from __future__ import annotations

import io
import math
import os
import shutil
import struct
import subprocess
from pathlib import Path
from typing import Callable, List, Optional, Tuple

from PIL import Image, ImageOps, UnidentifiedImageError

from . import ShrinkError
from .ffmpeg import PICTURE_FORMATS, run_ffmpeg, source_args
from .sizes import human

Image.MAX_IMAGE_PIXELS = 600_000_000

FORMATS = {"jpg": "JPEG", "jpeg": "JPEG", "png": "PNG", "webp": "WEBP"}
QUALITY_MAX = 92
QUALITY_MIN = 40
MIN_SIDE = 16
# A PNG resized to at least this fraction of its width keeps full colour.
# Below it, 256 colours at a larger size looks better.
PNG_FULL_COLOUR_SCALE = 0.7


def output_format(src: Path, wanted: Optional[str]) -> str:
    """Return 'jpg', 'png' or 'webp' for the output file."""
    if wanted:
        key = wanted.lower().lstrip(".")
        if key not in FORMATS:
            raise ShrinkError(
                f"I can't save images as '{wanted}'.",
                tip="Use --to jpg, --to png or --to webp.",
            )
        return "jpg" if key == "jpeg" else key
    ext = src.suffix.lower().lstrip(".")
    if ext in ("jpg", "jpeg"):
        return "jpg"
    if ext in ("png", "webp"):
        return ext
    return "jpg"


def declared_size(path: Path) -> Optional[Tuple[int, int]]:
    """Picture size written inside a HEIC or AVIF file, or None.

    These files often store the picture as a grid of small tiles. The full
    size is the largest 'ispe' (image spatial extents) entry in the header.
    """
    try:
        with path.open("rb") as handle:
            head = handle.read(1_000_000)
    except OSError:
        return None
    if head[4:8] != b"ftyp":
        return None
    best: Optional[Tuple[int, int]] = None
    start = 0
    while True:
        at = head.find(b"ispe", start)
        if at < 0 or at + 16 > len(head):
            break
        width, height = struct.unpack(">II", head[at + 8:at + 16])
        if 0 < width < 100_000 and 0 < height < 100_000 and (best is None or width * height > best[0] * best[1]):
            best = (width, height)
        start = at + 4
    return best


def _whole_picture(image: Image.Image, expected: Optional[Tuple[int, int]]) -> bool:
    if expected is None:
        return True
    return image.size in (expected, expected[::-1])


def _decode_with(tool: str, src: Path, decoded: Path) -> Optional[Image.Image]:
    try:
        if tool == "ffmpeg":
            run_ffmpeg(source_args(src, PICTURE_FORMATS) + ["-frames:v", "1", "-update", "1", str(decoded)])
        else:  # sips, the converter built into macOS
            done = subprocess.run(
                [tool, "-s", "format", "png", os.path.abspath(src), "--out", str(decoded)],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            if done.returncode != 0:
                return None
        image = Image.open(decoded)
        image.load()
        return image
    except (ShrinkError, UnidentifiedImageError, OSError):
        return None


def _open(src: Path, work: Path) -> Tuple[Image.Image, Optional[Image.Exif], bool]:
    """Open any image. Returns (image, its EXIF details if readable, whether it is animated).

    EXIF is None when the format's details can't be read here (HEIC).
    """
    try:
        image = Image.open(src)
        image.load()
    except (UnidentifiedImageError, OSError):
        # Formats Pillow can't read (HEIC and friends): let ffmpeg decode them,
        # and make sure we got the whole picture and not one tile of it.
        expected = declared_size(src)
        image = None
        tools = ["ffmpeg"] + ([shutil.which("sips")] if shutil.which("sips") else [])
        for number, tool in enumerate(tools):
            candidate = _decode_with(tool, src, work / f"decoded{number}.png")
            if candidate is not None and _whole_picture(candidate, expected):
                image = candidate
                break
        if image is None:
            if expected:
                raise ShrinkError(
                    f"I couldn't read all of '{src.name}' ({expected[0]}×{expected[1]}), so I stopped "
                    "before saving a cropped picture.",
                    tip="Export it as a JPG first (on iPhone: share it by email or AirDrop), then shrink that.",
                )
            raise ShrinkError(
                f"I couldn't open '{src.name}' as an image.",
                tip="Try exporting it as a JPG or PNG first.",
            )
        return image, None, False
    animated = bool(getattr(image, "is_animated", False))
    turned = ImageOps.exif_transpose(image)  # also clears the "rotate me" tag from its EXIF
    return turned, turned.getexif(), animated


GPS_TAG, EXIF_TAG, DATE_TAG, TAKEN_TAGS = 0x8825, 0x8769, 0x0132, (0x9003, 0x9004)


def _details_to_keep(exif: Optional[Image.Exif], details: str) -> Optional[bytes]:
    """EXIF bytes for the copy: everything, only the dates, or nothing."""
    if exif is None or not len(exif) or details == "none":
        return None
    if details == "keep":
        return exif.tobytes()
    dates = Image.Exif()
    if exif.get(DATE_TAG):
        dates[DATE_TAG] = exif[DATE_TAG]
    taken = exif.get_ifd(EXIF_TAG)
    kept = {tag: taken[tag] for tag in TAKEN_TAGS if taken.get(tag)}
    if kept:
        dates.get_ifd(EXIF_TAG).update(kept)
    return dates.tobytes() if len(dates) or kept else None


def _prepare(image: Image.Image, fmt: str) -> Image.Image:
    has_alpha = image.mode in ("RGBA", "LA", "PA") or (image.mode == "P" and "transparency" in image.info)
    if fmt == "jpg":
        if has_alpha:
            rgba = image.convert("RGBA")
            flat = Image.new("RGB", rgba.size, (255, 255, 255))
            flat.paste(rgba, mask=rgba.split()[-1])
            return flat
        return image.convert("RGB")
    return image.convert("RGBA" if has_alpha else "RGB")


def _resized(image: Image.Image, scale: float) -> Image.Image:
    if scale >= 0.999:
        return image
    size = (max(1, round(image.width * scale)), max(1, round(image.height * scale)))
    return image.resize(size, Image.LANCZOS)


# EXIF bytes written into every encoded copy. Set once per picture by shrink_image.
_exif_bytes: Optional[bytes] = None


def _encode(image: Image.Image, fmt: str, quality: int, icc: Optional[bytes], optimize: bool = True) -> bytes:
    buffer = io.BytesIO()
    extra = {"icc_profile": icc} if icc else {}
    if _exif_bytes:
        extra["exif"] = _exif_bytes
    if fmt == "jpg":
        image.save(buffer, "JPEG", quality=quality, optimize=True, progressive=True, **extra)
    elif fmt == "webp":
        image.save(buffer, "WEBP", quality=quality, method=4, **extra)
    else:
        image.save(buffer, "PNG", optimize=optimize, **extra)
    return buffer.getvalue()


def _palette(image: Image.Image) -> Image.Image:
    if image.mode == "RGBA":
        return image.quantize(256, method=Image.Quantize.FASTOCTREE)
    return image.quantize(256, method=Image.Quantize.MEDIANCUT)


def _best_quality(image: Image.Image, fmt: str, limit: int, icc) -> Optional[bytes]:
    """Highest quality that fits, or None if even the lowest is too big."""
    data = _encode(image, fmt, QUALITY_MAX, icc)
    if len(data) <= limit:
        return data
    smallest = _encode(image, fmt, QUALITY_MIN, icc)
    if len(smallest) > limit:
        return None
    best, low, high = smallest, QUALITY_MIN + 1, QUALITY_MAX - 1
    while low <= high:
        mid = (low + high) // 2
        data = _encode(image, fmt, mid, icc)
        if len(data) <= limit:
            best, low = data, mid + 1
        else:
            high = mid - 1
    return best


def _largest_png(base: Image.Image, limit: int, icc, reduce_colours: bool, tick) -> Optional[Tuple[float, bytes]]:
    """Largest size at which a PNG fits. Returns (scale, data) or None."""

    def encode(scale: float) -> bytes:
        tick()
        image = _resized(base, scale)
        if reduce_colours:
            return _encode(_palette(image), "png", 0, None)
        return _encode(image, "png", 0, icc)

    floor = MIN_SIDE / min(base.size)
    if floor >= 1:
        return None
    data = encode(floor)
    if len(data) > limit:
        return None
    best = (floor, data)
    low, high = floor, 1.0
    for _ in range(7):
        mid = (low + high) / 2
        data = encode(mid)
        if len(data) <= limit:
            best, low = (mid, data), mid
        else:
            high = mid
        if len(best[1]) >= limit * 0.93:
            break
    return best


def _shrink_png(base: Image.Image, limit: int, icc, tick, status) -> Tuple[Optional[bytes], List[str]]:
    data = _encode(base, "png", 0, icc)
    if len(data) <= limit:
        return data, []
    tip = "Add --to jpg or --to webp to keep more detail at this size."

    reduced_full = _encode(_palette(base), "png", 0, None)
    full_colour = _largest_png(base, limit, icc, False, tick)
    if full_colour and full_colour[0] >= PNG_FULL_COLOUR_SCALE:
        scale, data = full_colour
        image = _resized(base, scale)
        status(f"{image.width}×{image.height}")
        return data, [f"PNG can't lose quality gently, so the picture was resized to {image.width}×{image.height}. {tip}"]
    if len(reduced_full) <= limit:
        return reduced_full, [f"PNG can't lose quality gently, so the picture was reduced to 256 colours. {tip}"]
    reduced = _largest_png(base, limit, icc, True, tick)
    if reduced is None:
        return None, []
    scale, data = reduced
    image = _resized(base, scale)
    status(f"{image.width}×{image.height}")
    return data, [
        f"PNG can't lose quality gently, so the picture was reduced to 256 colours and resized to "
        f"{image.width}×{image.height}. {tip}"
    ]


def shrink_image(
    src: Path,
    dst: Path,
    limit: int,
    fmt: str,
    progress: Callable[[float], None],
    status: Callable[[str], None],
    details: str = "date",
) -> List[str]:
    """Write dst no larger than limit bytes. Returns notes to show the user.

    dst must be inside a folder shrink created for this run.
    """
    global _exif_bytes
    original, exif, animated = _open(src, dst.parent)
    _exif_bytes = _details_to_keep(exif, details)
    icc = original.info.get("icc_profile")
    base = _prepare(original, fmt)
    notes: List[str] = []
    data = None
    full_size_floor = 0
    steps = [0]

    def tick() -> None:
        steps[0] += 1
        progress(min(0.95, steps[0] / 12))

    if fmt == "png":
        data, notes = _shrink_png(base, limit, icc, tick, status)
    else:
        scale = 1.0
        for _ in range(14):
            tick()
            image = _resized(base, scale)
            status(f"{image.width}×{image.height}")
            data = _best_quality(image, fmt, limit, icc)
            if data is not None or min(image.width, image.height) <= MIN_SIDE:
                break
            size = len(_encode(image, fmt, QUALITY_MIN, icc))
            full_size_floor = full_size_floor or size
            scale *= max(0.4, min(0.9, math.sqrt(limit / size) * 0.95))

    if data is None:
        raise ShrinkError(
            f"I couldn't get this image under {human(limit)}.",
            tip="That size is too small for a picture. Try a bigger one, like 100kb.",
        )

    # Last check before anything is saved: same shape as the original.
    with Image.open(io.BytesIO(data)) as result:
        width, height = result.size
    # Height the result should have for its width, give or take rounding.
    off_by = abs(height - width * base.height / base.width)
    if width > base.width or height > base.height or off_by > 1.5:
        raise ShrinkError(
            f"Something went wrong shrinking '{src.name}': the result was {width}×{height}, which doesn't "
            f"match the original's {base.width}×{base.height} shape. Nothing was saved.",
            tip="Please report this. Exporting the picture as a JPG first may help.",
        )

    if width < base.width * 0.5:
        advice = "A bigger size will keep it sharper."
        if fmt != "png" and full_size_floor:
            advice = f"About {human(full_size_floor * 1.05)} would keep it at full size."
        notes.append(
            f"Heads up: to fit, the picture went from {base.width}×{base.height} to {width}×{height}. "
            f"It will look soft when viewed large. {advice}"
        )
    if animated:
        notes.append("Heads up: this picture is animated. Only its first frame is in the copy.")
    if exif is None:
        notes.append("Details stored in this kind of photo (date, camera, location) are not copied.")
    elif details != "keep" and exif.get_ifd(GPS_TAG):
        kept = "The date was kept. " if details == "date" and _exif_bytes else ""
        notes.append(f"The location stored in this photo was left out of the copy. {kept}Add --keep-details to keep everything.")
    dst.write_bytes(data)
    progress(1.0)
    return notes
