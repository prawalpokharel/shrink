"""The `shrink` command."""

from __future__ import annotations

import argparse
import errno
import glob
import os
import re
import signal
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional, Tuple

from rich.console import Console
from rich.markup import escape
from rich.progress import BarColumn, Progress, TaskProgressColumn, TextColumn, TimeRemainingColumn
from rich.table import Table

from . import ShrinkError, __version__, guard
from . import audio as audio_mod
from . import image as image_mod
from .ffmpeg import FFmpegFailed, probe
from .pdf import shrink_pdf
from .presets import Preset, all_presets, find_preset, get_preset
from .sizes import human, is_bare_number, is_unit, parse_size
from .video import shrink_video

VIDEO_EXT = {"mp4", "mov", "m4v", "mkv", "webm", "avi", "wmv", "flv", "mpg", "mpeg", "3gp", "mts", "m2ts", "ts"}
IMAGE_EXT = {"jpg", "jpeg", "png", "webp", "heic", "heif", "bmp", "tif", "tiff", "avif"}
AUDIO_EXT = {"mp3", "m4a", "aac", "wav", "flac", "ogg", "opus", "wma", "aiff", "aif"}
OPTIONS = {"--for", "--to", "--presets", "--version", "-h", "--help", "--keep-details", "--no-details"}
# Words people naturally type between the file and the size: "shrink clip.mov to 25mb".
FILLER = {"to", "under", "below", "into"}
# Options people guess that don't exist, with what to type instead.
GUESSES = {
    "-for": "The app option needs two dashes: shrink clip.mov --for whatsapp",
    "-to": "The format option needs two dashes: shrink photo.png 500kb --to jpg",
    "--size": "There is no --size option. Put the size right after the file: shrink clip.mov 25mb",
    "-size": "There is no -size option. Put the size right after the file: shrink clip.mov 25mb",
    "--target": "There is no --target option. Put the size right after the file: shrink clip.mov 25mb",
    "--max": "There is no --max option. Put the size right after the file: shrink clip.mov 25mb",
    "--limit": "There is no --limit option. Put the size right after the file: shrink clip.mov 25mb",
    "-s": "There is no -s option. Put the size right after the file: shrink clip.mov 25mb",
    "--app": "The app option is called --for: shrink clip.mov --for whatsapp",
    "--format": "The format option is called --to: shrink photo.png 500kb --to jpg",
    "--output": "shrink picks the name itself: the copy is saved next to the original as name.small.ext",
    "-o": "shrink picks the name itself: the copy is saved next to the original as name.small.ext",
}
# clip.small.mp4 and clip.small-2.mp4 are copies shrink made earlier.
OWN_OUTPUT = re.compile(r"\.small(-\d+)?$")

EXAMPLES = """\
[bold]Examples[/bold]
  shrink clip.mov --for whatsapp
  shrink clip.mov 25mb
  shrink photo.png 500kb
  shrink *.mp4 --for email

Tip: type [bold]shrink[/bold] and a space, drag your file into this window, then add a size."""

console = Console(highlight=False)


@dataclass
class Request:
    files: List[Path]
    size: Optional[int]
    preset: Optional[Preset]
    to: Optional[str]
    details: str = "date"  # "date", "keep" or "none"


@dataclass
class Sorted:
    files: List[Path] = field(default_factory=list)
    missing: List[str] = field(default_factory=list)
    numbers: List[str] = field(default_factory=list)  # sizes typed without a unit
    sizes: List[str] = field(default_factory=list)  # every size as typed, to catch two of them
    size: Optional[int] = None
    preset: Optional[Preset] = None


class _Parser(argparse.ArgumentParser):
    def error(self, message: str):  # argparse would print a usage dump and exit
        raise ShrinkError(
            f"I didn't understand that ({message}).",
            tip="It should look like: shrink clip.mov 25mb. Run shrink on its own to see more examples.",
        )


