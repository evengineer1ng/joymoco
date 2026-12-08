from __future__ import annotations

import json
from pathlib import Path


REQUIRED = {"profile_version", "name", "game", "calibration", "mappings", "gestures", "macros", "rumble"}


class ProfileService:
    @staticmethod
    def load(path: str | Path) -> dict:
        # utf-8-sig transparently strips a leading UTF-8 BOM if present (e.g. a profile hand-saved by
        # Notepad or another Windows editor) and behaves identically to plain utf-8 otherwise — a bare
        # "utf-8" decode leaves the BOM as a stray ﻿ character, which json.loads then rejects as an
        # immediate decode error on the very first character.
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        missing = REQUIRED - data.keys()
        if missing:
            raise ValueError(f"Profile missing fields: {', '.join(sorted(missing))}")
        if data["profile_version"] != 1:
            raise ValueError(f"Unsupported profile version {data['profile_version']}")
        return data

    @staticmethod
    def save(profile: dict, path: str | Path) -> None:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_suffix(target.suffix + ".tmp")
        temporary.write_text(json.dumps(profile, indent=2) + "\n", encoding="utf-8")
        temporary.replace(target)
