"""Safety validators for repository-bound file access."""

from __future__ import annotations

import os
from pathlib import Path
from pathlib import PurePosixPath

MAX_READ_BYTES = 1_048_576


class ValidationError(ValueError):
    """Raised when request validation fails."""


def ensure_repo_root(repo_root: str) -> Path:
    root = Path(repo_root).expanduser().resolve()
    if not root.exists() or not root.is_dir():
        raise ValidationError("repo_root must be an existing directory")
    return root


def resolve_repo_path(repo_root: str, relative_path: str) -> Path:
    if not isinstance(relative_path, str) or not relative_path.strip():
        raise ValidationError("path must be a non-empty string")

    posix_path = PurePosixPath(relative_path)
    if posix_path.is_absolute():
        raise ValidationError("path must be relative")
    if ".." in posix_path.parts:
        raise ValidationError("path must not contain parent directory traversal")

    root = ensure_repo_root(repo_root)
    resolved = (root / Path(*posix_path.parts)).resolve()

    root_real = os.path.realpath(root)
    resolved_real = os.path.realpath(resolved)
    if not resolved_real.startswith(root_real + os.sep) and resolved_real != root_real:
        raise ValidationError("resolved path is outside repo_root")

    return resolved


def validate_read_size(path: Path, max_bytes: int | None) -> None:
    limit = max_bytes if max_bytes is not None else MAX_READ_BYTES
    if limit < 1:
        raise ValidationError("max_bytes must be >= 1")
    if path.stat().st_size > limit:
        raise ValidationError(
            f"File exceeds max readable size ({limit} bytes). Request a smaller range."
        )