def _parse(argv: List[str]) -> argparse.Namespace:
    parser = _Parser(
        prog="shrink",
        description="Make a video, image, audio file or PDF fit under a size limit.",
        epilog="Examples: shrink clip.mov --for whatsapp | shrink clip.mov 25mb | shrink photo.png 500kb",
    )
    parser.add_argument("items", nargs="*", metavar="FILE... [SIZE]", help="files to shrink, and a size such as 25mb")
    parser.add_argument("--for", dest="preset", metavar="APP", help="fit an app's limit: discord, whatsapp, email, ...")
    parser.add_argument("--to", metavar="FORMAT", help="change format: jpg, png, webp for images; mp3, m4a for audio")
    parser.add_argument("--keep-details", action="store_true",
                        help="copy everything stored in the file, including location (default: keep only the date)")
    parser.add_argument("--no-details", action="store_true", help="copy no stored details at all, not even the date")
    parser.add_argument("--presets", action="store_true", help="list the apps shrink knows and their limits")
    parser.add_argument("--version", action="version", version=f"shrink {__version__}")
    # A file whose name starts with a dash would be read as an option.
    safe = [
        os.path.join(".", arg) if arg.startswith("-") and arg not in OPTIONS and os.path.exists(arg) else arg
        for arg in argv
    ]
    for arg in safe:
        guess = arg.split("=", 1)[0]
        if guess in GUESSES:
            raise ShrinkError(f"I don't know the option '{guess}'.", tip=GUESSES[guess])
    # Intermixed, so a size may come after an option: shrink clip.mov --for discord 1mb
    args = parser.parse_intermixed_args(safe)
    if args.keep_details and args.no_details:
        raise ShrinkError(
            "--keep-details and --no-details ask for opposite things.",
            tip="Use one of them, or neither to keep only the date.",
        )
    return args


def _sort_items(items: List[str]) -> Sorted:
    """Tell the files, the size and the app name apart."""
    found = Sorted()
    index = 0
    while index < len(items):
        token = items[index]
        index += 1
        path = Path(token).expanduser()
        if path.exists():
            found.files.append(path)
            continue
        if any(ch in token for ch in "*?["):  # shells that don't expand wildcards
            matches = sorted(glob.glob(os.path.expanduser(token)))
            if matches:
                found.files.extend(Path(m) for m in matches)
                continue
        if index < len(items) and is_unit(items[index]) and parse_size(token + items[index]):
            found.size = parse_size(token + items[index])  # "25 mb" typed as two words
            found.sizes.append(f"{token} {items[index]}")
            index += 1
            continue
        parsed = parse_size(token)
        if parsed:
            found.size = parsed
            found.sizes.append(token)
            continue
        if token.lower() in FILLER:
            continue
        if is_bare_number(token):
            found.numbers.append(token)
            continue
        preset = find_preset(token)
        if preset:
            found.preset = preset
            continue
        found.missing.append(token)
    return found


def _kind(path: Path) -> str:
    ext = path.suffix.lower().lstrip(".")
    if ext == "pdf":
        return "pdf"
    if ext == "gif":
        try:
            from PIL import Image

            with Image.open(path) as picture:
                return "video" if getattr(picture, "is_animated", False) else "image"
        except Exception:  # noqa: BLE001
            return "video"
    if ext in VIDEO_EXT:
        return "video"
    if ext in IMAGE_EXT:
        return "image"
    if ext in AUDIO_EXT:
        return "audio"
    try:  # a picture with no extension, or one shrink doesn't list
        from PIL import Image

        with Image.open(path) as picture:
            picture.verify()
        return "image"
    except Exception:  # noqa: BLE001 - not a picture Pillow knows; ask ffmpeg
        pass
    info = probe(path)
    if info.has_video and info.duration > 0:
        return "video"
    if info.has_audio:
        return "audio"
    return "image"


