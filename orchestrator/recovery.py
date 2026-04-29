"""Recovery utilities for auditing unfinished requests from actions.log."""

from __future__ import annotations

import json
from pathlib import Path


def find_unfinished_requests(log_path: str) -> list[str]:
    path = Path(log_path)
    if not path.exists():
        return []

    last_status: dict[str, str] = {}
    with path.open("r", encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            req_id = row.get("request_id")
            status = row.get("final_status")
            if isinstance(req_id, str) and isinstance(status, str):
                last_status[req_id] = status

    return sorted(req_id for req_id, status in last_status.items() if status == "started")
