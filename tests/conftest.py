"""Synthetic test files, made once per test run with ffmpeg and Pillow."""

import random
import subprocess

import pytest
from PIL import Image

from shrinkto.ffmpeg import ffmpeg_exe


def _ffmpeg(*args):
    subprocess.run([ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-y", *args], check=True)


@pytest.fixture(scope="session")
def media(tmp_path_factory):
    return tmp_path_factory.mktemp("media with spaces")


@pytest.fixture(scope="session")
def video(media):
    """6 seconds of 720p test pattern with a tone, roughly 15 MB."""
    path = media / "my clip.mov"
    _ffmpeg(
        "-f", "lavfi", "-i", "testsrc2=s=1280x720:r=30:d=6",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=6",
        "-vf", "noise=alls=4:allf=t", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "16",
        "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k", str(path),
    )
    return path


@pytest.fixture(scope="session")
def silent_video(media):
    path = media / "silent.mp4"
    _ffmpeg(
        "-f", "lavfi", "-i", "testsrc2=s=640x360:r=60:d=4",
        "-vf", "noise=alls=4:allf=t", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "14",
        "-pix_fmt", "yuv420p", str(path),
    )
    return path


@pytest.fixture(scope="session")
def audio(media):
    """20 seconds of stereo WAV, about 3.5 MB."""
    path = media / "voice memo.wav"
    _ffmpeg("-f", "lavfi", "-i", "anoisesrc=d=20:c=pink:a=0.3", "-ac", "2", "-ar", "44100", str(path))
    return path


def _noisy_image(width, height, mode="RGB"):
    rng = random.Random(7)
    small = Image.frombytes("RGB", (width // 4, height // 4), rng.randbytes(width // 4 * (height // 4) * 3))
    picture = Image.blend(
        small.resize((width, height), Image.BICUBIC),
        Image.linear_gradient("L").resize((width, height)).convert("RGB"),
        0.4,
    )
    return picture.convert(mode)


@pytest.fixture(scope="session")
def png(media):
    path = media / "photo.png"
    _noisy_image(1600, 1200).save(path)
    return path


@pytest.fixture(scope="session")
def transparent_png(media):
    path = media / "sticker.png"
    picture = _noisy_image(1200, 1200, "RGBA")
    picture.putalpha(Image.radial_gradient("L").resize((1200, 1200)))
    picture.save(path)
    return path


@pytest.fixture(scope="session")
def jpg(media):
    path = media / "holiday pic.jpg"
    _noisy_image(2400, 1800).save(path, quality=97)
    return path


@pytest.fixture(scope="session")
def pdf(media):
    path = media / "scan.pdf"
    pages = [_noisy_image(1700, 2200) for _ in range(3)]
    pages[0].save(path, save_all=True, append_images=pages[1:], resolution=200, quality=95)
    return path
