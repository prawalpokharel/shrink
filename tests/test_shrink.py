"""End-to-end tests: run the real command on synthetic files."""

import hashlib

import pytest
from PIL import Image

from shrinkto.cli import main
from shrinkto.ffmpeg import hardware_encoder, playable, probe
from shrinkto.pdf import ghostscript_exe


def _digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _newest(src, pattern):
    return max(src.parent.glob(pattern), key=lambda p: p.stat().st_mtime_ns)


@pytest.mark.parametrize("encoder", ["x264", "auto"])
@pytest.mark.parametrize("target,limit", [("2mb", 2_000_000), ("400kb", 400_000)])
def test_video_hits_target(video, monkeypatch, encoder, target, limit):
    monkeypatch.setenv("SHRINK_ENCODER", encoder)
    before = _digest(video)
    assert video.stat().st_size > limit
    assert main([str(video), target]) == 0
    out = _newest(video, "my clip.small*.mp4")
    assert 0 < out.stat().st_size <= limit
    assert playable(out)
    info = probe(out)
    assert info.has_video and info.has_audio
    assert abs(info.duration - 6) < 0.5
    assert _digest(video) == before, "the original must never change"


def test_video_uses_most_of_the_budget(video, monkeypatch):
    monkeypatch.setenv("SHRINK_ENCODER", "x264")
    assert main([str(video), "1500kb"]) == 0
    out = _newest(video, "my clip.small*.mp4")
    assert 1_500_000 * 0.8 <= out.stat().st_size <= 1_500_000


def test_video_with_hardware_encoder(video, monkeypatch):
    if hardware_encoder() is None:
        pytest.skip("no hardware H.264 encoder on this machine")
    monkeypatch.setenv("SHRINK_ENCODER", "hw")
    assert main([str(video), "3mb"]) == 0
    out = _newest(video, "my clip.small*.mp4")
    assert out.stat().st_size <= 3_000_000 and playable(out)


def test_silent_60fps_video(silent_video, monkeypatch):
    monkeypatch.setenv("SHRINK_ENCODER", "x264")
    assert main([str(silent_video), "300kb"]) == 0
    out = _newest(silent_video, "silent.small*.mp4")
    assert out.stat().st_size <= 300_000 and playable(out)
    assert not probe(out).has_audio


def test_impossible_video_target_fails_politely(video, capsys):
    assert main([str(video), "5kb"]) == 1
    assert "too long" in capsys.readouterr().out
    assert not list(video.parent.glob(".*.part"))


def test_preset_and_already_small(video, capsys):
    assert main([str(video), "--for", "telegram"]) == 0
    assert "Nothing to do" in capsys.readouterr().out


@pytest.mark.parametrize("target,limit", [("500kb", 500_000), ("60kb", 60_000)])
def test_png_stays_png(png, target, limit):
    assert main([str(png), target]) == 0
    out = _newest(png, "photo.small*.png")
    assert out.stat().st_size <= limit
    with Image.open(out) as picture:
        picture.load()
        assert picture.format == "PNG"


def test_transparent_png_keeps_transparency(transparent_png):
    assert main([str(transparent_png), "200kb"]) == 0
    out = _newest(transparent_png, "sticker.small*.png")
    assert out.stat().st_size <= 200_000
    with Image.open(out) as picture:
        assert picture.convert("RGBA").getextrema()[3][0] < 255


def test_jpg_quality_search_keeps_full_size_when_possible(jpg):
    assert main([str(jpg), "1200kb"]) == 0
    out = _newest(jpg, "holiday pic.small*.jpg")
    assert 1_200_000 * 0.7 <= out.stat().st_size <= 1_200_000
    with Image.open(out) as picture:
        assert picture.size == (2400, 1800)


def test_tiny_jpg_target_scales_down(jpg):
    assert main([str(jpg), "30kb"]) == 0
    out = _newest(jpg, "holiday pic.small*.jpg")
    assert out.stat().st_size <= 30_000
    with Image.open(out) as picture:
        assert picture.width < 2400


def test_image_format_change(png):
    assert main([str(png), "150kb", "--to", "webp"]) == 0
    out = _newest(png, "photo.small*.webp")
    assert out.stat().st_size <= 150_000
    with Image.open(out) as picture:
        assert picture.format == "WEBP"


@pytest.mark.parametrize("extra,ext", [([], "m4a"), (["--to", "mp3"], "mp3")])
def test_audio_hits_target(audio, extra, ext):
    assert main([str(audio), "300kb", *extra]) == 0
    out = _newest(audio, f"voice memo.small*.{ext}")
    assert out.stat().st_size <= 300_000
    assert playable(out)
    assert abs(probe(out).duration - 20) < 0.5


def test_several_files_and_a_missing_one(video, png, capsys):
    assert main([str(video), str(png), "nope.mov", "1mb"]) == 1
    text = capsys.readouterr().out
    assert "can't find" in text and "2 files" in text


def test_no_target_is_explained(video, capsys):
    assert main([str(video)]) == 1
    assert "how small" in capsys.readouterr().out