def _check_readable(src: Path, kind: str) -> None:
    """Make sure the file really is what its name says, before reporting on it."""
    if kind == "pdf":
        with src.open("rb") as handle:
            if b"%PDF" not in handle.read(1024):
                raise ShrinkError(f"'{src.name}' doesn't look like a PDF. It may be damaged.")
    elif kind == "image":
        from PIL import Image

        try:
            with Image.open(src) as picture:
                picture.verify()
        except Exception:  # noqa: BLE001 - Pillow raises many kinds of error for bad files
            if image_mod.declared_size(src) is None:
                raise ShrinkError(
                    f"I couldn't open '{src.name}' as an image. It may be damaged.",
                    tip="Try exporting it as a JPG or PNG first.",
                ) from None
    else:
        probe(src)


def _show_presets() -> None:
    table = Table(title="Apps shrink knows", title_justify="left", box=None, padding=(0, 2))
    table.add_column("--for", style="bold", no_wrap=True)
    table.add_column("App")
    table.add_column("Limit")
    table.add_column("Checked")
    for preset in all_presets():
        limits = human(preset.limits["default"])
        extras = [f"{kind} {human(size)}" for kind, size in preset.limits.items() if kind != "default"]
        if extras:
            limits += " (" + ", ".join(extras) + ")"
        checked = preset.verified + ("" if preset.confirmed else " [yellow]unconfirmed[/yellow]")
        table.add_row(preset.key, preset.label, limits, checked)
    console.print(table)
    console.print("\n[dim]Limits change. 'unconfirmed' means the app does not publish the number itself.[/dim]")
    console.print("[dim]Sources:[/dim]")
    for preset in all_presets():
        console.print(f"  [dim]{preset.key}: {preset.source}[/dim]", soft_wrap=True)


def _ask_target() -> Tuple[Optional[int], Optional[Preset]]:
    names = ", ".join(p.key for p in all_presets() if "-" not in p.key)
    console.print(f"How small should it be? Type a size like [bold]25mb[/bold], or an app: {names}")
    try:
        answer = input("> ").strip()
    except (EOFError, KeyboardInterrupt):
        return None, None
    size = parse_size(answer.replace(" ", ""))
    if size:
        return size, None
    return None, find_preset(answer)


def _explain(error: OSError, src: Path) -> ShrinkError:
    """Turn a system error into something a person can act on."""
    folder = Path(os.path.abspath(src)).parent
    if error.errno in (errno.EACCES, errno.EPERM, errno.EROFS):
        return ShrinkError(
            f"I'm not allowed to save into the folder '{folder.name}'.",
            tip="Copy the file to your Desktop and try again there.",
        )
    if error.errno == errno.ENOSPC:
        return ShrinkError("Your disk is full, so I couldn't save the smaller file.", tip="Free up some space and try again.")
    return ShrinkError(f"I couldn't work on '{src.name}': {error.strerror or error}.")


