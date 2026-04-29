"""Prompt templates for structured ActionRequest generation."""

from __future__ import annotations

from typing import Iterable

SYSTEM_INSTRUCTION = (
    'You are an assistant that only outputs a single JSON object enclosed between '
    'markers ```ASSISTANT_ACTION and ASSISTANT_ACTION```. The JSON must conform to '
    'the ActionRequest schema. Use relative POSIX paths. Do not output any extra '
    'text. If you cannot determine a safe action, return action_type "noop" with a '
    'short rationale.'
)

FEW_SHOT_EXAMPLES = (
    'USER: "Show me first 20 lines of src/main.c"\n'
    'ASSISTANT_ACTION\n'
    '{"action_type":"read_file","action_payload":{"path":"src/main.c","start_line":1,"end_line":20},"rationale":"user requested top of file"}\n'
    'ASSISTANT_ACTION\n\n'
    'USER: "Fix buffer overflow in function foo in src/utils.c and produce a patch"\n'
    'ASSISTANT_ACTION\n'
    '{"action_type":"write_patch","action_payload":{"patch":"*** Begin Patch\\n*** Update File: src/utils.c\\n@@\\n- char buf[10];\\n- strcpy(buf, input);\\n+ size_t n = strnlen(input, INPUT_MAX);\\n+ char *buf = malloc(n+1);\\n+ if (!buf) return -1;\\n+ memcpy(buf, input, n+1);\\n*** End Patch","description":"Replace unsafe strcpy with bounded allocation","dry_run":true},"rationale":"replace unsafe copy with bounded allocation"}\n'
    'ASSISTANT_ACTION'
)


def build_prompt(user_text: str, context_snippets: Iterable[str] | None = None) -> str:
    """Build a compact, deterministic prompt for action generation."""
    sections: list[str] = [SYSTEM_INSTRUCTION, FEW_SHOT_EXAMPLES]

    if context_snippets:
        joined_context = "\n\n".join(context_snippets)
        sections.append(f"CONTEXT:\n{joined_context}")

    sections.append(f"USER: {user_text}\nASSISTANT_ACTION")
    return "\n\n".join(sections)
