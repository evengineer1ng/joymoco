from __future__ import annotations

import json
from collections import deque
from dataclasses import asdict
from pathlib import Path
from time import time


class DiagnosticsService:
    def __init__(self, capacity: int = 1000) -> None:
        self.events = deque(maxlen=capacity)
        self.processing_latency_ms = 0.0

    def record(self, kind: str, payload) -> None:
        if hasattr(payload, "__dataclass_fields__"): payload = asdict(payload)
        self.events.append({"time": time(), "kind": kind, "payload": payload})

    def export(self, path: str | Path) -> None:
        Path(path).write_text(json.dumps(list(self.events), indent=2, default=str), encoding="utf-8")
