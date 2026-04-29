import json
import re
import shutil
import subprocess
from pathlib import Path

from fastapi.testclient import TestClient

import orchestrator.main as app_main
from orchestrator.orchestrator import RequestOrchestrator


class StubModelClient:
    def __init__(self, raw: str) -> None:
        self.raw = raw

    def generate(self, prompt: str) -> str:
        _ = prompt
        return self.raw


def _mk_response(action_type: str, payload: dict, rationale: str = "ok") -> str:
    body = {
        "action_type": action_type,
        "action_payload": payload,
        "rationale": rationale,
    }
    return "ASSISTANT_ACTION\n" + json.dumps(body) + "\nASSISTANT_ACTION"


def test_http_read_flow(monkeypatch, tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "x.txt").write_text("a\nb\nc\n", encoding="utf-8")

    orch = RequestOrchestrator(
        model_client=StubModelClient(
            _mk_response("read_file", {"path": "x.txt", "start_line": 1, "end_line": 2})
        ),
        log_path=str(tmp_path / "actions.log"),
    )
    monkeypatch.setattr(app_main, "orchestrator", orch)

    client = TestClient(app_main.app)
    response = client.post(
        "/request",
        json={
            "user_text": "show file",
            "repo_root": str(repo),
            "user_id": "u1",
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ok"
    assert payload["result"]["content"] == "a\nb\n"


def test_http_confirm_apply_flow(monkeypatch, tmp_path: Path) -> None:
    if shutil.which("git") is None:
        return

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "a.txt").write_text("alpha\n", encoding="utf-8")

    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "add", "a.txt"], cwd=repo, check=True, capture_output=True)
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
        cwd=repo,
        check=True,
        capture_output=True,
    )

    patch = "\n".join(
        [
            "diff --git a/a.txt b/a.txt",
            "--- a/a.txt",
            "+++ b/a.txt",
            "@@ -1 +1 @@",
            "-alpha",
            "+alpha changed",
            "",
        ]
    )

    orch = RequestOrchestrator(
        model_client=StubModelClient(
            _mk_response(
                "write_patch",
                {"patch": patch, "dry_run": False, "description": "integration apply"},
            )
        ),
        log_path=str(tmp_path / "actions.log"),
    )
    monkeypatch.setattr(app_main, "orchestrator", orch)

    client = TestClient(app_main.app)
    first = client.post(
        "/request",
        json={
            "user_text": "apply this",
            "repo_root": str(repo),
            "user_id": "u1",
        },
    ).json()

    assert first["status"] == "needs_clarification"
    token_match = re.search(r"CONFIRM:([a-f0-9\-]+)", first["result"]["message"])
    assert token_match is not None

    second = client.post(
        "/request",
        json={
            "user_text": f"CONFIRM:{token_match.group(1)}",
            "repo_root": str(repo),
            "user_id": "u1",
        },
    ).json()

    assert second["status"] == "ok"
    assert second["result"]["commit"]
    assert (repo / "a.txt").read_text(encoding="utf-8") == "alpha\n"
