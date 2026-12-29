"""Render a human-readable markdown transcript from headless agent JSON logs.

Headless claude runs emit newline-delimited JSON (one event per line) via
`claude -p --output-format stream-json --verbose`; headless Codex runs emit
newline-delimited JSON via `codex exec --json`; headless Pi runs emit
newline-delimited JSON via `pi --mode json`; headless Copilot runs emit
newline-delimited JSON via `copilot -p ... --output-format json`. Antigravity
uses `agy -p ... --output-format stream-json`. The session log also holds
plain-text preamble from the container entrypoint and firewall, so the parser
tolerates and skips any line that is not a JSON object.
"""

import json
from pathlib import Path
from typing import NamedTuple

from . import generated_files

# Tool results (and to a lesser extent tool inputs) can be enormous. Cap them so
# the transcript stays readable; the full payload remains in the .log sidecar.
_MAX_BLOCK_CHARS = 2000
STRUCTURED_AGENTS = ("claude", "codex", "opencode", "pi", "copilot", "agy")


def markdown_path(log_path: Path) -> Path:
    candidate = log_path.with_suffix(".md")
    return (
        candidate if candidate != log_path else log_path.with_suffix(".transcript.md")
    )


def log_to_markdown(log_path: Path, agent: str | None = None) -> Path | None:
    """Parse a headless JSON session log and write a markdown sidecar next to it.

    ``agent`` selects the renderer directly when known; otherwise the format is
    detected from the events. Returns the markdown path on success, or None if
    the log held no parseable agent events (e.g. a non-JSON agent or a run that
    never started).
    """
    events = _parse_events(generated_files.read_text(log_path, errors="replace"))
    markdown: str | None
    if agent in (None, "agy") and any(_agy_event(e) for e in events):
        parts = ["# Antigravity session transcript", ""]
        for event in events:
            parts.extend(_render_agy_event(event))
        markdown = "\n".join(parts).strip() + "\n"
    elif agent == "copilot":
        if not events:
            return None
        markdown = render_copilot_markdown(events)
    elif _has_claude_events(events):
        markdown = render_markdown(events)
    elif _has_codex_events(events):
        markdown = render_codex_markdown(events)
    elif _has_pi_events(events):
        markdown = render_pi_markdown(events)
    elif _has_opencode_events(events):
        markdown = render_opencode_markdown(events)
    elif _has_copilot_events(events):
        markdown = render_copilot_markdown(events)
    else:
        return None
    md_path = markdown_path(log_path)
    generated_files.write_text(md_path, markdown, mode=0o600)
    return md_path


def _parse_events(text: str) -> list[dict]:
    events: list[dict] = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line[0] != "{":
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if isinstance(obj, dict) and ("type" in obj or _agy_event(obj)):
            events.append(obj)
    return events


def _agy_event(event: dict) -> bool:
    kind = event.get("event")
    return kind in ("init", "step_update", "result") and isinstance(
        event.get(kind), dict
    )


def _render_agy_event(event: dict) -> list[str]:
    if not _agy_event(event):
        return []
    kind = event["event"]
    payload = event[kind]
    if kind == "init":
        return (
            [f"- **Model:** `{payload['model']}`", ""] if payload.get("model") else []
        )
    if kind == "result":
        # The final response repeats streamed text_delta fragments.
        parts = [
            "## Result",
            "",
            f"- **Status:** {payload.get('status', 'unknown')}",
            "",
        ]
        for key in ("response", "error"):
            if value := payload.get(key):
                parts.extend([str(value).strip(), ""])
        return parts
    info = payload.get("tool_info")
    if payload.get("state") != "DONE" or not isinstance(info, dict):
        return []
    name = str(payload.get("tool_name") or info.get("name") or "tool")
    out = _render_tool_use(name, info.get("parameters", {}))
    result = info.get("error") or info.get("output")
    if result:
        out.extend([*_code_block(_truncate(str(result))), ""])
    return out


def _has_claude_events(events: list[dict]) -> bool:
    return any(e.get("type") in ("system", "assistant", "result") for e in events)


