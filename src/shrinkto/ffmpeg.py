"""Finding ffmpeg, reading what is inside a file, and running encodes."""

from __future__ import annotations

import os
import re
import shutil
import signal
import subprocess
import tempfile
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Callable, List, Optional

from . import ShrinkError, guard

ProgressFn = Callable[[float], None]  # called with a fraction from 0 to 1

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _run(cmd: List[str], timeout: Optional[float] = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        creationflags=_NO_WINDOW,
    )


@lru_cache(maxsize=None)
def _encoders(exe: str) -> str:
    try:
        return _run([exe, "-hide_banner", "-encoders"], timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def has_encoder(name: str) -> bool:
    return re.search(rf"^\s*[VAS][\w.]{{5}}\s+{re.escape(name)}\s", _encoders(ffmpeg_exe()), re.M) is not None


@lru_cache(maxsize=None)
def ffmpeg_exe() -> str:
    """Path to an ffmpeg that can write H.264.

    Order: SHRINK_FFMPEG, then ffmpeg on the PATH, then the copy that ships
    with the imageio-ffmpeg package. So nobody has to install ffmpeg by hand.
    """
    override = os.environ.get("SHRINK_FFMPEG")
    if override:
        if not Path(override).is_file():
            raise ShrinkError(f"SHRINK_FFMPEG points to '{override}', but there is no file there.")
        return override

    system = shutil.which("ffmpeg")
    if system and "libx264" in _encoders(system):
        return system

    try:
        import imageio_ffmpeg

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:  # noqa: BLE001 - any failure here means "no bundled copy"
        pass

    if system:
        return system
    raise ShrinkError(
        "I couldn't find ffmpeg, the engine that does the shrinking.",
        tip="Reinstall with: pipx install --force shrinkto",
    )


@dataclass
class MediaInfo:
    duration: float = 0.0
    bitrate_kbps: float = 0.0
    has_video: bool = False
    width: int = 0
    height: int = 0
    fps: float = 0.0
    has_audio: bool = False
    audio_channels: int = 2
    audio_kbps: float = 0.0
    hdr: str = ""  # "hlg" or "pq" for HDR video, else empty
    audio_streams: int = 0
    subtitle_streams: int = 0
    data_streams: int = 0  # GPS logs and other non-picture, non-sound tracks
    audio_layout: str = ""  # "mono", "stereo", "5.1", ...
    format: str = ""  # ffmpeg's name for the container
    creation_time: str = ""
    has_location: bool = False


# Containers shrink will open. Each is one self-contained media file.
# Left out on purpose: playlists and scripts that pull in other files or
# network addresses (concat, HLS, DASH, SDP) and numbered image sequences.
MEDIA_FORMATS = (
    "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,avi,asf,flv,mpegts,mpeg,mpegvideo,m4v,h264,hevc,"
    "gif,ivf,nut,rm,mxf,dv,wav,w64,mp3,flac,ogg,aac,aiff,caf,ac3,eac3,amr,ape,wv,tta"
)
# For photos that Pillow can't read: HEIC and AVIF are mov-family files.
PICTURE_FORMATS = "mov,mp4,m4a,3gp,3g2,mj2,png_pipe,jpeg_pipe,bmp_pipe,tiff_pipe,webp_pipe,gif"


def source_args(path: Path, formats: str = MEDIA_FORMATS) -> List[str]:
    """Arguments that make ffmpeg open exactly this one local file.

    The path is made absolute so a name like "http:x.mp4" or "concat:a|b"
    is read as a file name and never as an ffmpeg address. Only the local
    file protocol and the listed containers are allowed.
    """
    return ["-protocol_whitelist", "file", "-format_whitelist", formats, "-i", os.path.abspath(path)]


_FORMAT_RE = re.compile(r"Input #0, (.+?), from '")
_CREATED_RE = re.compile(r"^\s*creation_time\s*:\s*(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z?)", re.M)
_LOCATION_RE = re.compile(r"^\s*\S*location\S*\s*:", re.M | re.I)
_DURATION_RE = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")
_BITRATE_RE = re.compile(r"Duration:.*bitrate:\s*(\d+)\s*kb/s")
_VIDEO_RE = re.compile(r"Stream #\d+:\d+.*?: Video: .*?[, ](\d{2,5})x(\d{2,5})[\s,\[]")
_FPS_RE = re.compile(r"([\d.]+)\s*fps")
_TBR_RE = re.compile(r"([\d.]+)\s*tbr")
_AUDIO_RE = re.compile(r"Stream #\d+:\d+.*?: Audio: (.*)")
_TIME_RE = re.compile(r"time=(\d+):(\d+):(\d+(?:\.\d+)?)")


def _seconds(match: re.Match) -> float:
    return int(match.group(1)) * 3600 + int(match.group(2)) * 60 + float(match.group(3))


def probe(path: Path) -> MediaInfo:
    """Read duration, picture size, frame rate and audio from `ffmpeg -i`."""
    result = _run([ffmpeg_exe(), "-hide_banner"] + source_args(path), timeout=120)
    text = result.stderr
    info = MediaInfo()
    if "not on whitelist" in text:
        if _points_elsewhere(path):
            raise ShrinkError(
                f"'{path.name}' is a playlist or script that points to other files, not a video or sound file itself.",
                tip="shrink only opens the one file you give it. Give it the real video or audio file.",
            )
        raise ShrinkError(
            f"'{path.name}' isn't a kind of file I can shrink.",
            tip="shrink works on videos, images, audio files and PDFs.",
        )
    match = _FORMAT_RE.search(text)
    if match:
        info.format = match.group(1)
    match = _CREATED_RE.search(text)
    if match:
        info.creation_time = match.group(1)
    info.has_location = _LOCATION_RE.search(text) is not None

    match = _DURATION_RE.search(text)
    if match:
        info.duration = _seconds(match)
    match = _BITRATE_RE.search(text)
    if match:
        info.bitrate_kbps = float(match.group(1))

    for line in text.splitlines():
        if "Video:" in line and "attached pic" not in line and not info.has_video:
            match = _VIDEO_RE.search(line)
            if match:
                info.has_video = True
                info.width, info.height = int(match.group(1)), int(match.group(2))
                rate = _FPS_RE.search(line) or _TBR_RE.search(line)
                info.fps = float(rate.group(1)) if rate else 30.0
                if "arib-std-b67" in line:
                    info.hdr = "hlg"
                elif "smpte2084" in line:
                    info.hdr = "pq"
        elif "Stream #" in line and ": Subtitle:" in line:
            info.subtitle_streams += 1
        elif "Stream #" in line and ": Data:" in line:
            info.data_streams += 1
        elif "Stream #" in line and ": Audio:" in line and info.has_audio:
            info.audio_streams += 1
        elif "Audio:" in line and not info.has_audio:
            match = _AUDIO_RE.search(line)
            if match:
                info.audio_streams += 1
                info.has_audio = True
                details = match.group(1)
                parts = [part.strip() for part in details.split(",")]
                rates = [i for i, part in enumerate(parts) if part.endswith(" Hz")]
                if rates and rates[0] + 1 < len(parts):
                    info.audio_layout = parts[rates[0] + 1].split("(")[0].strip()
                info.audio_channels = 1 if info.audio_layout == "mono" or "mono" in details else 2
                rate = re.search(r"(\d+)\s*kb/s", details)
                if rate:
                    info.audio_kbps = float(rate.group(1))

    if not info.has_video and not info.has_audio:
        raise ShrinkError(
            f"I couldn't read '{path.name}'. It may be damaged, or not a media file.",
            tip="shrink works on videos, images, audio files and PDFs.",
        )

    if info.duration <= 0:
        info.duration = _measure_duration(path)
    if info.fps <= 0 or info.fps > 240:
        info.fps = 30.0
    return info


def _points_elsewhere(path: Path) -> bool:
    """True for playlists and scripts whose job is to name other files or addresses."""
    try:
        with path.open("rb") as handle:
            head = handle.read(4096).lstrip().lower()
    except OSError:
        return False
    starts = (b"ffconcat", b"#extm3u", b"v=0", b"<mpd", b"<smil", b"[playlist]", b"rtsp://", b"http://", b"https://")
    return head.startswith(starts) or b"<mpd" in head[:1024] or path.suffix.lower() in (".m3u", ".m3u8", ".mpd", ".sdp", ".pls")


def _measure_duration(path: Path) -> float:
    """Some files do not state a duration. Read through them to find it."""
    result = _run(
        [ffmpeg_exe(), "-hide_banner"] + source_args(path) + ["-c", "copy", "-f", "null", os.devnull],
        timeout=600,
    )
    times = _TIME_RE.findall(result.stderr)
    if not times:
        return 0.0
    hours, minutes, seconds = times[-1]
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds)


