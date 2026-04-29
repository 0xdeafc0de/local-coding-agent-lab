from pathlib import Path

from orchestrator.recovery import find_unfinished_requests


def test_find_unfinished_requests_reports_started_without_terminal_status(tmp_path: Path) -> None:
    log = tmp_path / "actions.log"
    log.write_text(
        "\n".join(
            [
                '{"request_id":"r1","final_status":"started"}',
                '{"request_id":"r2","final_status":"started"}',
                '{"request_id":"r2","final_status":"ok"}',
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    unfinished = find_unfinished_requests(str(log))

    assert unfinished == ["r1"]
