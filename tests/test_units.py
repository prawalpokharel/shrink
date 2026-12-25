import datetime

import pytest

from shrinkto import ShrinkError
from shrinkto.cli import _sort_items
from shrinkto.guard import save_as
from shrinkto.ffmpeg import MediaInfo
from shrinkto.presets import all_presets, find_preset, get_preset
from shrinkto.sizes import human, human_up, parse_size
from shrinkto.video import MIN_BPP, plan_video


def test_parse_size():
    assert parse_size("25mb") == 25_000_000
    assert parse_size("500KB") == 500_000
    assert parse_size("1.5 gb") == 1_500_000_000
    assert parse_size("8m") == 8_000_000
    assert parse_size("10MiB") == 10 * 1024 * 1024
    assert parse_size("clip.mov") is None
    assert parse_size("25") is None
    assert parse_size("0mb") is None


def test_human():
    assert human(184_000_000) == "184 MB"
    assert human(24_600_000) == "24.6 MB"
    assert human(500_000) == "500 KB"
    assert human(2_000_000_000) == "2 GB"


def test_presets_are_complete():
    presets = all_presets()
    keys = {p.key for p in presets}
    for wanted in ("discord", "whatsapp", "email", "telegram", "slack", "imessage", "x", "instagram"):
        assert wanted in keys
    for preset in presets:
        datetime.date.fromisoformat(preset.verified)
        assert preset.source.startswith("https://")
        assert preset.limits["default"] > 0
        if not preset.confirmed:
            assert preset.note, f"{preset.key} is unconfirmed and needs a note saying why"


def test_preset_lookup():
    assert find_preset("WhatsApp").key == "whatsapp"
    assert find_preset("twitter").key == "x"
    assert find_preset("gmail").key == "email"
    assert get_preset("x").limit_for("image") == 5_000_000
    assert get_preset("x").limit_for("video") == 512_000_000
    with pytest.raises(ShrinkError):
        get_preset("myspace")


def _info(**kwargs):
    base = dict(duration=60, has_video=True, width=1920, height=1080, fps=30, has_audio=True, audio_channels=2)
    base.update(kwargs)
    return MediaInfo(**base)


def test_plan_keeps_resolution_when_there_is_room():
    plan = plan_video(_info(), 100_000_000)
    assert plan.short_side == 0 and plan.fps == 0
    assert plan.audio_kbps == 128


def test_plan_steps_down_when_bitrate_is_thin():
    plan = plan_video(_info(duration=120), 8_000_000)
    assert 0 < plan.short_side < 1080
    assert plan.bpp >= MIN_BPP
    total = plan.video_kbps + plan.audio_kbps
    assert total * 1000 / 8 * 120 < 8_000_000


def test_plan_halves_high_frame_rates_before_shrinking_more():
    plan = plan_video(_info(fps=60, duration=60), 12_000_000)
    assert plan.fps in (0, 30)


def test_plan_works_for_portrait_video():
    plan = plan_video(_info(width=1080, height=1920, duration=90), 8_000_000)
    assert plan.short_side < 1080


def test_plan_refuses_impossible_targets():
    with pytest.raises(ShrinkError) as error:
        plan_video(_info(duration=3600), 1_000_000)
    assert "too long" in error.value.message


def test_arguments_with_spaces_sizes_and_presets(tmp_path):
    first = tmp_path / "my holiday clip.mov"
    second = tmp_path / "b.mp4"
    first.write_bytes(b"x")
    second.write_bytes(b"x")
    found = _sort_items([str(first), str(second), "25", "MB"])
    assert found.files == [first, second] and found.missing == [] and found.size == 25_000_000
    assert found.preset is None and found.numbers == []
    found = _sort_items([str(first), "whatsapp", "nope.mov"])
    assert found.files == [first] and found.missing == ["nope.mov"] and found.preset.key == "whatsapp"
    found = _sort_items([str(tmp_path / "*.mp4"), "1mb"])
    assert found.files == [second]
    found = _sort_items([str(first), "25"])
    assert found.numbers == ["25"] and found.size is None and found.missing == []


def test_comma_in_sizes():
    assert parse_size("1,500kb") == 1_500_000
    assert parse_size("1,5mb") == 1_500_000
    assert parse_size("1.5mb") == 1_500_000
    assert parse_size("2,000,000b") == 2_000_000
    assert parse_size("1,500.5kb") == 1_500_500


def test_output_name_never_replaces_a_file(tmp_path):
    src = tmp_path / "clip.mov"
    src.write_bytes(b"original")
    work = tmp_path / "work"
    work.mkdir()
    for expected in ("clip.small.mp4", "clip.small-2.mp4", "clip.small-3.mp4"):
        part = work / "out.mp4"
        part.write_bytes(b"smaller")
        assert save_as(part, src, "mp4").name == expected
    assert src.read_bytes() == b"original"


def test_instagram_length_matches_its_source():
    assert get_preset("instagram").max_seconds == 900


def test_minimum_sizes_never_round_down():
    for size in (251_300, 2_513_000, 99_940, 150_000_001, 1_000, 999_999, 12_345_678_901):
        shown = human_up(size)
        assert parse_size(shown.replace(" ", "")) >= size, (size, shown)
    assert human_up(251_300) == "252 KB"
    assert human_up(2_513_000) == "2.6 MB"