def test_pdf(pdf, capsys):
    if ghostscript_exe() is None:
        assert main([str(pdf), "100kb"]) == 1
        assert "Ghostscript" in capsys.readouterr().out
        return
    limit = pdf.stat().st_size // 3
    assert main([str(pdf), f"{limit // 1000}kb"]) == 0
    out = _newest(pdf, "scan.small*.pdf")
    assert out.stat().st_size <= limit
    assert out.read_bytes().startswith(b"%PDF")


def test_hdr_video_becomes_standard_colour(media, monkeypatch):
    """A synthetic 10-bit HLG HEVC clip, like recent phones record."""
    import subprocess

    from shrinkto.ffmpeg import has_encoder, tonemap_exe

    exe = tonemap_exe()
    if exe is None or not has_encoder("libx265"):
        pytest.skip("this ffmpeg can't make or tone-map HDR video")
    src = media / "hdr phone.mov"
    subprocess.run(
        [
            exe, "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "smptehdbars=s=1280x720:r=30:d=3",
            "-vf", "noise=alls=14:allf=t,zscale=pin=bt709:tin=bt709:min=bt709:rin=tv:"
            "p=bt2020:t=arib-std-b67:m=bt2020nc:r=tv,format=yuv420p10le",
            "-c:v", "libx265", "-preset", "ultrafast", "-crf", "14", "-tag:v", "hvc1",
            "-color_primaries", "bt2020", "-color_trc", "arib-std-b67", "-colorspace", "bt2020nc",
            "-x265-params", "colorprim=bt2020:transfer=arib-std-b67:colormatrix=bt2020nc:log-level=error",
            str(src),
        ],
        check=True,
    )
    assert probe(src).hdr == "hlg"
    limit = src.stat().st_size // 3
    assert main([str(src), f"{limit // 1000}kb"]) == 0
    out = _newest(src, "hdr phone.small*.mp4")
    assert out.stat().st_size <= limit and playable(out)
    assert probe(out).hdr == ""
    described = subprocess.run([exe, "-hide_banner", "-i", str(out)], capture_output=True, text=True).stderr
    assert "yuv420p(tv, bt709" in described

    # The red bar must come out red, not the washed-out brown of unconverted HDR.
    frame = media / "hdr frame.png"
    subprocess.run(
        [exe, "-hide_banner", "-loglevel", "error", "-y", "-ss", "1", "-i", str(out), "-frames:v", "1", str(frame)],
        check=True,
    )
    with Image.open(frame) as picture:
        red, green, blue = picture.convert("RGB").getpixel((int(1280 * 0.76), 200))
    assert red > 90 and red > 2.5 * green and red > 2.5 * blue


def test_heic_photo(media, png):
    """HEIC is what iPhones save. Made here with macOS's own converter."""
    import shutil
    import subprocess

    if shutil.which("sips") is None:
        pytest.skip("no HEIC writer on this system")
    src = media / "IMG 0001.HEIC"
    made = subprocess.run(["sips", "-s", "format", "heic", str(png), "--out", str(src)], capture_output=True)
    if made.returncode != 0 or not src.exists():
        pytest.skip("this system can't write HEIC")
    assert main([str(src), "40kb"]) == 0
    out = _newest(src, "IMG 0001.small*.jpg")
    assert out.stat().st_size <= 40_000
    with Image.open(out) as picture:
        assert picture.format == "JPEG"
        assert abs(picture.width / picture.height - 1600 / 1200) < 0.01


# ---- damaged, cropped and awkward inputs ----

def test_heic_reads_its_full_size(media, png):
    import shutil
    import subprocess

    from shrinkto.image import declared_size

    if shutil.which("sips") is None:
        pytest.skip("no HEIC writer on this system")
    src = media / "grid.heic"
    subprocess.run(["sips", "-s", "format", "heic", str(png), "--out", str(src)], capture_output=True)
    if not src.exists():
        pytest.skip("this system can't write HEIC")
    assert declared_size(src) == (1600, 1200)
    assert declared_size(png) is None
    assert main([str(src), "80kb"]) == 0
    with Image.open(_newest(src, "grid.small*.jpg")) as picture:
        assert abs(picture.width / picture.height - 1600 / 1200) < 0.01
        assert picture.width > 512  # more than a single tile


def test_a_single_tile_is_refused_not_saved(media, png, monkeypatch, capsys):
    """Old ffmpeg builds decode one 512x512 tile of a HEIC. That must fail loudly."""
    import shrinkto.image as image_mod

    src = media / "tiled.heic"
    # Minimal header that declares a 4000x3000 picture.
    src.write_bytes(b"\x00\x00\x00\x18ftypheic" + b"\x00" * 12 + b"\x00\x00\x00\x14ispe" + b"\x00" * 4
                    + (4000).to_bytes(4, "big") + (3000).to_bytes(4, "big") + b"\x00" * 5000)
    monkeypatch.setattr(image_mod, "_decode_with", lambda tool, s, d: Image.new("RGB", (512, 512)))
    assert main([str(src), "1kb"]) == 1
    text = capsys.readouterr().out
    assert "cropped" in text and "4000×3000" in text
    assert not list(media.glob("tiled.small*"))


