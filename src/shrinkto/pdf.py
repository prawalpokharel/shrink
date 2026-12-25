"""Shrinking a PDF with Ghostscript, when Ghostscript is installed.

Ghostscript is AGPL software, so it is not bundled. If it is missing the
user gets a clear note on how to add it.
"""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
from pathlib import Path
from typing import Callable, Optional

from . import ShrinkError
from .sizes import human

# (Ghostscript quality preset, image resolution in dpi), gentlest first.
LEVELS = [("/printer", 200), ("/ebook", 150), ("/ebook", 110), ("/screen", 72), ("/screen", 50), ("/screen", 36)]


def ghostscript_exe() -> Optional[str]:
    override = os.environ.get("SHRINK_GS")
    if override:
        return override if Path(override).is_file() else None
    for name in ("gs", "gswin64c", "gswin32c"):
        found = shutil.which(name)
        if found:
            return found
    return None


def _install_tip() -> str:
    system = platform.system()
    if system == "Darwin":
        return "Install it with: brew install ghostscript"
    if system == "Windows":
        return "Install it with: winget install ArtifexSoftware.GhostScript"
    return "Install it with: sudo apt install ghostscript (or your system's package manager)"


def _page_count(gs: str, path: str) -> Optional[int]:
    """Number of pages, asked of Ghostscript itself. None if it can't say."""
    try:
        result = subprocess.run(
            [gs, "-q", "-dNODISPLAY", "-dSAFER", f"--permit-file-read={path}", "-dNOPAUSE", "-dBATCH",
             f"-sShrinkFile={path}",
             "-c", "ShrinkFile (r) file runpdfbegin pdfpagecount = quit"],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=120,
        )
        return int(result.stdout.decode("ascii", "replace").strip().splitlines()[-1])
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        return None


def shrink_pdf(
    src: Path,
    dst: Path,
    limit: int,
    progress: Callable[[float], None],
    status: Callable[[str], None],
) -> None:
    gs = ghostscript_exe()
    if gs is None:
        raise ShrinkError(
            "Shrinking PDFs needs a free helper called Ghostscript, and it isn't installed.",
            tip=_install_tip() + ". Then run the same command again.",
        )

    source = os.path.abspath(src)  # absolute, so a name starting with "-" or "@" is not read as an option
    pages_before = _page_count(gs, source)
    best: Optional[int] = None
    best_path = dst.with_name(dst.name + ".best")
    try:
        for index, (preset, dpi) in enumerate(LEVELS):
            status(f"images at {dpi} dpi")
            progress(index / len(LEVELS))
            cmd = [
                gs, "-q", "-dNOPAUSE", "-dBATCH", "-dSAFER", "-sDEVICE=pdfwrite", "-dCompatibilityLevel=1.5",
                f"-dPDFSETTINGS={preset}", "-dDetectDuplicateImages=true", "-dCompressFonts=true",
                "-dDownsampleColorImages=true", "-dDownsampleGrayImages=true", "-dDownsampleMonoImages=true",
                "-dColorImageDownsampleType=/Bicubic", "-dGrayImageDownsampleType=/Bicubic",
                "-dColorImageDownsampleThreshold=1.0", "-dGrayImageDownsampleThreshold=1.0",
                f"-dColorImageResolution={dpi}", f"-dGrayImageResolution={dpi}", f"-dMonoImageResolution={dpi * 2}",
                # In an output name Ghostscript reads % as a page-number pattern. Doubling it means a plain %.
                "-sOutputFile=" + str(dst).replace("%", "%%"), source,
            ]
            result = subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            if result.returncode != 0 or not dst.exists() or dst.stat().st_size == 0:
                detail = result.stderr.decode("utf-8", "replace").lower()
                dst.unlink(missing_ok=True)
                if "password" in detail:
                    raise ShrinkError("This PDF is password protected, so I can't shrink it.", tip="Remove the password first.")
                raise ShrinkError(
                    f"Ghostscript couldn't read '{src.name}'. The PDF may be damaged.",
                    tip="Try opening it and saving a fresh copy first.",
                )
            size = dst.stat().st_size
            if size <= limit:
                pages_after = _page_count(gs, str(dst))
                if pages_before and pages_after and pages_before != pages_after:
                    dst.unlink(missing_ok=True)
                    raise ShrinkError(
                        f"Something went wrong shrinking '{src.name}': the result has {pages_after} pages and "
                        f"the original has {pages_before}. Nothing was saved.",
                        tip="Please report this.",
                    )
                progress(1.0)
                return
            if best is None or size < best:
                best = size
                os.replace(dst, best_path)
    finally:
        best_path.unlink(missing_ok=True)
        if dst.exists() and dst.stat().st_size > limit:
            dst.unlink()

    raise ShrinkError(
        f"I couldn't get this PDF under {human(limit)} (closest was {human(best or 0)}).",
        tip="PDFs that are mostly text can't shrink much. Try a bigger size, or split the PDF.",
    )
