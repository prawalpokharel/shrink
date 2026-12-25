"""Shrinking an audio file by choosing a bitrate that fits."""

from __future__ import annotations

from pathlib import Path
from typing import Callable, List, Optional

from . import ShrinkError
from .ffmpeg import MediaInfo, has_encoder, probe, run_ffmpeg, source_args
from .sizes import human, human_up

BITRATES = [256, 192, 160, 128, 112, 96, 80, 64, 56, 48, 40, 32, 24, 16]
# Share of the target the audio itself may use. MP3 lands on its bitrate
# almost exactly. AAC runs a few percent over and M4A adds a small index.
FILL = {"mp3": 0.985, "m4a": 0.93}
HEADROOM_KBPS = 0.5


def output_format(src: Path, wanted: Optional[str]) -> str:
    """Return 'mp3' or 'm4a'."""
    if wanted:
        key = wanted.lower().lstrip(".")
        if key not in ("mp3", "m4a", "aac"):
            raise ShrinkError(f"I can't save audio as '{wanted}'.", tip="Use --to mp3 or --to m4a.")
        key = "m4a" if key == "aac" else key
    else:
        key = "mp3" if src.suffix.lower() == ".mp3" else "m4a"
    if key == "mp3" and not has_encoder("libmp3lame"):
        key = "m4a"
    return key


def shrink_audio(
    src: Path,
    dst: Path,
    limit: int,
    fmt: str,
    info: MediaInfo,
    progress: Callable[[float], None],
    status: Callable[[str], None],
    details: str = "date",
) -> List[str]:
    """Write dst no larger than limit bytes. Tags such as title and artist are
    kept unless details is "none"."""
    notes: List[str] = []
    if info.audio_streams > 1:
        notes.append("This file has more than one audio track. Only the first is kept.")
    duration = max(info.duration, 0.1)
    # Audio containers add very little, and a miss is retried one step lower.
    budget = limit * 8 / duration / 1000 * FILL[fmt] - HEADROOM_KBPS
    ceiling = info.audio_kbps or info.bitrate_kbps or 320
    steps = [b for b in BITRATES if b <= budget and b <= max(ceiling, 16)]
    if not steps:
        # The exact size at which the lowest bitrate starts to fit, so asking for it works.
        needed = (BITRATES[-1] + HEADROOM_KBPS) / FILL[fmt] * 1000 / 8 * duration
        raise ShrinkError(
            f"This recording is too long to fit in {human(limit)}.",
            tip=f"The smallest I can make it is about {human_up(needed)}.",
        )

    size = 0
    for kbps in steps[:4]:
        mono = kbps <= 48 or info.audio_channels == 1
        status(f"{kbps} kbps {'mono' if mono else 'stereo'} {fmt}")
        args = source_args(src) + ["-map", "0:a:0", "-vn", "-sn", "-dn", "-b:a", f"{kbps}k", "-ac", "1" if mono else "2"]
        if details == "none":
            args += ["-map_metadata", "-1"]
        if fmt == "mp3":
            args += ["-c:a", "libmp3lame", "-f", "mp3"]
            # MP3 only allows bitrates under 32 kbps at lower sample rates.
            if kbps < 32:
                args += ["-ar", "16000" if kbps <= 16 else "22050"]
        else:
            args += ["-c:a", "aac", "-movflags", "+faststart", "-f", "ipod"]
            if kbps <= 24:
                args += ["-ar", "22050"]
        run_ffmpeg(args + [str(dst)], duration, progress)
        size = dst.stat().st_size
        if size <= limit:
            length = probe(dst).duration
            if abs(length - duration) > max(1.0, duration * 0.02):
                dst.unlink(missing_ok=True)
                raise ShrinkError(
                    f"Something went wrong shrinking '{src.name}': the result is {length:.0f} seconds long "
                    f"and the original is {duration:.0f}. Nothing was saved.",
                    tip="Please report this.",
                )
            if info.audio_layout not in ("", "mono", "stereo"):
                notes.append(f"Surround sound ({info.audio_layout}) was mixed down to {'mono' if mono else 'stereo'}.")
            elif mono and info.audio_channels > 1:
                notes.append("To fit, the sound became mono.")
            if kbps <= 32:
                better = " MP3 copes badly this low: add --to m4a for clearer sound at the same size." if fmt == "mp3" else ""
                notes.append(
                    f"Heads up: at {kbps} kbps this will sound thin, like a phone call. "
                    f"A larger size, or a shorter recording, will sound better.{better}"
                )
            return notes

    dst.unlink(missing_ok=True)
    raise ShrinkError(
        f"I couldn't get this recording under {human(limit)} (closest was {human(size)}).",
        tip="Try a bigger size, or add --to m4a." if fmt == "mp3" else "Try a bigger size.",
    )
