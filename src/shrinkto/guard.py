"""Keeping the user's files safe while shrink works.

Three jobs:

1. Work happens in a private, randomly named folder that shrink has just
   created next to the original. Nothing is ever written to a name another
   program (or a planted link) could have prepared in advance.
2. The finished file gets its final name by creating that name exclusively,
   so an existing file or link is never replaced or written through.
3. A small watcher process cleans up if shrink itself is killed outright:
   it stops ffmpeg and removes the work folder.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Optional

WORK_PREFIX = ".shrink-work-"
STALE_SECONDS = 24 * 3600

# Runs in the watcher. It reads commands until its input closes, which
# happens when shrink exits for any reason, then cleans up what is left.
_WATCHER = r"""
import json, os, shutil, signal, sys
pids, folders = set(), set()
for line in sys.stdin:
    try:
        kind, value = json.loads(line)
    except ValueError:
        continue
    if kind == "pid": pids.add(value)
    elif kind == "unpid": pids.discard(value)
    elif kind == "dir": folders.add(value)
    elif kind == "undir": folders.discard(value)
for pid in pids:
    try:
        if os.name == "posix":
            os.killpg(pid, signal.SIGKILL)
        else:
            os.kill(pid, signal.SIGTERM)
    except OSError:
        pass
for folder in folders:
    shutil.rmtree(folder, ignore_errors=True)
"""

_watcher: Optional[subprocess.Popen] = None
_watcher_failed = False


def _tell(kind: str, value) -> None:
    global _watcher, _watcher_failed
    if _watcher_failed:
        return
    try:
        if _watcher is None or _watcher.poll() is not None:
            _watcher = subprocess.Popen(
                [sys.executable, "-I", "-S", "-c", _WATCHER],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                text=True,
                # Its own session, so closing the terminal doesn't take it down first.
                start_new_session=os.name == "posix",
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        assert _watcher.stdin is not None
        _watcher.stdin.write(json.dumps([kind, value]) + "\n")
        _watcher.stdin.flush()
    except (OSError, ValueError):
        _watcher_failed = True  # no watcher: normal cleanup still runs


def watch_process(pid: int) -> None:
    _tell("pid", pid)


def unwatch_process(pid: int) -> None:
    _tell("unpid", pid)


def make_work_dir(folder: Path) -> Path:
    """A fresh private folder inside `folder`, with a name nobody could guess."""
    work = Path(tempfile.mkdtemp(prefix=WORK_PREFIX, dir=str(folder)))
    _tell("dir", str(work))
    return work


def remove_work_dir(work: Path) -> None:
    shutil.rmtree(work, ignore_errors=True)
    _tell("undir", str(work))


def clean_stale(folder: Path) -> None:
    """Remove work folders a crashed run left here more than a day ago."""
    try:
        entries = list(os.scandir(folder))
    except OSError:
        return
    now = time.time()
    for entry in entries:
        try:
            if (
                entry.name.startswith(WORK_PREFIX)
                and entry.is_dir(follow_symlinks=False)
                and now - entry.stat(follow_symlinks=False).st_mtime > STALE_SECONDS
            ):
                shutil.rmtree(entry.path, ignore_errors=True)
        except OSError:
            continue


def save_as(part: Path, src: Path, ext: str) -> Path:
    """Move the finished file to clip.small.mp4 (or clip.small-2.mp4, ...).

    The name is claimed by creating it exclusively, which fails if anything
    is already there, including a link. Only then is the finished file
    renamed onto the name we own. A rename never writes through a link.
    """
    folder = Path(os.path.abspath(src)).parent
    count = 1
    while True:
        suffix = "" if count == 1 else f"-{count}"
        dst = folder / f"{src.stem}.small{suffix}.{ext}"
        try:
            handle = os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o644)
        except FileExistsError:
            count += 1
            if count > 10_000:
                raise OSError("no free name for the smaller copy") from None
            continue
        os.close(handle)
        break
    try:
        if os.path.samefile(part, src) or os.path.samefile(dst, src):
            raise OSError("refusing to replace the original")
        os.replace(part, dst)
    except BaseException:
        try:
            if os.path.getsize(dst) == 0:
                os.unlink(dst)
        except OSError:
            pass
        raise
    return dst