@lru_cache(maxsize=None)
def tonemap_exe() -> Optional[str]:
    """An ffmpeg that can convert HDR video to normal colours, or None.

    That needs the zscale filter, which some system builds leave out. The
    copy that comes with imageio-ffmpeg has it.
    """
    candidates = [ffmpeg_exe()]
    try:
        import imageio_ffmpeg

        candidates.append(imageio_ffmpeg.get_ffmpeg_exe())
    except Exception:  # noqa: BLE001
        pass
    for exe in candidates:
        try:
            filters = _run([exe, "-hide_banner", "-filters"], timeout=30).stdout
        except (OSError, subprocess.SubprocessError):
            continue
        if " zscale " in filters and " tonemap " in filters and "libx264" in _encoders(exe):
            return exe
    return None


def run_ffmpeg(
    args: List[str],
    duration: float = 0.0,
    progress: Optional[ProgressFn] = None,
    exe: Optional[str] = None,
) -> None:
    """Run ffmpeg with the given arguments and report progress as it goes."""
    cmd = [exe or ffmpeg_exe(), "-hide_banner", "-nostdin", "-y", "-loglevel", "error", "-nostats", "-progress", "pipe:1"] + args
    with tempfile.TemporaryFile(mode="w+", encoding="utf-8", errors="replace") as errors:
        process = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=errors,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=_NO_WINDOW,
            # Its own process group, so one signal stops ffmpeg and anything it started.
            start_new_session=os.name == "posix",
        )
        guard.watch_process(process.pid)
        try:
            assert process.stdout is not None
            for line in process.stdout:
                if progress and duration > 0 and line.startswith(("out_time_us=", "out_time_ms=")):
                    value = line.split("=", 1)[1].strip()
                    if value.lstrip("-").isdigit():
                        progress(max(0.0, min(1.0, int(value) / 1_000_000 / duration)))
            process.wait()
        except BaseException:
            _stop(process)
            raise
        finally:
            guard.unwatch_process(process.pid)
        if process.returncode != 0:
            errors.seek(0)
            detail = errors.read().strip()
            raise FFmpegFailed(detail)
    if progress:
        progress(1.0)


