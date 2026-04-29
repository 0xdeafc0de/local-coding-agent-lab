from orchestrator.action_parser import parse_action_request


def test_parse_valid_fenced_action_request() -> None:
    raw = (
        "```ASSISTANT_ACTION\n"
        '{"action_type":"read_file","action_payload":{"path":"src/main.c","start_line":1,"end_line":3}}\n'
        "ASSISTANT_ACTION```"
    )

    result = parse_action_request(raw)

    assert result.error is None
    assert result.parsed_json is not None
    assert result.parsed_json["action_type"] == "read_file"


def test_parse_fails_without_markers() -> None:
    raw = '{"action_type":"read_file","action_payload":{"path":"src/main.c"}}'

    result = parse_action_request(raw)

    assert result.parsed_json is None
    assert result.error is not None


def test_parse_valid_fenced_without_trailing_marker() -> None:
    raw = (
        "```ASSISTANT_ACTION\n"
        '{"action_type":"read_file","action_payload":{"path":"TASK.md","start_line":1,"end_line":3}}\n'
        "```"
    )

    result = parse_action_request(raw)

    assert result.error is None
    assert result.parsed_json is not None
    assert result.parsed_json["action_type"] == "read_file"


def test_parse_fails_with_invalid_payload() -> None:
    raw = (
        "ASSISTANT_ACTION\n"
        '{"action_type":"read_file","action_payload":{}}\n'
        "ASSISTANT_ACTION"
    )

    result = parse_action_request(raw)

    assert result.parsed_json is None
    assert "path" in (result.error or "")


def test_parse_valid_write_file_action() -> None:
    raw = (
        "ASSISTANT_ACTION\n"
        '{"action_type":"write_file","action_payload":{"path":"output/prime.c","content":"int main(){return 0;}","mode":"overwrite","dry_run":false}}\n'
        "ASSISTANT_ACTION"
    )

    result = parse_action_request(raw)

    assert result.error is None
    assert result.parsed_json is not None
    assert result.parsed_json["action_type"] == "write_file"


def test_parse_handles_hex_escape_in_content() -> None:
    """Model may emit bare \\x1b (invalid JSON) inside string values.

    The sanitizer must convert it to \\u001b so json.loads succeeds,
    BUT must NOT touch \\\\x1b (valid JSON double-backslash, producing
    literal backslash-x1b in the C source).
    """
    # bare \x1b → invalid JSON, must be repaired
    bare_escape_raw = (
        "ASSISTANT_ACTION\n"
        + '{"action_type":"write_file","action_payload":{"path":"a.c","content":"printf(\\"\\x1b[32m\\");",'
        + '"mode":"overwrite","dry_run":false}}\n'
        + "ASSISTANT_ACTION"
    )
    result = parse_action_request(bare_escape_raw)
    assert result.error is None
    assert "\x1b" in result.parsed_json["action_payload"]["content"]

    # \\x1b → valid JSON double-backslash, C source must keep literal \x1b
    double_backslash_raw = (
        "ASSISTANT_ACTION\n"
        + '{"action_type":"write_file","action_payload":{"path":"b.c","content":"printf(\\"\\\\x1b[32m\\");",'
        + '"mode":"overwrite","dry_run":false}}\n'
        + "ASSISTANT_ACTION"
    )
    result2 = parse_action_request(double_backslash_raw)
    assert result2.error is None
    # decoded C source must contain the literal string \x1b (backslash + x1b)
    assert "\\x1b" in result2.parsed_json["action_payload"]["content"]


def test_parse_fenced_block_ending_with_marker_then_backticks() -> None:
    """Handle ```ASSISTANT_ACTION ... ASSISTANT_ACTION\\n``` variant."""
    raw = (
        "```ASSISTANT_ACTION\n"
        '{"action_type":"noop","action_payload":{}}\n'
        "ASSISTANT_ACTION\n"
        "```"
    )

    result = parse_action_request(raw)

    assert result.error is None
    assert result.parsed_json["action_type"] == "noop"
