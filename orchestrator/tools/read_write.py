"""Local sandboxed file tools for orchestrator actions."""

from __future__ import annotations

from pathlib import Path
from pathlib import PurePosixPath
import re
import shutil
import subprocess
import tempfile
from uuid import uuid4

from orchestrator.validator import ValidationError, resolve_repo_path, validate_read_size

BLACKLISTED_PATH_PATTERNS = (
    ".ssh",
    "id_rsa",
    "id_ed25519",
    ".env",
    "secret",
    "secrets",
)
MAX_PATCH_BYTES = 200_000
MAX_HUNK_PREVIEW_LINES = 120
MAX_TOOL_LOG_CHARS = 4000


def read_file(
    repo_root: str,
    path: str,
    start_line: int | None = None,
    end_line: int | None = None,
    max_bytes: int | None = None,
) -> dict:
    """Read a text file safely from the repository root."""
    try:
        resolved_path = resolve_repo_path(repo_root, path)
        if not resolved_path.exists() or not resolved_path.is_file():
            return {"status": "error", "error": "Requested file does not exist"}

        validate_read_size(resolved_path, max_bytes)

        raw = resolved_path.read_bytes()
        text = raw.decode("utf-8", errors="replace")
        lines = text.splitlines(keepends=True)

        first_line = start_line or 1
        if first_line < 1:
            return {"status": "error", "error": "start_line must be >= 1"}

        if end_line is None:
            last_line = len(lines)
        else:
            last_line = end_line

        if last_line < first_line:
            return {"status": "error", "error": "end_line must be >= start_line"}

        selected = lines[first_line - 1 : last_line]
        content = "".join(selected)

        return {
            "status": "ok",
            "content": content,
            "lines_returned": len(selected),
            "start_line": first_line,
            "end_line": last_line,
        }
    except ValidationError as exc:
        return {"status": "error", "error": str(exc)}
    except Exception as exc:  # broad by design for tool-level fault isolation
        return {"status": "error", "error": f"read_file failed: {exc}"}


def write_patch(
    repo_root: str,
    patch_text: str,
    dry_run: bool = True,
    request_id: str | None = None,
) -> dict:
    """Validate patch impact and optionally apply in an isolated git worktree."""
    request_key = request_id or str(uuid4())

    try:
        if not isinstance(patch_text, str) or not patch_text.strip():
            return {"status": "error", "error": "patch must be a non-empty string"}
        if len(patch_text.encode("utf-8")) > MAX_PATCH_BYTES:
            return {
                "status": "error",
                "error": (
                    f"patch exceeds max size ({MAX_PATCH_BYTES} bytes). "
                    "Submit a smaller patch."
                ),
            }

        changed_files = _extract_changed_files(patch_text)
        if not changed_files:
            return {
                "status": "error",
                "error": "patch format not recognized or no files found",
            }

        validated_files: list[str] = []
        for rel_path in changed_files:
            resolved = resolve_repo_path(repo_root, rel_path)
            rel_posix = _to_posix_relative(repo_root, resolved)
            _validate_not_blacklisted(rel_posix)
            validated_files.append(rel_posix)

        preview = _collect_hunk_preview(patch_text, max_lines=MAX_HUNK_PREVIEW_LINES)
        if dry_run:
            return {
                "status": "ok",
                "dry_run": True,
                "applied_files": sorted(set(validated_files)),
                "hunk_preview": preview,
                "message": "Dry-run preview generated. No files were modified.",
            }

        return _apply_patch_in_worktree(
            repo_root=repo_root,
            patch_text=patch_text,
            request_id=request_key,
            validated_files=sorted(set(validated_files)),
            preview=preview,
        )
    except ValidationError as exc:
        return {"status": "error", "error": str(exc)}
    except Exception as exc:  # broad for robust tool isolation
        return {"status": "error", "error": f"write_patch failed: {exc}"}


