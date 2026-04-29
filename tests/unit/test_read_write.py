from pathlib import Path
import shutil
import subprocess

from orchestrator.tools.read_write import read_file, write_file, write_patch


def test_read_file_returns_requested_line_range(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    target = repo_root / "a.txt"
    target.write_text("line1\nline2\nline3\n", encoding="utf-8")

    result = read_file(str(repo_root), "a.txt", start_line=2, end_line=3)

    assert result["status"] == "ok"
    assert result["content"] == "line2\nline3\n"
    assert result["lines_returned"] == 2


def test_read_file_rejects_path_traversal(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()

    result = read_file(str(repo_root), "../secret.txt")

    assert result["status"] == "error"
    assert "traversal" in result["error"].lower() or "outside" in result["error"].lower()


def test_read_file_decodes_binary_with_replacement(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    target = repo_root / "bin.dat"
    target.write_bytes(b"abc\xffdef")

    result = read_file(str(repo_root), "bin.dat")

    assert result["status"] == "ok"
    assert "abc" in result["content"]
    assert "def" in result["content"]


def test_write_patch_dry_run_previews_without_modifying_files(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    target = repo_root / "a.txt"
    original = "alpha\nbeta\n"
    target.write_text(original, encoding="utf-8")

    patch_text = """*** Begin Patch
*** Update File: a.txt
@@
-alpha
+alpha updated
*** End Patch"""

    result = write_patch(str(repo_root), patch_text, dry_run=True, request_id="req-1")

    assert result["status"] == "ok"
    assert result["dry_run"] is True
    assert result["applied_files"] == ["a.txt"]
    assert "-alpha" in result["hunk_preview"]
    assert "+alpha updated" in result["hunk_preview"]
    assert target.read_text(encoding="utf-8") == original


def test_write_patch_rejects_paths_outside_repo(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()

    patch_text = """*** Begin Patch
*** Update File: ../secret.txt
@@
-x
+y
*** End Patch"""

    result = write_patch(str(repo_root), patch_text, dry_run=True, request_id="req-2")

    assert result["status"] == "error"


def test_write_patch_apply_creates_commit_without_modifying_main_worktree(tmp_path: Path) -> None:
    if shutil.which("git") is None:
        return

    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    target = repo_root / "a.txt"
    target.write_text("alpha\n", encoding="utf-8")

    subprocess.run(["git", "init"], cwd=repo_root, check=True, capture_output=True)
    subprocess.run(["git", "add", "a.txt"], cwd=repo_root, check=True, capture_output=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.com",
            "commit",
            "-m",
            "init",
        ],
        cwd=repo_root,
        check=True,
        capture_output=True,
    )

    patch_text = """diff --git a/a.txt b/a.txt
--- a/a.txt
+++ b/a.txt
@@ -1 +1 @@
-alpha
+alpha updated
"""

    result = write_patch(str(repo_root), patch_text, dry_run=False, request_id="req-3")

    assert result["status"] == "ok"
    assert result["dry_run"] is False
    assert result["commit"]
    assert Path(result["backup_path"]).exists()
    assert target.read_text(encoding="utf-8") == "alpha\n"


def test_write_file_writes_requested_content(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()

    result = write_file(
        repo_root=str(repo_root),
        path="output/prime.c",
        content="int main(){return 0;}\n",
        mode="overwrite",
        dry_run=False,
        request_id="req-wf-1",
    )

    assert result["status"] == "ok"
    assert (repo_root / "output" / "prime.c").read_text(encoding="utf-8") == "int main(){return 0;}\n"


def test_write_file_dry_run_does_not_modify_fs(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()

    result = write_file(
        repo_root=str(repo_root),
        path="output/prime.c",
        content="data",
        dry_run=True,
        request_id="req-wf-2",
    )

    assert result["status"] == "ok"
    assert result["dry_run"] is True
    assert not (repo_root / "output" / "prime.c").exists()