def test_wrong_shape_output_is_refused(png, monkeypatch, capsys):
    import shrinkto.image as image_mod

    monkeypatch.setattr(image_mod, "_resized", lambda image, scale: image.resize((300, 300)))
    monkeypatch.setattr(image_mod, "QUALITY_MAX", 41)
    assert main([str(png), "20kb", "--to", "jpg"]) == 1
    assert "doesn't match" in capsys.readouterr().out.replace("\n", " ")
    assert not list(png.parent.glob("photo.small*.jpg"))


def test_png_uses_most_of_the_budget_and_explains(transparent_png, capsys):
    assert main([str(transparent_png), "500kb"]) == 0
    out = _newest(transparent_png, "sticker.small*.png")
    assert 500_000 * 0.85 <= out.stat().st_size <= 500_000
    assert "--to jpg" in capsys.readouterr().out.replace("\n", " ")


def test_hardware_encoder_fills_the_budget(video, monkeypatch):
    if hardware_encoder() is None:
        pytest.skip("no hardware H.264 encoder on this machine")
    monkeypatch.setenv("SHRINK_ENCODER", "hw")
    assert main([str(video), "4mb"]) == 0
    out = _newest(video, "my clip.small*.mp4")
    assert 4_000_000 * 0.9 <= out.stat().st_size <= 4_000_000


def test_notes_for_dropped_tracks_and_gif(media, video, capsys):
    import subprocess

    from shrinkto.ffmpeg import ffmpeg_exe

    multi = media / "two tracks.mkv"
    subs = media / "subs.srt"
    subs.write_text("1\n00:00:00,000 --> 00:00:02,000\nhello\n")
    subprocess.run(
        [ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-y", "-i", str(video), "-i", str(subs),
         "-map", "0:v", "-map", "0:a", "-map", "0:a", "-map", "1:0", "-c:v", "copy", "-c:a", "copy", "-c:s", "srt",
         str(multi)],
        check=True,
    )
    assert main([str(multi), "1mb"]) == 0
    text = capsys.readouterr().out.replace("\n", " ")
    assert "Only the first" in text and "Subtitle" in text

    gif = media / "anim.gif"
    subprocess.run(
        [ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
         "-i", "testsrc2=s=480x270:r=15:d=3", str(gif)],
        check=True,
    )
    assert main([str(gif), f"{gif.stat().st_size // 4000}kb"]) == 0
    assert "MP4" in capsys.readouterr().out
    assert playable(_newest(gif, "anim.small*.mp4"))


def test_note_when_photo_details_are_removed(media, capsys):
    src = media / "with gps.jpg"
    picture = Image.effect_noise((1200, 900), 60).convert("RGB")
    exif = Image.Exif()
    exif[0x010F] = "TestCam"
    exif[0x0132] = "2024:01:02 03:04:05"
    exif.get_ifd(0x8769)[0x9003] = "2024:01:02 03:04:05"
    exif.get_ifd(0x8825)[1] = "N"
    exif.get_ifd(0x8825)[2] = (37.0, 20.0, 0.0)
    picture.save(src, quality=95, exif=exif)

    assert main([str(src), "60kb"]) == 0
    assert "location" in capsys.readouterr().out.replace("\n", " ")
    with Image.open(_newest(src, "with gps.small*.jpg")) as out:
        kept = out.getexif()
        assert not kept.get_ifd(0x8825) and 0x010F not in kept
        assert kept[0x0132] == "2024:01:02 03:04:05"
        assert kept.get_ifd(0x8769)[0x9003] == "2024:01:02 03:04:05"

    assert main([str(src), "60kb", "--keep-details"]) == 0
    assert "location" not in capsys.readouterr().out
    with Image.open(_newest(src, "with gps.small*.jpg")) as out:
        assert out.getexif().get_ifd(0x8825) and out.getexif()[0x010F] == "TestCam"

    assert main([str(src), "60kb", "--no-details"]) == 0
    with Image.open(_newest(src, "with gps.small*.jpg")) as out:
        assert not len(out.getexif())


def test_file_name_starting_with_a_dash(media, png, monkeypatch, capsys):
    import shutil

    shutil.copy(png, media / "-dash.png")
    monkeypatch.chdir(media)
    assert main(["-dash.png", "300kb"]) == 0
    assert (media / "-dash.small.png").exists()
    assert main(["--bogus", "300kb"]) == 2
    text = capsys.readouterr().out
    assert "usage:" not in text and "didn't understand" in text


def test_size_without_a_unit_gets_a_suggestion(png, capsys):
    assert main([str(png), "25"]) == 1
    text = capsys.readouterr().out.replace("\n", " ")
    assert "25mb" in text and "can't find" not in text