def write_file(
    repo_root: str,
    path: str,
    content: str,
    mode: str = "overwrite",
    dry_run: bool = False,
    request_id: str | None = None,
) -> dict:
    """Safely write content to a repository-local file."""
    req = request_id or str(uuid4())
    try:
        resolved_path = resolve_repo_path(repo_root, path)
        relative_path = _to_posix_relative(repo_root, resolved_path)
        _validate_not_blacklisted(relative_path)

        if mode not in {"overwrite", "append", "create"}:
            return {
                "status": "error",
                "error": "mode must be one of: overwrite, append, create",
            }

        exists = resolved_path.exists()
        if mode == "create" and exists:
            return {
                "status": "error",
                "error": "Target file already exists and mode=create was requested",
            }

        if dry_run:
            return {
                "status": "ok",
                "dry_run": True,
                "path": relative_path,
                "bytes_to_write": len(content.encode("utf-8")),
                "mode": mode,
                "message": "Dry-run write_file preview generated. No files were modified.",
            }

        backup_path = None
        if exists:
            backup_root = Path(__file__).resolve().parents[1] / "logs" / "backups" / req
            backup_root.mkdir(parents=True, exist_ok=True)
            backup_file = backup_root / Path(relative_path)
            backup_file.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(resolved_path, backup_file)
            backup_path = str(backup_file)

        resolved_path.parent.mkdir(parents=True, exist_ok=True)
        write_mode = "a" if mode == "append" else "w"
        with resolved_path.open(write_mode, encoding="utf-8") as handle:
            handle.write(content)

        return {
            "status": "ok",
            "path": relative_path,
            "mode": mode,
            "bytes_written": len(content.encode("utf-8")),
            "backup_path": backup_path,
        }
    except ValidationError as exc:
        return {"status": "error", "error": str(exc)}
    except Exception as exc:
        return {"status": "error", "error": f"write_file failed: {exc}"}


def _extract_changed_files(patch_text: str) -> list[str]:
    """Extract changed file paths from supported patch formats."""
    files: list[str] = []

    for line in patch_text.splitlines():
        update_match = re.match(r"^\*\*\* Update File:\s+(.+?)\s*$", line)
        if update_match:
            files.append(update_match.group(1).strip())
            continue

        add_match = re.match(r"^\*\*\* Add File:\s+(.+?)\s*$", line)
        if add_match:
            files.append(add_match.group(1).strip())
            continue

        delete_match = re.match(r"^\*\*\* Delete File:\s+(.+?)\s*$", line)
        if delete_match:
            files.append(delete_match.group(1).strip())
            continue

        diff_match = re.match(r"^diff --git a/(.+?) b/(.+?)\s*$", line)
        if diff_match:
            files.append(diff_match.group(2).strip())
            continue

        plus_plus_match = re.match(r"^\+\+\+\s+b/(.+?)\s*$", line)
        if plus_plus_match:
            files.append(plus_plus_match.group(1).strip())

    return files


def _collect_hunk_preview(patch_text: str, max_lines: int = 60) -> str:
    preview_lines: list[str] = []
    for line in patch_text.splitlines():
        if line.startswith("@@"):
            preview_lines.append(line)
            continue

        if line.startswith(("+", "-")) and not line.startswith(("+++", "---")):
            preview_lines.append(line)

        if len(preview_lines) >= max_lines:
            break

    return "\n".join(preview_lines)


def _to_posix_relative(repo_root: str, resolved_path: Path) -> str:
    root = resolve_repo_path(repo_root, ".")
    rel = resolved_path.relative_to(root)
    return str(PurePosixPath(rel))


def _validate_not_blacklisted(relative_posix_path: str) -> None:
    lowered = relative_posix_path.lower()
    for pattern in BLACKLISTED_PATH_PATTERNS:
        if pattern in lowered:
            raise ValidationError(f"Modification to blacklisted path is not allowed: {relative_posix_path}")


def _backup_files(repo_root: str, relative_files: list[str], request_id: str) -> str:
    backup_root = Path(__file__).resolve().parents[1] / "logs" / "backups" / request_id
    backup_root.mkdir(parents=True, exist_ok=True)

    for rel_path in relative_files:
        src = resolve_repo_path(repo_root, rel_path)
        if not src.exists() or not src.is_file():
            continue
        dst = backup_root / Path(rel_path)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)

    return str(backup_root)


def _tool_run_log_path(request_id: str) -> Path:
    root = Path(__file__).resolve().parents[1] / "logs" / "tool_runs"
    root.mkdir(parents=True, exist_ok=True)
    return root / f"{request_id}.log"


