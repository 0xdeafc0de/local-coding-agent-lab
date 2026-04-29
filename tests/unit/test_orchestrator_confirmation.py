import re
from pathlib import Path

from orchestrator.orchestrator import RequestOrchestrator, UserRequest


class StubModelClient:
    def __init__(self, raw_response: str) -> None:
        self.raw_response = raw_response

    def generate(self, prompt: str) -> str:
        _ = prompt
        return self.raw_response


def test_confirmation_flow_executes_apply_after_token(monkeypatch, tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()

    patch_text = "*** Begin Patch\n*** Update File: a.txt\n@@\n-old\n+new\n*** End Patch"
    raw = (
        "ASSISTANT_ACTION\n"
        "{"
        '"action_type":"write_patch",'
        f'"action_payload":{{"patch":{patch_text!r},"dry_run":false,"description":"apply"}}'
        "}\n"
        "ASSISTANT_ACTION"
    )
    raw = raw.replace("'", '"')

    orch = RequestOrchestrator(
        model_client=StubModelClient(raw),
        log_path=str(tmp_path / "actions.log"),
    )

    calls: list[dict] = []

    def fake_write_patch(repo_root: str, patch_text: str, dry_run: bool, request_id: str):
        calls.append(
            {
                "repo_root": repo_root,
                "patch_text": patch_text,
                "dry_run": dry_run,
                "request_id": request_id,
            }
        )
        if dry_run:
            return {
                "status": "ok",
                "dry_run": True,
                "applied_files": ["a.txt"],
                "hunk_preview": "-old\n+new",
            }
        return {
            "status": "ok",
            "dry_run": False,
            "applied_files": ["a.txt"],
            "commit": "abc123",
            "backup_path": str(tmp_path / "backup"),
        }

    monkeypatch.setattr("orchestrator.orchestrator.write_patch", fake_write_patch)

    first = orch.handle_request(
        UserRequest(
            user_text="Apply this patch",
            repo_root=str(repo_root),
            user_id="u1",
        )
    )

    assert first["status"] == "needs_clarification"
    msg = first["result"]["message"]
    token_match = re.search(r"CONFIRM:([a-f0-9\-]+)", msg)
    assert token_match is not None
    token = token_match.group(1)

    second = orch.handle_request(
        UserRequest(
            user_text=f"CONFIRM:{token}",
            repo_root=str(repo_root),
            user_id="u1",
        )
    )

    assert second["status"] == "ok"
    assert len(calls) == 2
    assert calls[0]["dry_run"] is True
    assert calls[1]["dry_run"] is False


def test_invalid_confirmation_token_is_rejected(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()

    orch = RequestOrchestrator(
        model_client=StubModelClient("ASSISTANT_ACTION\n{\"action_type\":\"noop\",\"action_payload\":{}}\nASSISTANT_ACTION"),
        log_path=str(tmp_path / "actions.log"),
    )

    result = orch.handle_request(
        UserRequest(
            user_text="CONFIRM:00000000-0000-0000-0000-000000000000",
            repo_root=str(repo_root),
            user_id="u1",
        )
    )

    assert result["status"] == "needs_clarification"
    assert "invalid" in result["result"]["error"].lower()


def test_user_text_quota_is_enforced(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()

    orch = RequestOrchestrator(
        model_client=StubModelClient("ASSISTANT_ACTION\n{\"action_type\":\"noop\",\"action_payload\":{}}\nASSISTANT_ACTION"),
        log_path=str(tmp_path / "actions.log"),
    )

    result = orch.handle_request(
        UserRequest(
            user_text="x" * 9000,
            repo_root=str(repo_root),
            user_id="u1",
        )
    )

    assert result["status"] == "error"
    assert "exceeds max length" in result["result"]["error"]


def test_confirmation_replay_returns_cached_result(monkeypatch, tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()

    patch_text = "*** Begin Patch\n*** Update File: a.txt\n@@\n-old\n+new\n*** End Patch"
    raw = (
        "ASSISTANT_ACTION\n"
        "{"
        '"action_type":"write_patch",'
        f'"action_payload":{{"patch":{patch_text!r},"dry_run":false}}'
        "}\n"
        "ASSISTANT_ACTION"
    ).replace("'", '"')

    orch = RequestOrchestrator(
        model_client=StubModelClient(raw),
        log_path=str(tmp_path / "actions.log"),
    )

    call_count = {"n": 0}

    def fake_write_patch(repo_root: str, patch_text: str, dry_run: bool, request_id: str):
        _ = (repo_root, patch_text, request_id)
        call_count["n"] += 1
        if dry_run:
            return {"status": "ok", "dry_run": True, "applied_files": ["a.txt"]}
        return {"status": "ok", "dry_run": False, "applied_files": ["a.txt"], "commit": "sha1"}

    monkeypatch.setattr("orchestrator.orchestrator.write_patch", fake_write_patch)

    first = orch.handle_request(UserRequest(user_text="apply", repo_root=str(repo_root), user_id="u1"))
    token = re.search(r"CONFIRM:([a-f0-9\-]+)", first["result"]["message"]).group(1)

    confirmed = orch.handle_request(
        UserRequest(user_text=f"CONFIRM:{token}", repo_root=str(repo_root), user_id="u1")
    )
    replay = orch.handle_request(
        UserRequest(user_text=f"CONFIRM:{token}", repo_root=str(repo_root), user_id="u1")
    )

    assert confirmed["status"] == "ok"
    assert replay["status"] == "ok"
    assert "cached" in replay["result"]["message"].lower()
    assert call_count["n"] == 2
