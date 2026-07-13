from __future__ import annotations

import json
from pathlib import Path


REQUIRED = {"profile_version", "name", "game", "calibration", "mappings", "gestures", "macros", "rumble"}


class ProfileService:
    @staticmethod
    def load(path: str | Path) -> dict:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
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