def test_batch_skips_its_own_outputs_and_counts_failures(tmp_path, png, capsys):
    import shutil

    shutil.copy(png, tmp_path / "a.png")
    (tmp_path / "broken.png").write_bytes(b"not a picture at all" * 20000)
    pattern = str(tmp_path / "*.png")
    assert main([pattern, "200kb"]) == 1
    assert "1 of 2 files could not be shrunk" in capsys.readouterr().out
    assert (tmp_path / "a.small.png").exists()
    assert main([pattern, "200kb"]) == 1
    text = capsys.readouterr().out
    assert "skipped a.small.png" in text
    assert not (tmp_path / "a.small.small.png").exists()


def test_read_only_folder_is_explained(tmp_path, png, capsys):
    import os
    import shutil

    folder = tmp_path / "locked"
    folder.mkdir()
    shutil.copy(png, folder / "p.png")
    folder.chmod(0o555)
    try:
        if os.access(folder, os.W_OK):
            pytest.skip("running as a user who can write anywhere")
        assert main([str(folder / "p.png"), "200kb"]) == 1
        text = capsys.readouterr().out.replace("\n", " ")
        assert "not allowed to save" in text and "Desktop" in text
    finally:
        folder.chmod(0o755)


@pytest.mark.parametrize("signal_name", ["SIGTERM", "SIGHUP"])
def test_killing_shrink_cleans_up(tmp_path, video, signal_name):
    """Closing the terminal must not leave part files, temp folders or a running ffmpeg."""
    import os
    import shutil
    import signal
    import subprocess
    import sys
    import time

    if not hasattr(signal, signal_name) or os.name != "posix":
        pytest.skip("POSIX signals only")
    work = tmp_path / "work"
    scratch = tmp_path / "scratch"
    work.mkdir()
    scratch.mkdir()
    clip = work / "kill-me-clip.mov"
    shutil.copy(video, clip)
    env = dict(os.environ, SHRINK_ENCODER="x264", TMPDIR=str(scratch))
    process = subprocess.Popen(
        [sys.executable, "-m", "shrinkto", str(clip), "200kb"], env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    deadline = time.time() + 30
    while time.time() < deadline and not list(work.glob(".shrink-work-*/pass*")):
        time.sleep(0.05)
    assert process.poll() is None, "shrink finished before it could be interrupted"
    process.send_signal(getattr(signal, signal_name))
    assert process.wait(timeout=20) == 130
    time.sleep(0.5)
    assert sorted(p.name for p in work.iterdir()) == ["kill-me-clip.mov"]
    assert not list(scratch.glob("shrink-*"))
    running = subprocess.run(["pgrep", "-f", "kill-me-clip.mov"], capture_output=True, text=True).stdout.split()
    assert not running, "ffmpeg is still running"


# ---- hostile files and folders ----

def _make(path, *args):
    import subprocess

    from shrinkto.ffmpeg import ffmpeg_exe

    subprocess.run([ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-y", *args, str(path)], check=True)
    return path


def _tags(path):
    import subprocess

    from shrinkto.ffmpeg import ffmpeg_exe

    return subprocess.run([ffmpeg_exe(), "-hide_banner", "-i", str(path)], capture_output=True, text=True).stderr


@pytest.mark.parametrize("planted", [".v.small.mp4.part", "v.small.mp4", ".shrink-work-x"])
def test_planted_link_cannot_destroy_the_original_video(tmp_path, silent_video, planted, monkeypatch):
    import shutil

    monkeypatch.setenv("SHRINK_ENCODER", "x264")
    src = tmp_path / "v.mp4"
    shutil.copy(silent_video, src)
    before = _digest(src)
    (tmp_path / planted).symlink_to(src)
    assert main([str(src), "300kb"]) == 0
    assert _digest(src) == before
    outputs = [p for p in tmp_path.glob("v.small*.mp4") if not p.is_symlink()]
    assert len(outputs) == 1 and outputs[0].stat().st_size <= 300_000 and playable(outputs[0])
    assert (tmp_path / planted).is_symlink(), "the planted link itself must be left alone"


@pytest.mark.parametrize("planted", [".p.small.jpg.part", "p.small.jpg"])
def test_planted_link_cannot_destroy_other_files(tmp_path, jpg, planted):
    import shutil

    src = tmp_path / "p.jpg"
    shutil.copy(jpg, src)
    victim = tmp_path / "elsewhere" / "diary.txt"
    victim.parent.mkdir()
    victim.write_text("private notes")
    (tmp_path / planted).symlink_to(victim)
    missing = tmp_path / "elsewhere" / "not-there.txt"
    (tmp_path / "p.small-2.jpg").symlink_to(missing)  # a link to nowhere must not get created through
    before = _digest(src)
    assert main([str(src), "100kb"]) == 0
    assert _digest(src) == before
    assert victim.read_text() == "private notes"
    assert not missing.exists()
    with Image.open(tmp_path / ("p.small-3.jpg" if planted == "p.small.jpg" else "p.small.jpg")) as picture:
        assert picture.format == "JPEG"


def test_script_that_points_to_another_video_is_refused(tmp_path, silent_video, capsys):
    import shutil

    (tmp_path / "sub").mkdir()
    private = tmp_path / "sub" / "private.mp4"
    shutil.copy(silent_video, private)
    script = tmp_path / "x.mp4"
    script.write_text("ffconcat version 1.0\nfile 'sub/private.mp4'\n" + "# padding\n" * 40000)
    playlist = tmp_path / "list.m3u8"
    playlist.write_text(f"#EXTM3U\n#EXT-X-TARGETDURATION:10\n#EXTINF:4,\n{private}\n#EXT-X-ENDLIST\n" + "#x\n" * 100000)
    session = tmp_path / "stream.sdp"
    session.write_text("v=0\no=- 0 0 IN IP4 127.0.0.1\ns=x\nc=IN IP4 127.0.0.1\nt=0 0\nm=video 5004 RTP/AVP 96\n"
                       "a=rtpmap:96 H264/90000\n" + "a=x\n" * 100000)
    for hostile in (script, playlist, session):
        assert main([str(hostile), "100kb"]) == 1, hostile.name
        assert not [p for p in tmp_path.iterdir() if ".small" in p.name]
    text = capsys.readouterr().out.replace("\n", " ")
    assert "playlist or script" in text


def test_names_that_look_like_addresses_are_read_as_files(tmp_path, silent_video, monkeypatch):
    import shutil

    monkeypatch.setenv("SHRINK_ENCODER", "x264")
    monkeypatch.chdir(tmp_path)
    (tmp_path / "http:" / "127.0.0.1:9").mkdir(parents=True)
    names = ["concat:a|b.mp4", "pipe:0", "file:evil.mp4", "http:/127.0.0.1:9/x.mp4", "-i.mp4", "100%d done.mp4"]
    for name in names:
        shutil.copy(silent_video, tmp_path / name)
        assert main([name, "300kb"]) == 0, name
    made = [p for p in tmp_path.rglob("*.small*") if p.is_file()]
    assert len(made) == len(names) and all(playable(p) for p in made)


def test_two_runs_on_one_file_both_succeed(tmp_path, silent_video):
    import os
    import shutil
    import subprocess
    import sys

    src = tmp_path / "same.mp4"
    shutil.copy(silent_video, src)
    env = dict(os.environ, SHRINK_ENCODER="x264")
    runs = [
        subprocess.Popen([sys.executable, "-m", "shrinkto", str(src), "300kb"], env=env,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(2)
    ]
    assert [run.wait(timeout=120) for run in runs] == [0, 0]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["same.mp4", "same.small-2.mp4", "same.small.mp4"]
    assert all(playable(tmp_path / n) for n in ("same.small.mp4", "same.small-2.mp4"))


def test_heavy_cut_gets_a_warning(media, monkeypatch, capsys):
    monkeypatch.setenv("SHRINK_ENCODER", "x264")
    src = _make(media / "long hd.mp4", "-f", "lavfi", "-i", "testsrc2=s=1920x1080:r=30:d=12",
                "-f", "lavfi", "-i", "sine=d=12", "-ac", "2", "-c:v", "libx264", "-preset", "ultrafast",
                "-crf", "20", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k")
    assert main([str(src), "150kb"]) == 0
    text = capsys.readouterr().out.replace("\n", " ")
    assert "Heads up" in text and "rough" in text and "1080p to" in text and "mono" in text
    # A gentle cut gets a plain note, not a warning.
    assert main([str(src), "900kb"]) == 0
    text = capsys.readouterr().out.replace("\n", " ")
    assert "Heads up" not in text


@pytest.mark.parametrize("style", ["android", "iphone"])
def test_video_location_is_dropped_and_date_kept(media, silent_video, monkeypatch, capsys, style):
    monkeypatch.setenv("SHRINK_ENCODER", "x264")
    if style == "android":
        src = _make(media / "android.mp4", "-i", str(silent_video), "-c", "copy",
                    "-metadata", "location=+37.3349-122.0090/", "-metadata", "creation_time=2024-01-02T03:04:05Z")
    else:
        src = _make(media / "iphone.mov", "-i", str(silent_video), "-c", "copy", "-movflags", "use_metadata_tags",
                    "-metadata", "com.apple.quicktime.location.ISO6709=+37.3349-122.0090+010.000/",
                    "-metadata", "com.apple.quicktime.make=Apple", "-metadata", "creation_time=2024-01-02T03:04:05Z")
    assert "122.0090" in _tags(src)

    assert main([str(src), "300kb"]) == 0
    assert "location" in capsys.readouterr().out.replace("\n", " ")
    tags = _tags(_newest(src, f"{src.stem}.small*.mp4"))
    assert "122.0090" not in tags and "Apple" not in tags
    assert "2024-01-02T03:04:05" in tags

    assert main([str(src), "300kb", "--keep-details"]) == 0
    tags = _tags(_newest(src, f"{src.stem}.small*.mp4"))
    assert "122.0090" in tags and "2024-01-02T03:04:05" in tags

    assert main([str(src), "300kb", "--no-details"]) == 0
    tags = _tags(_newest(src, f"{src.stem}.small*.mp4"))
    assert "122.0090" not in tags and "2024-01-02" not in tags


def test_sigkill_leaves_nothing_behind(tmp_path, video):
    """Even a hard kill must not leave a work folder or a running ffmpeg."""
    import os
    import shutil
    import signal
    import subprocess
    import sys
    import time

    if os.name != "posix":
        pytest.skip("POSIX only")
    clip = tmp_path / "hard-kill-clip.mov"
    shutil.copy(video, clip)
    process = subprocess.Popen(
        [sys.executable, "-m", "shrinkto", str(clip), "200kb"], env=dict(os.environ, SHRINK_ENCODER="x264"),
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    deadline = time.time() + 30
    while time.time() < deadline and not list(tmp_path.glob(".shrink-work-*/pass*")):
        time.sleep(0.05)
    assert process.poll() is None
    process.send_signal(signal.SIGKILL)
    process.wait(timeout=10)
    deadline = time.time() + 15
    while time.time() < deadline and len(list(tmp_path.iterdir())) > 1:
        time.sleep(0.1)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["hard-kill-clip.mov"]
    # A killed process can stay listed for a moment while the system tears it down.
    deadline = time.time() + 5
    running = ["?"]
    while running and time.time() < deadline:
        running = subprocess.run(["pgrep", "-f", "hard-kill-clip.mov"], capture_output=True, text=True).stdout.split()
        time.sleep(0.1)
    assert not running, "ffmpeg is still running"


def test_old_leftovers_are_cleared_on_the_next_run(tmp_path, png):
    import os
    import shutil
    import time

    src = tmp_path / "pic.png"
    shutil.copy(png, src)
    old = tmp_path / ".shrink-work-old"
    fresh = tmp_path / ".shrink-work-fresh"
    elsewhere = tmp_path / "keep"
    for folder in (old, fresh, elsewhere):
        folder.mkdir()
        (folder / "file").write_text("x")
    linked = tmp_path / ".shrink-work-link"
    linked.symlink_to(elsewhere, target_is_directory=True)
    two_days_ago = time.time() - 2 * 24 * 3600
    os.utime(old, (two_days_ago, two_days_ago))
    os.utime(elsewhere, (two_days_ago, two_days_ago))
    assert main([str(src), "300kb"]) == 0
    assert not old.exists()
    assert (fresh / "file").exists(), "another run may still be using a recent folder"
    assert (elsewhere / "file").exists() and linked.is_symlink(), "never follow a link when cleaning"


def test_animated_webp_says_only_one_frame(media, capsys):
    src = media / "anim.webp"
    frames = [Image.effect_noise((600, 400), 80).convert("RGB") for _ in range(4)]
    frames[0].save(src, save_all=True, append_images=frames[1:], duration=100, quality=95)
    assert main([str(src), f"{src.stat().st_size // 8000}kb"]) == 0
    assert "first frame" in capsys.readouterr().out.replace("\n", " ")


def test_surround_sound_note(media, capsys):
    src = _make(media / "surround.wav", "-f", "lavfi", "-i", "anoisesrc=d=6:c=pink", "-ac", "6", "-ar", "48000")
    assert probe(src).audio_layout.startswith("5.1")
    assert main([str(src), "100kb"]) == 0
    assert "Surround sound" in capsys.readouterr().out.replace("\n", " ")


def test_very_high_frame_rate_is_capped_and_mentioned(media, monkeypatch, capsys):
    monkeypatch.setenv("SHRINK_ENCODER", "x264")
    src = _make(media / "slowmo.mp4", "-f", "lavfi", "-i", "testsrc2=s=640x360:r=240:d=2",
                "-c:v", "libx264", "-preset", "ultrafast", "-crf", "12", "-pix_fmt", "yuv420p")
    assert main([str(src), f"{src.stat().st_size // 2000}kb"]) == 0
    out = _newest(src, "slowmo.small*.mp4")
    assert probe(out).fps <= 60
    assert "frame rate went from 240" in capsys.readouterr().out.replace("\n", " ")


def test_link_to_a_file_in_a_read_only_folder_works(tmp_path, png):
    import os
    import shutil

    locked = tmp_path / "locked"
    locked.mkdir()
    shutil.copy(png, locked / "real.png")
    locked.chmod(0o555)
    try:
        if os.access(locked, os.W_OK):
            pytest.skip("running as a user who can write anywhere")
        link = tmp_path / "link.png"
        link.symlink_to(locked / "real.png")
        assert main([str(link), "300kb"]) == 0
        assert (tmp_path / "link.small.png").is_file()
        assert sorted(p.name for p in locked.iterdir()) == ["real.png"]
    finally:
        locked.chmod(0o755)


@pytest.mark.parametrize("name", ["junk.mp4", "junk.jpg", "junk.mp3", "junk.pdf"])
def test_tiny_junk_file_is_not_called_fine(tmp_path, name, capsys):
    junk = tmp_path / name
    junk.write_bytes(b"hello")
    assert main([str(junk), "1mb"]) == 1
    assert "Nothing to do" not in capsys.readouterr().out


def test_pdf_with_awkward_names_and_page_check(tmp_path, pdf, monkeypatch, capsys):
    import shutil

    from shrinkto.pdf import _page_count

    gs = ghostscript_exe()
    if gs is None:
        pytest.skip("Ghostscript is not installed")
    assert _page_count(gs, str(pdf)) == 3
    monkeypatch.chdir(tmp_path)
    limit = pdf.stat().st_size // 3
    for name in ["-x.pdf", "@x.pdf", "%d page.pdf"]:
        shutil.copy(pdf, tmp_path / name)
        assert main([name, f"{limit // 1000}kb"]) == 0, name
    made = sorted(p.name for p in tmp_path.glob("*.small.pdf"))
    assert made == ["%d page.small.pdf", "-x.small.pdf", "@x.small.pdf"]
    assert all(_page_count(gs, str(tmp_path / n)) == 3 for n in made)


# ---- argument order, warnings and wording ----

@pytest.mark.parametrize("order", [
    ["{f}", "--for", "discord-nitro", "150kb"],
    ["--for", "discord-nitro", "{f}", "150kb"],
    ["150kb", "{f}", "--to", "webp"],
    ["{f}", "--to", "webp", "150kb"],
    ["{f}", "--keep-details", "150kb"],
    ["--no-details", "150kb", "{f}"],
    ["{f}", "150", "kb", "--to", "webp"],
])
def test_size_and_options_in_any_order(tmp_path, png, order, capsys):
    import shutil

    src = tmp_path / "land.png"
    shutil.copy(png, src)
    assert main([part.format(f=src) for part in order]) == 0
    out = next(p for p in tmp_path.iterdir() if ".small" in p.name)
    assert out.stat().st_size <= 150_000, "the typed size must win over the preset"
    assert "unrecognized" not in capsys.readouterr().out


def test_opposite_detail_flags_are_rejected(png, capsys):
    assert main([str(png), "200kb", "--keep-details", "--no-details"]) == 2
    assert "opposite" in capsys.readouterr().out


def test_too_long_for_the_app_is_said_even_when_small_enough(media, capsys):
    src = _make(media / "long but small.mp4", "-f", "lavfi", "-i", "color=c=gray:s=160x120:r=5:d=905",
                "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p")
    assert main([str(src), "--for", "instagram"]) == 0
    text = capsys.readouterr().out.replace("\n", " ")
    assert "Nothing to do" in text and "900 seconds" in text and "trimming" in text
    assert main([str(src), "--for", "telegram"]) == 0
    assert "trimming" not in capsys.readouterr().out


def test_mp3_reaches_low_targets(media, capsys):
    src = _make(media / "m.mp3", "-f", "lavfi", "-i", "anoisesrc=d=30:c=pink:a=0.3", "-ac", "2",
                "-c:a", "libmp3lame", "-b:a", "128k")
    assert main([str(src), "100kb"]) == 0
    out = _newest(src, "m.small*.mp3")
    assert out.stat().st_size <= 100_000 and playable(out)
    assert abs(probe(out).duration - 30) < 1
    assert out.stat().st_size >= 80_000, "24 kbps fits, so it should be used"
    text = " ".join(capsys.readouterr().out.split())
    assert "--to m4a" in text and "sound thin" in text


def test_warning_fits_the_kind_of_file(media, jpg, monkeypatch, capsys):
    monkeypatch.setenv("SHRINK_ENCODER", "x264")
    # Small picture, big sound: the squeeze lands on the sound, so the advice is about sound.
    src = _make(media / "talk.mp4", "-f", "lavfi", "-i", "color=c=gray:s=320x240:r=10:d=40",
                "-f", "lavfi", "-i", "anoisesrc=d=40:c=pink:a=0.3", "-ac", "2", "-c:v", "libx264",
                "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k")
    assert main([str(src), "250kb"]) == 0
    text = capsys.readouterr().out.replace("\n", " ")
    assert "Heads up" in text and "sound thin" in text and "would keep it at" not in text

    assert main([str(jpg), "25kb"]) == 0
    text = capsys.readouterr().out.replace("\n", " ")
    assert "Heads up" in text and "2400×1800" in text and "soft" in text and "full size" in text
    assert main([str(jpg), "1200kb"]) == 0
    assert "Heads up" not in capsys.readouterr().out


def test_wording_of_notes_and_refusals(tmp_path, media, monkeypatch, capsys):
    monkeypatch.setenv("SHRINK_ENCODER", "x264")
    for name, body in (("notes.txt", "just some words\n" * 20000), ("drawing.svg", "<svg xmlns='http://www.w3.org/2000/svg'/>" + " " * 300000)):
        plain = tmp_path / name
        plain.write_text(body)
        assert main([str(plain), "10kb"]) == 1
        text = capsys.readouterr().out.replace("\n", " ")
        assert "playlist" not in text and "can shrink" in text

    src = _make(media / "fast.mp4", "-f", "lavfi", "-i", "testsrc2=s=640x360:r=240:d=2",
                "-c:v", "libx264", "-preset", "ultrafast", "-crf", "12", "-pix_fmt", "yuv420p")
    assert main([str(src), f"{src.stat().st_size // 2000}kb"]) == 0
    assert "the frame rate went from 240 to 60 fps" in capsys.readouterr().out.replace("\n", " ")


def test_dropped_data_track_is_mentioned(media, silent_video, monkeypatch, capsys):
    monkeypatch.setenv("SHRINK_ENCODER", "x264")
    log = media / "gps.bin"
    log.write_bytes(bytes(range(256)) * 40)
    src = _make(media / "action cam.mov", "-i", str(silent_video), "-f", "data", "-i", str(log),
                "-map", "0:v", "-map", "1:0", "-c", "copy", "-tag:d", "gpmd")
    if probe(src).data_streams == 0:
        pytest.skip("this ffmpeg can't write a data track")
    assert main([str(src), "300kb"]) == 0
    assert "data tracks" in capsys.readouterr().out.replace("\n", " ")
    assert probe(_newest(src, "action cam.small*.mp4")).data_streams == 0


# ---- sizes typed in unusual ways ----

def test_two_sizes_are_rejected(png, capsys):
    assert main([str(png), "200kb", "400kb"]) == 1
    text = " ".join(capsys.readouterr().out.split())
    assert "2 sizes" in text and "200kb" in text and "400kb" in text
    assert not list(png.parent.glob("photo.small-two*"))
    assert main([str(png), "200", "kb", "1mb"]) == 1


@pytest.mark.parametrize("guess,hint", [
    (["-for", "discord"], "--for whatsapp"),
    (["--size", "300kb"], "after the file"),
    (["--size=300kb"], "after the file"),
    (["-to", "jpg", "300kb"], "--to jpg"),
    (["-o", "out.png", "300kb"], "picks the name"),
])
def test_guessed_options_get_a_pointer(tmp_path, png, guess, hint, capsys):
    import shutil

    src = tmp_path / "g.png"
    shutil.copy(png, src)
    assert main([str(src), *guess]) == 2
    text = " ".join(capsys.readouterr().out.split())
    assert hint in text and "usage:" not in text
    assert sorted(p.name for p in tmp_path.iterdir()) == ["g.png"], "nothing may be made after an error"


@pytest.mark.parametrize("words", [["to", "300kb"], ["under", "300", "kb"], ["to", "--for", "discord-nitro", "300kb"]])
def test_filler_words_are_accepted(tmp_path, png, words, capsys):
    import shutil

    src = tmp_path / "f.png"
    shutil.copy(png, src)
    assert main([str(src), *words]) == 0
    text = capsys.readouterr().out
    assert "can't find" not in text and "✗" not in text
    assert (tmp_path / "f.small.png").stat().st_size <= 300_000


def test_a_file_really_named_to_is_still_a_file(tmp_path, png, monkeypatch):
    import shutil

    shutil.copy(png, tmp_path / "to")
    monkeypatch.chdir(tmp_path)
    assert main(["to", "300kb", "--to", "jpg"]) == 0
    assert (tmp_path / "to.small.jpg").exists()


@pytest.mark.parametrize("ext,extra", [("mp3", ["-c:a", "libmp3lame", "-b:a", "128k"]), ("wav", [])])
def test_stated_smallest_audio_size_is_reachable(media, ext, extra, capsys):
    import re

    from shrinkto.sizes import parse_size

    src = _make(media / f"long song.{ext}", "-f", "lavfi", "-i", "anoisesrc=d=120:c=pink:a=0.3", "-ac", "2", *extra)
    assert main([str(src), "100kb"]) == 1
    text = " ".join(capsys.readouterr().out.split())
    stated = re.search(r"smallest I can make it is about ([\d.,]+ [KMG]B)", text)
    assert stated, text
    floor = parse_size(stated.group(1).replace(" ", ""))
    # Asking for what it said it can do must work, and must not be far above what it then makes.
    assert main([str(src), stated.group(1).replace(" ", "")]) == 0
    out = max(src.parent.glob("long song.small*"), key=lambda p: p.stat().st_mtime_ns)
    assert floor * 0.9 <= out.stat().st_size <= floor


def test_stated_smallest_video_size_is_reachable(media, monkeypatch, capsys):
    import re

    monkeypatch.setenv("SHRINK_ENCODER", "x264")
    src = _make(media / "long talk.mp4", "-f", "lavfi", "-i", "testsrc2=s=640x360:r=30:d=60",
                "-f", "lavfi", "-i", "sine=d=60", "-c:v", "libx264", "-preset", "ultrafast",
                "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "96k")
    assert main([str(src), "50kb"]) == 1
    text = " ".join(capsys.readouterr().out.split())
    stated = re.search(r"smallest I can make it is about ([\d.,]+ [KMG]B)", text)
    assert stated, text
    assert main([str(src), stated.group(1).replace(" ", "")]) == 0, "the size it suggested must work"
    out = _newest(src, "long talk.small*.mp4")
    assert playable(out) and abs(probe(out).duration - 60) < 1
