"""Platform presets. The numbers are in presets.json, next to this file."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional

from . import ShrinkError
from .sizes import parse_size

_DATA = Path(__file__).with_name("presets.json")


@dataclass(frozen=True)
class Preset:
    key: str
    label: str
    limits: Dict[str, int]  # kind -> bytes, with a "default" entry
    verified: str
    source: str
    confirmed: bool
    note: str
    max_seconds: Optional[float]

    def limit_for(self, kind: str) -> int:
        return self.limits.get(kind, self.limits["default"])


def _load() -> Dict[str, dict]:
    with _DATA.open(encoding="utf-8") as handle:
        return json.load(handle)


def all_presets() -> List[Preset]:
    data = _load()
    presets = []
    for key, entry in data["presets"].items():
        limits = {}
        for kind, text in entry["limits"].items():
            size = parse_size(text)
            if size is None:
                raise ValueError(f"presets.json: bad size {text!r} for {key}")
            limits[kind] = size
        presets.append(
            Preset(
                key=key,
                label=entry["label"],
                limits=limits,
                verified=entry["verified"],
                source=entry["source"],
                confirmed=bool(entry.get("confirmed", False)),
                note=entry.get("note", ""),
                max_seconds=entry.get("max_seconds"),
            )
        )
    return presets


def aliases() -> Dict[str, str]:
    return _load().get("aliases", {})


def normalise(name: str) -> str:
    return name.strip().lower().replace("_", "-").replace(" ", "-")


def find_preset(name: str) -> Optional[Preset]:
    key = normalise(name)
    key = aliases().get(key, key)
    for preset in all_presets():
        if preset.key == key:
            return preset
    return None


def get_preset(name: str) -> Preset:
    preset = find_preset(name)
    if preset is None:
        names = ", ".join(p.key for p in all_presets())
        raise ShrinkError(
            f"I don't know a preset called '{name}'.",
            tip=f"Try one of: {names}. Or give a size, like 25mb.",
        )
    return preset