def _has_codex_events(events: list[dict]) -> bool:
    return any(
        isinstance(e.get("type"), str)
        and e["type"].startswith(("thread.", "turn.", "item."))
        for e in events
    )


def _has_pi_events(events: list[dict]) -> bool:
    return any(
        e.get("type") in ("agent_start", "agent_end", "message_end") for e in events
    )


def _has_opencode_events(events: list[dict]) -> bool:
    return any(
        e.get("type") in ("step_start", "step_finish", "tool_use", "text", "error")
        for e in events
    )


# Copilot's JSONL schema is not documented. These dotted kinds follow the
# Copilot SDK session events; anything else is rendered as raw JSON.
_COPILOT_PREFIXES = ("session.", "assistant.", "tool.", "user.")
# Streaming fragments and lifecycle markers that carry nothing a transcript
# needs (the complete message/tool records repeat their content).
COPILOT_QUIET_KINDS = frozenset(
    (
        "assistant.message_delta",
        "assistant.reasoning_delta",
        "assistant.turn_start",
        "assistant.turn_end",
        "assistant.usage",
        "session.idle",
        "session.shutdown",
        "tool.execution_partial_result",
        "tool.execution_progress",
    )
)
COPILOT_ERROR_KINDS = frozenset(("error", "session.error"))


def _has_copilot_events(events: list[dict]) -> bool:
    return any(
        isinstance(e.get("type"), str) and e["type"].startswith(_COPILOT_PREFIXES)
        for e in events
    )


def copilot_payload(event: dict) -> dict:
    """Return the record's payload: its ``data`` object, or the record itself."""
    data = event.get("data")
    return data if isinstance(data, dict) else event


def copilot_error_message(event: dict) -> str:
    payload = copilot_payload(event)
    for value in (payload.get("message"), payload.get("error"), event.get("message")):
        if isinstance(value, dict):
            value = value.get("message")
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def render_copilot_markdown(events: list[dict]) -> str:
    parts: list[str] = ["# Copilot session transcript", ""]
    for event in events:
        parts.extend(_render_copilot_event(event))
    text = "\n".join(parts)
    while "\n\n\n" in text:
        text = text.replace("\n\n\n", "\n\n")
    return text.strip() + "\n"


def _render_copilot_event(event: dict) -> list[str]:
    """Render one Copilot record; never raises, unknown kinds become raw JSON."""
    try:
        return _render_copilot_known(event)
    except Exception:  # noqa: BLE001 - defensive: schema is undocumented
        return _render_raw_json(event)


def _render_copilot_known(event: dict) -> list[str]:
    etype = event.get("type")
    payload = copilot_payload(event)
    if etype in COPILOT_QUIET_KINDS or etype == "user.message":
        return []
    if etype == "session.start":
        rows = []
        for key, label in (("sessionId", "Session"), ("selectedModel", "Model")):
            value = payload.get(key)
            if isinstance(value, str) and value:
                rows.append(f"- **{label}:** `{value}`")
        return [*rows, "", "---", ""] if rows else []
    if etype in ("assistant.message", "assistant.reasoning"):
        value = payload.get("content")
        if not isinstance(value, str) or not value.strip():
            return []
        if etype == "assistant.reasoning":
            return ["## Assistant (thinking)", "", _blockquote(value.strip()), ""]
        return ["## Assistant", "", value.strip(), ""]
    if etype == "tool.execution_start":
        name = str(payload.get("toolName") or payload.get("name") or "tool")
        return _render_tool_use(name, payload.get("arguments", {}))
    if etype == "tool.execution_complete":
        name = str(payload.get("toolName") or payload.get("name") or "tool")
        failed = payload.get("success") is False or bool(payload.get("error"))
        result = payload.get("result")
        if isinstance(result, dict):
            result = result.get("content", result)
        if failed and not result:
            result = copilot_error_message(event)
        body = result if isinstance(result, str) else _tool_result_text(result)
        return [
            f"### ↳ {name} {'error' if failed else 'result'}",
            "",
            *_code_block(_truncate(body)),
            "",
        ]
    if etype in COPILOT_ERROR_KINDS:
        message = copilot_error_message(event)
        out = ["---", "", "## Result", "", "- **Status:** error", ""]
        return [*out, message, ""] if message else out
    return _render_raw_json(event)