def _append_tool_log(request_id: str, message: str) -> None:
    log_path = _tool_run_log_path(request_id)
    trimmed = message
    if len(trimmed) > MAX_TOOL_LOG_CHARS:
        trimmed = trimmed[: MAX_TOOL_LOG_CHARS - 15] + "...[truncated]"
    with log_path.open("a", encoding="utf-8") as handle:
        handle.write(trimmed.rstrip() + "\n")


def _run_cmd(
    cmd: list[str],
    cwd: str | None = None,
    timeout: int = 60,
    input_text: str | None = None,
) -> tuple[int, str, str]:
    completed = subprocess.run(
        cmd,
        cwd=cwd,
        input=input_text,
        text=True,
        capture_output=True,
        timeout=timeout,
        shell=False,
        check=False,
    )
    return completed.returncode, completed.stdout, completed.stderr


def _apply_patch_in_worktree(
    repo_root: str,
    patch_text: str,
    request_id: str,
    validated_files: list[str],
    preview: str,
) -> dict:
    _append_tool_log(request_id, "Starting write_patch apply flow")
    git_check_code, _, git_check_err = _run_cmd(
        ["git", "-C", repo_root, "rev-parse", "--is-inside-work-tree"], timeout=30
    )
    if git_check_code != 0:
        _append_tool_log(request_id, f"Git repository check failed: {git_check_err.strip()}")
        return {
            "status": "error",
            "error": f"repo_root must be a git repository: {git_check_err.strip()}",
        }

    backup_path = _backup_files(repo_root, validated_files, request_id)
    tmpdir = tempfile.mkdtemp(prefix="coding-assistant-worktree-")
    branch = f"assistant/{request_id[:8]}-{uuid4().hex[:6]}"

    try:
        add_code, add_out, add_err = _run_cmd(
            ["git", "-C", repo_root, "worktree", "add", "-b", branch, tmpdir, "HEAD"],
            timeout=120,
        )
        _append_tool_log(request_id, f"worktree add exit={add_code}")
        if add_code != 0:
            _append_tool_log(request_id, (add_out + "\n" + add_err).strip())
            return {
                "status": "error",
                "error": "Failed to create temporary worktree",
                "details": (add_out + "\n" + add_err).strip(),
            }

        apply_code, apply_out, apply_err = _run_cmd(
            ["git", "-C", tmpdir, "apply", "--index", "--reject", "-"],
            timeout=120,
            input_text=patch_text,
        )
        _append_tool_log(request_id, f"git apply exit={apply_code}")
        if apply_code != 0:
            _append_tool_log(request_id, (apply_out + "\n" + apply_err).strip())
            return {
                "status": "error",
                "error": "Patch application failed",
                "rejects": (apply_out + "\n" + apply_err).strip(),
                "backup_path": backup_path,
            }

        _run_optional_clang_format(tmpdir, validated_files, request_id)

        build_result = build_and_test(tmpdir, timeout=300)
        _append_tool_log(request_id, f"build_and_test status={build_result.get('status')}")
        if build_result.get("status") != "ok":
            return {
                "status": "error",
                "error": "build_and_test failed; patch reverted",
                "build_log": build_result.get("build_log", ""),
                "test_results": build_result.get("test_results", {}),
                "backup_path": backup_path,
            }

        commit_message = f"assistant: apply patch {request_id}"
        commit_code, commit_out, commit_err = _run_cmd(
            [
                "git",
                "-C",
                tmpdir,
                "-c",
                "user.name=Coding Assistant",
                "-c",
                "user.email=assistant@local",
                "commit",
                "-m",
                commit_message,
            ],
            timeout=120,
        )
        _append_tool_log(request_id, f"git commit exit={commit_code}")
        if commit_code != 0:
            _append_tool_log(request_id, (commit_out + "\n" + commit_err).strip())
            return {
                "status": "error",
                "error": "Commit failed after applying patch",
                "details": (commit_out + "\n" + commit_err).strip(),
                "backup_path": backup_path,
            }

        sha_code, sha_out, sha_err = _run_cmd(
            ["git", "-C", tmpdir, "rev-parse", "HEAD"], timeout=30
        )
        _append_tool_log(request_id, f"rev-parse exit={sha_code}")
        if sha_code != 0:
            return {
                "status": "error",
                "error": "Failed to resolve commit SHA",
                "details": sha_err.strip(),
                "backup_path": backup_path,
            }

        return {
            "status": "ok",
            "dry_run": False,
            "applied_files": validated_files,
            "hunk_preview": preview,
            "commit": sha_out.strip(),
            "branch": branch,
            "build_log": build_result.get("build_log", ""),
            "test_results": build_result.get("test_results", {}),
            "backup_path": backup_path,
            "tool_log": str(_tool_run_log_path(request_id)),
            "message": "Patch applied successfully in isolated branch.",
        }
    finally:
        _run_cmd(["git", "-C", repo_root, "worktree", "remove", "--force", tmpdir], timeout=60)
        shutil.rmtree(tmpdir, ignore_errors=True)
        _append_tool_log(request_id, "Temporary worktree cleaned up")