def _stop(process: subprocess.Popen) -> None:
    """Kill ffmpeg and its process group, and wait until it is gone."""
    try:
        if os.name == "posix":
            os.killpg(process.pid, signal.SIGKILL)
        else:
            process.kill()
    except (OSError, ProcessLookupError):
        pass
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        pass


class FFmpegFailed(ShrinkError):
    def __init__(self, detail: str) -> None:
        lowered = detail.lower()
        if "no space left" in lowered:
            message, tip = "Your disk is full, so I couldn't write the smaller file.", "Free up some space and try again."
        elif "permission denied" in lowered:
            message, tip = "I'm not allowed to write in that folder.", "Copy the file to your Desktop and try again there."
        elif "invalid data found" in lowered or "moov atom not found" in lowered:
            message, tip = "That file looks damaged or incomplete, so I couldn't read it.", "Check that it plays, then try again."
        else:
            message, tip = "Something went wrong while shrinking this file.", "Run again with SHRINK_DEBUG=1 to see the technical details."
        super().__init__(message, tip)
        self.detail = detail


def playable(path: Path) -> bool:
    """True if ffmpeg can decode the whole file without errors."""
    result = _run(
        [ffmpeg_exe(), "-hide_banner", "-v", "error"] + source_args(path) + ["-f", "null", os.devnull],
        timeout=600,
    )
    return result.returncode == 0 and not result.stderr.strip()


@lru_cache(maxsize=None)
def hardware_encoder() -> Optional[str]:
    """Name of a hardware H.264 encoder that really works here, or None."""
    for name in ("h264_videotoolbox", "h264_nvenc", "h264_qsv", "h264_amf"):
        if not has_encoder(name):
            continue
        try:
            result = _run(
                [
                    ffmpeg_exe(), "-hide_banner", "-v", "error", "-f", "lavfi",
                    "-i", "color=c=gray:s=640x360:r=30:d=0.3",
                    "-c:v", name, "-b:v", "500k", "-pix_fmt", "yuv420p", "-f", "null", os.devnull,
                ],
                timeout=30,
            )
        except (OSError, subprocess.SubprocessError):
            continue
        if result.returncode == 0:
            return name
    return None