def _render_raw_json(event: object) -> list[str]:
    try:
        rendered = json.dumps(event, ensure_ascii=False, sort_keys=True)
    except (TypeError, ValueError):
        rendered = repr(event)
    return [*_code_block(_truncate(rendered), "json"), ""]


class LiveMarkdown:
    """Translate one agent JSONL record at a time while retaining raw logs."""

    def __init__(self, agent: str):
        self.agent = agent
        self.tool_names: dict[str, str] = {}

    def feed(self, line: str, *, preserve_plain: bool = True) -> str:
        try:
            event = json.loads(line)
        except ValueError:
            return line if preserve_plain else ""
        if not isinstance(event, dict):
            return line if preserve_plain else ""
        parts = self._event(event)
        return "\n".join(parts).strip() + "\n\n" if parts else ""

    def _event(self, event: dict) -> list[str]:
        etype = event.get("type")
        if self.agent == "claude":
            if etype == "assistant":
                return _render_assistant(event, self.tool_names)
            if etype == "user":
                return _render_user(event, self.tool_names)
            if etype == "result":
                return _render_result(event)
        elif self.agent == "codex":
            if etype == "item.completed":
                return _render_codex_item(event.get("item"))
            if etype == "turn.failed":
                return _render_codex_failure(event)
        elif self.agent == "pi" and etype == "message_end":
            message = event.get("message")
            if isinstance(message, dict) and message.get("role") == "assistant":
                return _render_pi_assistant(message)
        elif self.agent == "opencode":
            return _render_opencode_event(event)
        elif self.agent == "agy":
            return _render_agy_event(event)
        elif self.agent == "copilot":
            return _render_copilot_event(event)
        return []


class OpenCodeReply(NamedTuple):
    """The final assistant reply of a headless OpenCode run."""

    text: str
    reason: str | None
    error: str


def _log_events(log_path: Path) -> list[dict]:
    if not log_path.is_file():
        return []
    return _parse_events(generated_files.read_text(log_path, errors="replace"))


def final_pi_assistant_message(log_path: Path) -> dict | None:
    """Return the last completed assistant message from a Pi JSONL log.

    Pi echoes the user prompt as a ``message_end`` event too, so callers that
    check a reply must look at this message rather than search the whole log.
    """
    final = None
    for event in _log_events(log_path):
        if event.get("type") != "message_end":
            continue
        message = event.get("message")
        if isinstance(message, dict) and message.get("role") == "assistant":
            final = message
    return final


def pi_message_text(message: dict) -> str:
    """Return the text content of a Pi message, without thinking blocks."""
    content = message.get("content")
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    return "".join(
        block.get("text", "")
        for block in content
        if isinstance(block, dict) and block.get("type") == "text"
    )


def final_opencode_reply(log_path: Path) -> OpenCodeReply | None:
    """Return the final assistant reply from an OpenCode ``--format json`` log.

    Only text parts of the assistant message that the last ``step_finish``
    event ends count as the reply, so any echoed prompt text is ignored.
    Returns None when the log holds neither a finished step nor an error.
    """
    texts: dict[str, dict[str, str]] = {}
    last_message: str | None = None
    reason: str | None = None
    error = ""
    for event in _log_events(log_path):
        etype = event.get("type")
        part = event.get("part")
        if etype == "text" and isinstance(part, dict):
            message_id, text = part.get("messageID"), part.get("text")
            if isinstance(message_id, str) and isinstance(text, str):
                part_id = str(part.get("id") or len(texts.get(message_id, {})))
                texts.setdefault(message_id, {})[part_id] = text
        elif etype == "step_finish" and isinstance(part, dict):
            message_id = part.get("messageID")
            last_message = message_id if isinstance(message_id, str) else None
            reason = part.get("reason") if isinstance(part.get("reason"), str) else None
        elif etype == "error":
            detail = event.get("error")
            if isinstance(detail, dict):
                data = detail.get("data")
                detail = (
                    (data.get("message") if isinstance(data, dict) else None)
                    or detail.get("message")
                    or detail.get("name")
                    or detail
                )
            error = str(detail)
    if last_message is None and not error:
        return None
    text = "".join(texts.get(last_message, {}).values()) if last_message else ""
    return OpenCodeReply(text, reason, error)