def _shrink_one(src: Path, request: Request) -> Tuple[int, int]:
    """Shrink one file. Returns (bytes before, bytes after)."""
    if src.is_dir():
        raise ShrinkError(f"'{src.name}' is a folder.", tip="Give me files, for example: shrink folder/*.mp4 25mb")
    before = src.stat().st_size
    if before == 0:
        raise ShrinkError(f"'{src.name}' is empty.")
    kind = _kind(src)
    limit = request.size or request.preset.limit_for(kind)  # type: ignore[union-attr]

    if kind == "image":
        ext = image_mod.output_format(src, request.to)
    elif kind == "audio":
        ext = audio_mod.output_format(src, request.to)
    elif kind == "pdf":
        ext = "pdf"
    else:
        ext = "mp4"
    converting = request.to is not None and kind in ("image", "audio") and ext != src.suffix.lower().lstrip(".")

    info = None
    too_long = False
    if kind == "video" and request.preset and request.preset.max_seconds:
        info = probe(src)
        too_long = info.duration > request.preset.max_seconds
        if too_long:
            console.print(
                f"[yellow]![/yellow] {request.preset.label} only takes videos up to "
                f"{request.preset.max_seconds:g} seconds. [bold]{escape(src.name)}[/bold] is "
                f"{info.duration:.0f} seconds, so it needs trimming as well."
            )

    if before <= limit and not converting:
        _check_readable(src, kind)
        console.print(
            f"[green]✓[/green] [bold]{escape(src.name)}[/bold]  already {human(before)}, "
            f"under {human(limit)}. Nothing to do."
        )
        return before, before

    # The copy goes next to the name you gave, even when that name is a link to a file elsewhere.
    folder = Path(os.path.abspath(src)).parent
    if not os.access(folder, os.W_OK):
        raise _explain(OSError(errno.EACCES, "Permission denied"), src)

    if info is None and kind in ("video", "audio"):
        info = probe(src)

    guard.clean_stale(folder)
    work = guard.make_work_dir(folder)
    part = work / f"out.{ext}"
    columns = (
        TextColumn("{task.description}"),
        BarColumn(bar_width=28),
        TaskProgressColumn(),
        TimeRemainingColumn(),
    )
    notes: List[str] = []
    try:
        with Progress(*columns, console=console, transient=True, disable=not console.is_terminal) as bar:
            task = bar.add_task(escape(src.name), total=1.0)

            def progress(fraction: float) -> None:
                bar.update(task, completed=fraction)

            def status(text: str) -> None:
                bar.update(task, description=f"{escape(src.name)}  [dim]{escape(text)}[/dim]", completed=0)

            if kind == "video":
                notes = shrink_video(src, part, limit, info, progress, status, request.details)
                if src.suffix.lower() == ".gif":
                    notes.append("Animated GIFs are saved as MP4 video, which is far smaller and plays in every app.")
            elif kind == "image":
                notes = image_mod.shrink_image(src, part, limit, ext, progress, status, request.details)
            elif kind == "audio":
                notes = audio_mod.shrink_audio(src, part, limit, ext, info, progress, status, request.details)
            else:
                shrink_pdf(src, part, limit, progress, status)
        after = part.stat().st_size
        if after > limit:  # every path checks this already; never hand back a file that is too big
            raise ShrinkError(f"I couldn't get '{src.name}' under {human(limit)}.", tip="Try a bigger size.")
        dst = guard.save_as(part, src, ext)
    finally:
        guard.remove_work_dir(work)

    if after < before:
        change = f"({min(99, round((1 - after / before) * 100))}% smaller)"
    else:
        change = "(converted)"
    console.print(
        f"[green]✓[/green] [bold]{escape(src.name)}[/bold]  {human(before)} → [bold green]{human(after)}[/bold green] "
        f"{change}  [dim]saved as {escape(dst.name)}[/dim]",
        soft_wrap=True,
    )
    for note in notes:
        if note.startswith("Heads up:"):
            console.print(f"  [yellow]{escape(note)}[/yellow]")
        else:
            console.print(f"  [dim]Note: {escape(note)}[/dim]")
    return before, after


def _fail(error: ShrinkError) -> None:
    console.print(f"[red]✗[/red] {escape(error.message)}")
    if error.tip:
        console.print(f"  [dim]{escape(error.tip)}[/dim]")
    if isinstance(error, FFmpegFailed) and os.environ.get("SHRINK_DEBUG"):
        console.print(escape(error.detail), style="dim")


def _stop_on_signal(signum, frame) -> None:  # noqa: ARG001
    raise KeyboardInterrupt


def _catch_signals() -> None:
    """Closing the terminal window or a kill should clean up like Ctrl-C does."""
    for name in ("SIGTERM", "SIGHUP"):
        if hasattr(signal, name):
            try:
                signal.signal(getattr(signal, name), _stop_on_signal)
            except (ValueError, OSError):  # not the main thread
                pass