def _run_optional_clang_format(worktree_path: str, files: list[str], request_id: str) -> None:
    clang = shutil.which("clang-format")
    c_family_exts = {".c", ".cc", ".cpp", ".cxx", ".h", ".hh", ".hpp", ".hxx"}
    targets = [
        str(Path(worktree_path) / Path(rel))
        for rel in files
        if Path(rel).suffix.lower() in c_family_exts and (Path(worktree_path) / Path(rel)).exists()
    ]

    if not targets:
        return
    if clang is None:
        _append_tool_log(request_id, "clang-format not found; skipping C/C++ formatting")
        return

    cmd = [clang, "-i", *targets]
    code, out, err = _run_cmd(cmd, timeout=120)
    _append_tool_log(request_id, f"clang-format exit={code}")
    if out.strip():
        _append_tool_log(request_id, out.strip())
    if err.strip():
        _append_tool_log(request_id, err.strip())


def build_and_test(repo_root: str, timeout: int = 300) -> dict:
    """Run default build and optional tests in the provided worktree."""
    build_logs: list[str] = []
    test_results = {"passed": 0, "failed": 0}

    worktree = Path(repo_root)
    makefile_exists = (worktree / "Makefile").exists() or (worktree / "makefile").exists()

    if makefile_exists:
        build_code, build_out, build_err = _run_cmd(
            ["make", "-j4"],
            cwd=repo_root,
            timeout=timeout,
        )
        build_logs.append(build_out)
        build_logs.append(build_err)
        if build_code != 0:
            return {
                "status": "error",
                "build_log": "\n".join(log for log in build_logs if log),
                "test_results": test_results,
            }
    else:
        build_logs.append("No Makefile found; skipping build step.")

    test_target_present = False
    if makefile_exists:
        dry_code, dry_out, _ = _run_cmd(["make", "-n", "test"], cwd=repo_root, timeout=60)
        if dry_code == 0 and dry_out.strip():
            test_target_present = True

    ctest_available = _run_cmd(["ctest", "--version"], cwd=repo_root, timeout=30)[0] == 0
    ctest_files_present = (worktree / "CTestTestfile.cmake").exists() or (worktree / "build").exists()

    if test_target_present:
        test_code, test_out, test_err = _run_cmd(["make", "test"], cwd=repo_root, timeout=timeout)
        build_logs.append(test_out)
        build_logs.append(test_err)
        if test_code == 0:
            test_results["passed"] = 1
        else:
            test_results["failed"] = 1
            return {
                "status": "error",
                "build_log": "\n".join(log for log in build_logs if log),
                "test_results": test_results,
            }
    elif ctest_available and ctest_files_present:
        test_code, test_out, test_err = _run_cmd(
            ["ctest", "--output-on-failure"], cwd=repo_root, timeout=timeout
        )
        build_logs.append(test_out)
        build_logs.append(test_err)
        if test_code == 0:
            test_results["passed"] = 1
        else:
            test_results["failed"] = 1
            return {
                "status": "error",
                "build_log": "\n".join(log for log in build_logs if log),
                "test_results": test_results,
            }
    else:
        build_logs.append("No test command detected; skipping tests.")

    return {
        "status": "ok",
        "build_log": "\n".join(log for log in build_logs if log),
        "test_results": test_results,
    }