def render_pi_markdown(events: list[dict]) -> str:
    parts: list[str] = ["# Pi session transcript", ""]
    # Pi reports a failed turn only through the last assistant message, so the
    # result section is rendered from whatever the final one says.
    final_assistant: dict = {}
    for event in events:
        etype = event.get("type")
        if etype == "session":
            parts.extend(_render_pi_header(event))
        elif etype == "message_end":
            message = event.get("message")
            if not isinstance(message, dict) or message.get("role") != "assistant":
                continue
            final_assistant = message
            parts.extend(_render_pi_assistant(message))
        elif etype == "tool_execution_start":
            parts.extend(
                _render_tool_use(
                    str(event.get("toolName", "tool")), event.get("args", {})
                )
            )
        elif etype == "tool_execution_end":
            label = "error" if event.get("isError") else "result"
            result = _truncate(_tool_result_text(event.get("result")))
            parts.extend(
                [
                    f"### ↳ {event.get('toolName', 'tool')} {label}",
                    "",
                    *_code_block(result),
                    "",
                ]
            )
    parts.extend(_render_pi_result(final_assistant))
    text = "\n".join(parts)
    while "\n\n\n" in text:
        text = text.replace("\n\n\n", "\n\n")
    return text.strip() + "\n"


def _render_pi_header(event: dict) -> list[str]:
    rows = []
    if event.get("id"):
        rows.append(f"- **Session:** `{event['id']}`")
    if event.get("cwd"):
        rows.append(f"- **Working dir:** `{event['cwd']}`")
    if not rows:
        return []
    return [*rows, "", "---", ""]


def _render_pi_assistant(message: dict) -> list[str]:
    out: list[str] = []
    content = message.get("content")
    for block in content if isinstance(content, list) else []:
        if not isinstance(block, dict):
            continue
        thinking = block.get("type") == "thinking"
        value = block.get("thinking") if thinking else block.get("text")
        if not isinstance(value, str) or not value.strip():
            continue
        label = "Assistant (thinking)" if thinking else "Assistant"
        rendered = _blockquote(value.strip()) if thinking else value.strip()
        out.extend([f"## {label}", "", rendered, ""])
    return out


def _render_pi_result(message: dict) -> list[str]:
    stop_reason = message.get("stopReason")
    if stop_reason not in ("error", "aborted"):
        return []
    out = ["---", "", "## Result", "", f"- **Status:** {stop_reason}", ""]
    error = message.get("errorMessage")
    if isinstance(error, str) and error.strip():
        out.extend([error.strip(), ""])
    return out


def render_markdown(events: list[dict]) -> str:
    parts: list[str] = ["# Claude session transcript", ""]
    tool_names: dict[str, str] = {}

    for event in events:
        etype = event.get("type")
        if etype == "system" and event.get("subtype") == "init":
            parts.extend(_render_init(event))
        elif etype == "assistant":
            parts.extend(_render_assistant(event, tool_names))
        elif etype == "user":
            parts.extend(_render_user(event, tool_names))
        elif etype == "result":
            parts.extend(_render_result(event))

    # Collapse runs of blank lines and guarantee a trailing newline.
    text = "\n".join(parts)
    while "\n\n\n" in text:
        text = text.replace("\n\n\n", "\n\n")
    return text.strip() + "\n"