def main(argv: Optional[List[str]] = None) -> int:
    _catch_signals()
    try:
        args = _parse(sys.argv[1:] if argv is None else argv)
    except ShrinkError as error:
        _fail(error)
        return 2
    if args.presets:
        _show_presets()
        return 0
    if not args.items:
        console.print("[bold]shrink[/bold]: file too large? One command.\n")
        console.print(EXAMPLES)
        console.print("\nSee every app limit with: shrink --presets")
        return 0

    try:
        found = _sort_items(args.items)
        preset = get_preset(args.preset) if args.preset else found.preset
    except ShrinkError as error:
        _fail(error)
        return 1
    files, size = found.files, found.size
    if len(found.sizes) > 1:
        _fail(ShrinkError(
            f"I got {len(found.sizes)} sizes ({', '.join(found.sizes)}) and don't know which one you mean.",
            tip="Give one size, for example: shrink clip.mov 25mb",
        ))
        return 1

    failures = 0
    for number in found.numbers:
        failures += 1
        _fail(ShrinkError(
            f"'{number}' needs a unit so I know how big you mean.",
            tip=f"Did you mean {number}mb? You can also use kb or gb.",
        ))
    for name in found.missing:
        failures += 1
        _fail(ShrinkError(
            f"I can't find a file called '{name}'.",
            tip="Check the spelling, or drag the file into this window to fill in its full path.",
        ))
    if not files:
        if not failures:
            console.print("Which file should I shrink?\n")
            console.print(EXAMPLES)
        return 1
    if found.numbers and size is None and preset is None:
        return 1

    if size is None and preset is None:
        if sys.stdin.isatty():
            size, preset = _ask_target()
        if size is None and preset is None:
            _fail(ShrinkError(
                "I need to know how small to make it.",
                tip="Add a size like 25mb, or an app like --for whatsapp. See them all with: shrink --presets",
            ))
            return 1

    # In a batch, leave out copies shrink made on an earlier run.
    if len(files) > 1:
        fresh = [f for f in files if not OWN_OUTPUT.search(f.stem)]
        for skipped in (f for f in files if OWN_OUTPUT.search(f.stem)):
            console.print(f"[dim]– skipped {escape(skipped.name)} (already a shrunk copy)[/dim]")
        files = fresh
        if not files:
            console.print("Every file given is already a shrunk copy. To shrink one again, give it on its own.")
            return 1 if failures else 0

    details = "keep" if args.keep_details else "none" if args.no_details else "date"
    request = Request(files=files, size=size, preset=preset, to=args.to, details=details)
    if size is None and preset is not None:
        caveat = "" if preset.confirmed else "  [dim](not an officially published limit)[/dim]"
        console.print(f"Fitting for [bold]{preset.label}[/bold]{caveat}")

    total_before = total_after = done = file_failures = 0
    for src in files:
        try:
            before, after = _shrink_one(src, request)
            total_before += before
            total_after += after
            done += 1
        except ShrinkError as error:
            file_failures += 1
            _fail(error)
        except KeyboardInterrupt:
            try:
                console.print("\nStopped. Your original files are untouched.")
            except OSError:  # the terminal is already gone
                pass
            return 130
        except OSError as error:
            file_failures += 1
            _fail(_explain(error, src))

    if len(files) > 1:
        console.print()
        if done and total_after < total_before:
            console.print(
                f"{done} {'file' if done == 1 else 'files'}: {human(total_before)} → "
                f"[bold green]{human(total_after)}[/bold green] "
                f"({min(99, round((1 - total_after / total_before) * 100))}% smaller)"
            )
        if file_failures:
            console.print(f"[red]{file_failures} of {len(files)} files could not be shrunk.[/red] See the ✗ lines above.")
    return 1 if failures or file_failures else 0


if __name__ == "__main__":
    sys.exit(main())
