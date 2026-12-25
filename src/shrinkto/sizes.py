"""Reading sizes like "25mb" and printing sizes like "24.6 MB".

Sizes are decimal (1 MB = 1,000,000 bytes). That is the cautious reading:
a file under 25,000,000 bytes is under the limit whether a platform counts
in MB or in MiB.
"""

from __future__ import annotations

import math
import re
from typing import Optional

_UNITS = {
    "b": 1,
    "k": 1000,
    "kb": 1000,
    "m": 1000**2,
    "mb": 1000**2,
    "g": 1000**3,
    "gb": 1000**3,
    "kib": 1024,
    "mib": 1024**2,
    "gib": 1024**3,
}

# "1,500kb" uses the comma for thousands; "1,5mb" and "1.5mb" use it as a decimal mark.
_SIZE_RE = re.compile(r"^\s*(\d{1,3}(?:,\d{3})+|\d+)(?:[.,](\d+))?\s*([a-zA-Z]{1,3})\s*$")
_NUMBER_RE = re.compile(r"^\d+(?:[.,]\d+)?$")


def parse_size(text: str) -> Optional[int]:
    """Return bytes for "25mb", "500 KB", "1.5g". None if it is not a size."""
    match = _SIZE_RE.match(text)
    if not match:
        return None
    unit = _UNITS.get(match.group(3).lower())
    if unit is None:
        return None
    value = float(match.group(1).replace(",", "") + "." + (match.group(2) or "0"))
    size = int(value * unit)
    return size if size > 0 else None


def is_bare_number(text: str) -> bool:
    """True for "25": a size someone typed without a unit."""
    return _NUMBER_RE.match(text) is not None


def is_unit(text: str) -> bool:
    return text.lower() in _UNITS


def human(size: float) -> str:
    """184320000 -> '184 MB', 24600000 -> '24.6 MB'."""
    for unit, scale in (("GB", 1000**3), ("MB", 1000**2), ("KB", 1000)):
        if size >= scale:
            value = size / scale
            if value >= 100:
                return f"{value:.0f} {unit}"
            text = f"{value:.1f}"
            if text.endswith(".0"):
                text = text[:-2]
            return f"{text} {unit}"
    return f"{int(size)} bytes"


def human_up(size: float) -> str:
    """Like human(), but rounded up, for "you need at least this much" messages.

    Typing the printed figure back in must be enough, so it may never round down.
    """
    for unit, scale in (("GB", 1000**3), ("MB", 1000**2), ("KB", 1000)):
        if size >= scale:
            step = scale if size >= 100 * scale else scale / 10
            return human(math.ceil(size / step) * step)
    return human(math.ceil(size / 1000) * 1000)