def render_codex_markdown(events: list[dict]) -> str:
    parts: list[str] = ["# Codex session transcript", ""]

    for event in events:
        etype = event.get("type")
        if etype == "thread.started":
            thread_id = event.get("thread_id")
            if thread_id:
                parts.extend([f"- **Thread:** `{thread_id}`", "", "---", ""])
        elif etype == "item.completed":
            parts.extend(_render_codex_item(event.get("item")))
        elif etype == "turn.failed":
            parts.extend(_render_codex_failure(event))
        elif etype == "turn.completed":
            parts.extend(_render_codex_usage(event.get("usage")))

    text = "\n".join(parts)
    while "\n\n\n" in text:
        text = text.replace("\n\n\n", "\n\n")
    return text.strip() + "\n"


def render_opencode_markdown(events: list[dict]) -> str:
    parts: list[str] = ["# OpenCode session transcript", ""]
    for event in events:
        parts.extend(_render_opencode_event(event))
    text = "\n".join(parts)
    while "\n\n\n" in text:
        text = text.replace("\n\n\n", "\n\n")
    return text.strip() + "\n"


def _render_opencode_event(event: dict) -> list[str]:
    etype = event.get("type")
    part = event.get("part")
    if etype in ("text", "reasoning") and isinstance(part, dict):
        value = part.get("text")
        if isinstance(value, str) and value.strip():
            heading = "Assistant" if etype == "text" else "Assistant (thinking)"
            body = value.strip() if etype == "text" else _blockquote(value.strip())
            return [f"## {heading}", "", body, ""]
    if etype == "tool_use" and isinstance(part, dict):
        name = str(part.get("tool") or "tool")
        state = part.get("state") if isinstance(part.get("state"), dict) else {}
        rendered = json.dumps(
            state.get("input", {}), indent=2, ensure_ascii=False, sort_keys=True
        )
        return [f"### 🔧 {name}", "", *_code_block(_truncate(rendered), "json"), ""]
    if etype == "error":
        error = event.get("error")
        return ["## Result", "", "- **Status:** error", "", str(error), ""]
    return []


def _render_codex_item(item: object) -> list[str]:
    if not isinstance(item, dict):
        return []
    itype = item.get("type")
    if itype == "agent_message":
        text = item.get("text")
        if isinstance(text, str) and text.strip():
            return ["## Assistant", "", text.strip(), ""]
        return []
    if itype == "command_execution":
        out: list[str] = ["### Command", ""]
        command = item.get("command")
        if isinstance(command, str) and command.strip():
            out.extend(_code_block(command.strip(), "sh"))
            out.append("")
        output = item.get("aggregated_output")
        if isinstance(output, str) and output:
            out.extend(
                ["#### Output", "", *_code_block(_truncate(output.rstrip("\n"))), ""]
            )
        exit_code = item.get("exit_code")
        if exit_code is not None:
            out.extend([f"- **Exit code:** {exit_code}", ""])
        return out
    return []


def _render_codex_failure(event: dict) -> list[str]:
    error = event.get("error")
    if isinstance(error, dict):
        message = error.get("message") or error.get("error")
        if isinstance(message, str) and message.strip():
            return [
                "---",
                "",
                "## Result",
                "",
                "- **Status:** error",
                message.strip(),
                "",
            ]
    return ["---", "", "## Result", "", "- **Status:** error", ""]


def _render_codex_usage(usage: object) -> list[str]:
    out = ["---", "", "## Result", ""]
    stats: list[str] = []
    if isinstance(usage, dict):
        for key, label in (
            ("input_tokens", "Input tokens"),
            ("cached_input_tokens", "Cached input tokens"),
            ("output_tokens", "Output tokens"),
            ("reasoning_output_tokens", "Reasoning output tokens"),
        ):
            value = usage.get(key)
            if isinstance(value, int):
                stats.append(f"- **{label}:** {value}")
    if stats:
        out.extend([*stats, ""])
    return out


