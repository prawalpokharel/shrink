"""Shrinking a video to a target size.

The bitrate comes from simple arithmetic: target size divided by duration.
If that bitrate is too thin for the picture, the picture is stepped down
(1080p, 720p, 480p and so on, then the frame rate) until each pixel gets
enough bits to look decent.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, List, Optional

from . import ShrinkError
from .ffmpeg import FFmpegFailed, MediaInfo, hardware_encoder, probe, run_ffmpeg, source_args, tonemap_exe
from .sizes import human, human_up

# Short-side sizes to step through, largest first.
LADDER = [2160, 1440, 1080, 720, 540, 480, 360, 240, 180]
# Bits per pixel per frame below which H.264 starts to look blocky.
MIN_BPP = 0.04
# Above this, the picture has bits to spare and a hardware encoder is fine.
HARDWARE_BPP = 0.09
MIN_VIDEO_KBPS = 20
# Aim a little under the limit to leave room for container overhead.
SAFETY = 0.97
MAX_ATTEMPTS = 4
# A hardware encode that fills less of the budget than this gets a corrected second go.
HARDWARE_MIN_FILL = 0.92


@dataclass
class VideoPlan:
    short_side: int  # 0 means keep the source size
    fps: float  # 0 means keep the source frame rate
    video_kbps: int
    audio_kbps: int  # 0 means no audio track
    audio_channels: int
    bpp: float

    def describe(self, info: MediaInfo) -> str:
        side = self.short_side or min(info.width, info.height)
        fps = self.fps or info.fps
        return f"{side}p, {fps:g} fps, {self.video_kbps} kbps video"


def _audio_budget(total_kbps: float, info: MediaInfo) -> (int, int):
    if not info.has_audio:
        return 0, 0
    share = total_kbps * 0.15
    kbps = 16
    for step in (128, 96, 64, 48, 32, 24):
        if step <= share:
            kbps = step
            break
    if info.audio_kbps:
        kbps = min(kbps, max(16, int(info.audio_kbps)))
    channels = info.audio_channels if kbps >= 64 else 1
    return kbps, channels


def _scaled_pixels(info: MediaInfo, short_side: int) -> float:
    source_short = min(info.width, info.height)
    ratio = short_side / source_short
    return info.width * ratio * info.height * ratio


def plan_video(info: MediaInfo, target_bytes: int, max_side: Optional[int] = None) -> VideoPlan:
    """Choose resolution, frame rate and bitrates for a target size.

    max_side caps the short side, for when a first try came out too big.
    """
    duration = max(info.duration, 0.1)
    total_kbps = target_bytes * 8 / duration / 1000 * SAFETY
    audio_kbps, channels = _audio_budget(total_kbps, info)

    source_short = min(info.width, info.height)
    source_fps = info.fps

    def video_kbps_at(fps: float, audio: int) -> float:
        # MP4 keeps a small index entry per video frame and per audio packet.
        overhead = (fps * 16 + (47 * 8 if audio else 0)) * 8 / 1000
        return total_kbps - audio - overhead

    if video_kbps_at(min(source_fps, 12), audio_kbps) < MIN_VIDEO_KBPS and audio_kbps > 16:
        audio_kbps, channels = 16, 1
    if video_kbps_at(min(source_fps, 12), audio_kbps) < MIN_VIDEO_KBPS:
        # The exact size at which the checks above start to pass, so asking for it works.
        overhead = total_kbps - audio_kbps - video_kbps_at(min(source_fps, 12), audio_kbps)
        needed = (MIN_VIDEO_KBPS + audio_kbps + overhead) * 1000 / 8 * duration / SAFETY
        raise ShrinkError(
            f"This video is too long to fit in {human(target_bytes)}.",
            tip=f"The smallest I can make it is about {human_up(needed)}. Try a bigger size, or trim the video first.",
        )

    sides = [source_short] + [s for s in LADDER if s < source_short]
    if max_side:
        sides = [s for s in sides if s <= max_side] or [sides[-1]]
    # Slow-motion and gaming clips (120, 240 fps) come down to about 60 first:
    # that is as smooth as nearly every screen can show.
    top = source_fps / round(source_fps / 60) if source_fps > 61 else source_fps
    rates = [top]
    if top > 31:
        rates.append(top / 2 if top / 2 >= 24 else 30.0)

    def make(side: int, fps: float) -> VideoPlan:
        kbps = video_kbps_at(fps, audio_kbps)
        bpp = kbps * 1000 / (_scaled_pixels(info, side) * fps)
        return VideoPlan(
            short_side=0 if side == source_short else side,
            fps=0 if fps == source_fps else fps,
            video_kbps=max(int(kbps), 1),
            audio_kbps=audio_kbps,
            audio_channels=channels,
            bpp=bpp,
        )

    for side in sides:
        for fps in rates:
            plan = make(side, fps)
            if plan.bpp >= MIN_BPP:
                return plan

    # Nothing on the ladder is comfortable. Take the smallest picture and
    # lower the frame rate until it is, or accept the lowest setting.
    smallest = sides[-1]
    plan = make(smallest, rates[-1])
    for fps in (24.0, 20.0, 15.0, 12.0):
        if fps < rates[-1]:
            plan = make(smallest, fps)
            if plan.bpp >= MIN_BPP:
                break
    if plan.video_kbps < MIN_VIDEO_KBPS:
        raise ShrinkError(
            f"This video is too long to fit in {human(target_bytes)}.",
            tip="Try a bigger size, or trim the video first.",
        )
    return plan


# HDR (the default on recent phones) to normal colours. Without this the
# smaller copy looks washed out in apps that don't understand HDR.
TONEMAP = (
    "zscale=tin={trc}:pin=bt2020:min=bt2020nc:t=linear:npl=100:p=bt709,format=gbrpf32le,"
    "tonemap=tonemap=hable:desat=0,zscale=t=bt709:m=bt709:r=tv"
)
TRANSFER = {"hlg": "arib-std-b67", "pq": "smpte2084"}
SDR_TAGS = ["-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709"]


def _filters(plan: VideoPlan, hdr: str = "") -> str:
    chain = []
    if plan.fps:
        chain.append(f"fps={plan.fps:g}")
    if plan.short_side:
        side = plan.short_side - plan.short_side % 2
        chain.append(f"scale=w='if(gt(iw,ih),-2,{side})':h='if(gt(iw,ih),{side},-2)'")
    else:
        chain.append("scale=trunc(iw/2)*2:trunc(ih/2)*2")
    if hdr:
        chain.append(TONEMAP.format(trc=TRANSFER[hdr]))
    chain.append("format=yuv420p")
    return ",".join(chain)


def _audio_args(plan: VideoPlan) -> List[str]:
    if not plan.audio_kbps:
        return ["-an"]
    args = ["-map", "0:a:0?", "-c:a", "aac", "-b:a", f"{plan.audio_kbps}k", "-ac", str(plan.audio_channels)]
    if plan.audio_kbps <= 24:
        args += ["-ar", "22050"]
    return args


# What to do with details stored in the file: "date" keeps only the recording
# date (the default), "keep" copies everything, "none" copies nothing.
_details = "date"


def _detail_args(info: MediaInfo) -> List[str]:
    if _details == "keep":
        return ["-map_metadata", "0", "-movflags", "+faststart+use_metadata_tags"]
    args = ["-map_metadata", "-1", "-map_chapters", "-1", "-movflags", "+faststart"]
    if _details == "date" and info.creation_time:
        args += ["-metadata", f"creation_time={info.creation_time}"]
    return args


def _common(src: Path, plan: VideoPlan, hdr: str = "") -> List[str]:
    args = source_args(src) + ["-map", "0:v:0", "-sn", "-dn", "-vf", _filters(plan, hdr)]
    return args + SDR_TAGS if hdr else args


def _encode_x264(src: Path, dst: Path, plan: VideoPlan, info: MediaInfo, progress, exe: Optional[str] = None) -> None:
    tonemap = info.hdr if exe is not None else ""
    # The pass log sits beside the output, inside shrink's private work folder.
    log = str(dst.with_name("pass"))
    rate = ["-c:v", "libx264", "-preset", "medium", "-b:v", f"{plan.video_kbps}k", "-passlogfile", log]
    run_ffmpeg(
        _common(src, plan, tonemap) + rate + ["-pass", "1", "-an", "-f", "null", os.devnull],
        info.duration,
        lambda f: progress(f * 0.45),
        exe,
    )
    run_ffmpeg(
        _common(src, plan, tonemap) + rate + ["-pass", "2"] + _audio_args(plan)
        + _detail_args(info) + ["-f", "mp4", str(dst)],
        info.duration,
        lambda f: progress(0.45 + f * 0.55),
        exe,
    )


def _encode_hardware(
    encoder: str, src: Path, dst: Path, plan: VideoPlan, info: MediaInfo, progress, factor: float = 0.95
) -> None:
    kbps = max(int(plan.video_kbps * factor), 1)
    rate = ["-c:v", encoder, "-b:v", f"{kbps}k", "-maxrate", f"{int(kbps * 1.5)}k", "-bufsize", f"{kbps * 2}k"]
    if encoder == "h264_videotoolbox":
        rate += ["-allow_sw", "1"]
    run_ffmpeg(
        _common(src, plan) + rate + _audio_args(plan) + _detail_args(info) + ["-f", "mp4", str(dst)],
        info.duration,
        progress,
    )


def _tune_hardware(encoder, src: Path, dst: Path, limit: int, plan: VideoPlan, info: MediaInfo, progress, status) -> None:
    """Hardware encoders miss their bitrate by a fair margin. If the first
    go is over the limit or leaves quality on the table, go once more with
    the bitrate corrected by how far off it was, and keep the better file."""
    size = dst.stat().st_size
    if limit * HARDWARE_MIN_FILL <= size <= limit:
        return
    audio_bytes = plan.audio_kbps * 1000 / 8 * info.duration
    video_bytes = max(size - audio_bytes, size * 0.2)
    factor = 0.95 * (limit * SAFETY - audio_bytes) / video_bytes
    factor = max(0.4, min(1.6, factor))
    second = dst.with_name(dst.name + ".2")
    status(plan.describe(info) + " (fine-tuning)")
    try:
        _encode_hardware(encoder, src, second, plan, info, progress, factor)
        tuned = second.stat().st_size
        if tuned <= limit and (size > limit or tuned > size):
            os.replace(second, dst)
    finally:
        second.unlink(missing_ok=True)


def _check_result(src: Path, dst: Path, info: MediaInfo) -> None:
    """Refuse to hand back a video with the wrong shape or length."""
    result = probe(dst)
    problem = ""
    if not result.has_video or not result.width or not result.height:
        problem = "it has no picture"
    else:
        before, after = info.width / info.height, result.width / result.height
        if min(abs(after / before - 1), abs(after * before - 1)) > 0.03:
            problem = f"its shape is {result.width}×{result.height}, which doesn't match the original"
        elif abs(result.duration - info.duration) > max(1.0, info.duration * 0.02):
            problem = f"it is {result.duration:.0f} seconds long and the original is {info.duration:.0f}"
    if problem:
        dst.unlink(missing_ok=True)
        raise ShrinkError(
            f"Something went wrong shrinking '{src.name}': {problem}. Nothing was saved.",
            tip="Please report this, with SHRINK_DEBUG=1 output if you can.",
        )


def _quality_notes(info: MediaInfo, plan: VideoPlan, limit: int) -> List[str]:
    """Say what was given up to fit, and warn when the result will look rough."""
    source_side = min(info.width, info.height)
    side = plan.short_side or source_side
    fps = plan.fps or info.fps
    changes = []
    if side != source_side:
        changes.append(f"the picture went from {source_side}p to {side}p")
    if plan.fps:
        changes.append(f"the frame rate went from {info.fps:g} to {fps:g} fps")
    thin_sound = bool(plan.audio_kbps) and plan.audio_kbps <= 32
    if plan.audio_kbps and plan.audio_channels == 1 and info.audio_channels > 1:
        changes.append("the sound became mono" + (" at low quality" if thin_sound else ""))
    elif thin_sound:
        changes.append("the sound is low quality")
    if not changes:
        return []
    summary = "To fit, " + ", ".join(changes) + "."
    rough_picture = (side <= 360 < source_side) or side * 2.5 < source_side or (fps < 24 <= info.fps)
    if not rough_picture and not thin_sound:
        return [summary]
    better = max(480, next((s for s in reversed(LADDER) if s * 2 >= source_side), source_side))
    better = min(better, source_side)
    bits = MIN_BPP * _scaled_pixels(info, better) * min(info.fps, 30) + (64_000 if info.has_audio else 0)
    needed = bits * info.duration / 8 / SAFETY
    if rough_picture and better > side and needed > limit:
        return [
            f"Heads up: {summary} It will look rough at this size. About {human(needed)} would keep it "
            f"at {better}p, or trim the clip to a shorter moment."
        ]
    what = "look rough" if rough_picture else "sound thin, like a phone call"
    return [f"Heads up: {summary} It will {what} at this size. A larger size, or a shorter clip, will be better."]


def _pick_hardware(plan: VideoPlan) -> Optional[str]:
    choice = os.environ.get("SHRINK_ENCODER", "auto").lower()
    if choice in ("x264", "software", "cpu"):
        return None
    encoder = hardware_encoder()
    if encoder is None:
        return None
    if choice in ("hw", "hardware", "gpu"):
        return encoder
    return encoder if plan.bpp >= HARDWARE_BPP else None


def shrink_video(
    src: Path,
    dst: Path,
    limit: int,
    info: MediaInfo,
    progress: Callable[[float], None],
    status: Callable[[str], None],
    details: str = "date",
) -> List[str]:
    """Write dst as H.264/AAC MP4 no larger than limit bytes. Returns notes for the user.

    dst must be inside a folder shrink created for this run.
    """
    global _details
    _details = details
    notes: List[str] = []
    if info.audio_streams > 1:
        notes.append("This video has more than one audio track. Only the first is kept.")
    if info.subtitle_streams:
        notes.append("Subtitle tracks are not copied to the smaller video.")
    if info.data_streams:
        notes.append("Extra data tracks, such as a GPS log from an action camera or drone, are not copied.")
    if info.hdr:
        notes.append("HDR was converted to standard colour so it looks right everywhere.")
    if info.audio_layout not in ("", "mono", "stereo"):
        notes.append(f"Surround sound ({info.audio_layout}) was mixed down to stereo or mono.")
    if details != "keep" and info.has_location:
        kept = "The recording date was kept. " if details == "date" and info.creation_time else ""
        notes.append(f"The location stored in this video was left out of the copy. {kept}Add --keep-details to keep everything.")
    target = float(limit)
    max_side: Optional[int] = None
    # HDR sources go through the software encoder on an ffmpeg that can tone-map.
    hdr_exe = tonemap_exe() if info.hdr else None
    use_hardware = hdr_exe is None
    last_size = 0
    for attempt in range(1, MAX_ATTEMPTS + 1):
        plan = plan_video(info, int(target), max_side)
        encoder = _pick_hardware(plan) if use_hardware else None
        note = "" if attempt == 1 else f" (try {attempt})"
        status(plan.describe(info) + (", HDR to standard colour" if hdr_exe else "") + note)
        if hdr_exe:
            _encode_x264(src, dst, plan, info, progress, hdr_exe)
        elif encoder:
            try:
                _encode_hardware(encoder, src, dst, plan, info, progress)
                _tune_hardware(encoder, src, dst, limit, plan, info, progress, status)
            except FFmpegFailed:
                use_hardware = False
                _encode_x264(src, dst, plan, info, progress)
        else:
            _encode_x264(src, dst, plan, info, progress)

        last_size = dst.stat().st_size
        if last_size <= limit:
            _check_result(src, dst, info)
            return notes + _quality_notes(info, plan, limit)
        # Over the limit. Go again on the precise encoder.
        was_hardware = encoder is not None and use_hardware
        use_hardware = False
        if last_size > limit * 1.25 and not was_hardware:
            # Far over: the encoder can't squeeze this picture any harder at
            # this size, so make the picture smaller and keep the bitrate.
            current = plan.short_side or min(info.width, info.height)
            smaller = [s for s in LADDER if s < current]
            if smaller:
                max_side = smaller[0]
                continue
        target = target * (limit / last_size) * 0.96

    dst.unlink(missing_ok=True)
    raise ShrinkError(
        f"I couldn't get this video under {human(limit)} (closest was {human(last_size)}).",
        tip="Try a bigger size, or trim the video first.",
    )
