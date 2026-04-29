"""Parse and validate model-produced ActionRequest JSON."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

ALLOWED_ACTION_TYPES = {"read_file", "write_file", "write_patch", "explain", "noop"}


@dataclass(frozen=True)
class ParseResult:
    parsed_json: dict[str, Any] | None
    error: str | None


def _sanitize_json_string(raw: str) -> str:
    """Replace invalid bare \\xNN JSON escapes emitted by models (e.g. \\x1b -> \\u001b).

    Only replaces unescaped \\x sequences (single leading backslash).
    Double-backslash sequences (\\\\x) are valid JSON and produce a literal
    backslash in the decoded string, so they must not be touched.
    """
    return re.sub(
        r'(?<!\\)\\x([0-9a-fA-F]{2})',
        lambda m: f'\\u00{m.group(1).lower()}',
        raw,
    )


def extract_json_payload(model_raw: str) -> str:
    """Extract JSON between ASSISTANT_ACTION markers, with or without code fences."""
    patterns = [
        # ```ASSISTANT_ACTION ... ```
        r"```ASSISTANT_ACTION\s*(\{.*?\})\s*```",
        # ```ASSISTANT_ACTION ... ASSISTANT_ACTION```
        r"```ASSISTANT_ACTION\s*(\{.*?\})\s*ASSISTANT_ACTION```",
        # ```ASSISTANT_ACTION ... ASSISTANT_ACTION\n```
        r"```ASSISTANT_ACTION\s*(\{.*?\})\s*ASSISTANT_ACTION\s*```",
        # bare ASSISTANT_ACTION ... ASSISTANT_ACTION
        r"ASSISTANT_ACTION\s*(\{.*?\})\s*ASSISTANT_ACTION",
    ]
    for pattern in patterns:
        match = re.search(pattern, model_raw, flags=re.DOTALL)
        if match:
            return match.group(1)

    raise ValueError("Could not find JSON between ASSISTANT_ACTION markers")


def _is_positive_int(value: Any) -> bool:
    return isinstance(value, int) and value >= 1


def validate_action_request(data: dict[str, Any]) -> None:
    if not isinstance(data, dict):
        raise ValueError("Top-level JSON must be an object")

    if "action_type" not in data or "action_payload" not in data:
        raise ValueError('Missing required keys: "action_type" and/or "action_payload"')

    action_type = data["action_type"]
    payload = data["action_payload"]

    if action_type not in ALLOWED_ACTION_TYPES:
        raise ValueError(f"Unsupported action_type: {action_type}")
    if not isinstance(payload, dict):
        raise ValueError("action_payload must be an object")

    if action_type == "read_file":
        path = payload.get("path")
        if not isinstance(path, str) or not path:
            raise ValueError("read_file requires non-empty string field: path")

        start_line = payload.get("start_line")
        end_line = payload.get("end_line")
        max_bytes = payload.get("max_bytes")

        if start_line is not None and not _is_positive_int(start_line):
            raise ValueError("start_line must be an integer >= 1")
        if end_line is not None and not _is_positive_int(end_line):
            raise ValueError("end_line must be an integer >= 1")
        if start_line is not None and end_line is not None and end_line < start_line:
            raise ValueError("end_line must be >= start_line")
        if max_bytes is not None and (not isinstance(max_bytes, int) or max_bytes < 1):
            raise ValueError("max_bytes must be an integer >= 1")

    if action_type == "write_patch":
        patch = payload.get("patch")
        if not isinstance(patch, str) or not patch.strip():
            raise ValueError("write_patch requires non-empty string field: patch")

    if action_type == "write_file":
        path = payload.get("path")
        content = payload.get("content")
        mode = payload.get("mode", "overwrite")
        dry_run = payload.get("dry_run", False)

        if not isinstance(path, str) or not path:
            raise ValueError("write_file requires non-empty string field: path")
        if not isinstance(content, str):
            raise ValueError("write_file requires string field: content")
        if mode not in {"overwrite", "append", "create"}:
            raise ValueError("write_file.mode must be one of: overwrite, append, create")
        if not isinstance(dry_run, bool):
            raise ValueError("write_file.dry_run must be a boolean")

    if action_type == "explain":
        path = payload.get("path")
        start_line = payload.get("start_line")
        end_line = payload.get("end_line")
        if not isinstance(path, str) or not path:
            raise ValueError("explain requires non-empty string field: path")
        if not _is_positive_int(start_line):
            raise ValueError("explain.start_line must be an integer >= 1")
        if not _is_positive_int(end_line):
            raise ValueError("explain.end_line must be an integer >= 1")
        if end_line < start_line:
            raise ValueError("explain.end_line must be >= explain.start_line")


def parse_action_request(model_raw: str) -> ParseResult:
    try:
        payload_text = extract_json_payload(model_raw)
        payload_text = _sanitize_json_string(payload_text)
        parsed = json.loads(payload_text)
        validate_action_request(parsed)
        return ParseResult(parsed_json=parsed, error=None)
    except Exception as exc:  # broad for robust parse failure handling
        return ParseResult(parsed_json=None, error=str(exc))