def _render_init(event: dict) -> list[str]:
    rows = []
    if event.get("session_id"):
        rows.append(f"- **Session:** `{event['session_id']}`")
    if event.get("model"):
        rows.append(f"- **Model:** {event['model']}")
    if event.get("cwd"):
        rows.append(f"- **Working dir:** `{event['cwd']}`")
    if not rows:
        return []
    return [*rows, "", "---", ""]


def _render_assistant(event: dict, tool_names: dict[str, str]) -> list[str]:
    out: list[str] = []
    for block in _content_blocks(event):
        btype = block.get("type")
        if btype == "text":
            text = block.get("text", "").strip()
            if text:
                out.extend(["## Assistant", "", text, ""])
        elif btype == "thinking":
            thinking = block.get("thinking", "").strip()
            if thinking:
                out.extend(["## Assistant (thinking)", "", _blockquote(thinking), ""])
        elif btype == "tool_use":
            name = block.get("name", "tool")
            tool_id = block.get("id", "")
            if tool_id:
                tool_names[tool_id] = name
            out.extend(_render_tool_use(name, block.get("input", {})))
    return out


def _render_tool_use(name: str, tool_input: object) -> list[str]:
    rendered = json.dumps(tool_input, indent=2, ensure_ascii=False, sort_keys=True)
    return [
        f"### 🔧 {name}",
        "",
        *_code_block(_truncate(rendered), "json"),
        "",
    ]


def _render_user(event: dict, tool_names: dict[str, str]) -> list[str]:
    out: list[str] = []
    for block in _content_blocks(event):
        if block.get("type") != "tool_result":
            continue
        name = tool_names.get(block.get("tool_use_id", ""), "tool")
        label = "error" if block.get("is_error") else "result"
        out.extend(
            [
                f"### ↳ {name} {label}",
                "",
                *_code_block(_truncate(_tool_result_text(block.get("content")))),
                "",
            ]
        )
    return out


def _render_result(event: dict) -> list[str]:
    out = ["---", "", "## Result", ""]
    result_text = event.get("result")
    if isinstance(result_text, str) and result_text.strip():
        out.extend([result_text.strip(), ""])
    stats = []
    if event.get("is_error"):
        stats.append("- **Status:** error")
    if isinstance(event.get("duration_ms"), (int, float)):
        stats.append(f"- **Duration:** {event['duration_ms'] / 1000:.1f}s")
    if event.get("num_turns") is not None:
        stats.append(f"- **Turns:** {event['num_turns']}")
    if isinstance(event.get("total_cost_usd"), (int, float)):
        stats.append(f"- **Cost:** ${event['total_cost_usd']:.4f}")
    if stats:
        out.extend([*stats, ""])
    return out


def _content_blocks(event: dict) -> list[dict]:
    message = event.get("message")
    if not isinstance(message, dict):
        return []
    content = message.get("content")
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    if isinstance(content, list):
        return [b for b in content if isinstance(b, dict)]
    return []


def _tool_result_text(content: object) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        chunks = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                chunks.append(block.get("text", ""))
            elif isinstance(block, dict):
                chunks.append(f"[{block.get('type', 'content')}]")
        return "\n".join(chunks)
    return str(content)


def _code_block(text: str, info: str = "") -> list[str]:
    """Wrap text in a fence longer than any backtick run it contains.

    A fenced block is closed by the first line holding at least as many
    backticks as its opening fence, so tool output containing ``` would
    otherwise break out and inject arbitrary Markdown/HTML into the sidecar.
    Size the fence to one more backtick than the longest run in the body.
    """
    longest = 0
    run = 0
    for ch in text:
        if ch == "`":
            run += 1
            longest = max(longest, run)
        else:
            run = 0
    fence = "`" * max(3, longest + 1)
    return [f"{fence}{info}", text, fence]


def _blockquote(text: str) -> str:
    return "\n".join(f"> {line}" if line else ">" for line in text.splitlines())


def _truncate(text: str) -> str:
    if len(text) <= _MAX_BLOCK_CHARS:
        return text
    omitted = len(text) - _MAX_BLOCK_CHARS
    return text[:_MAX_BLOCK_CHARS] + f"\n… ({omitted} more characters truncated)"
