"""Collector for OpenClaw agent session transcripts.

OpenClaw stores sessions as JSONL files at::

    ~/.openclaw/agents/<agentId>/sessions/<sessionId>.jsonl

Each line is a JSON object representing a message in the conversation with
fields for role, content (as an array of typed blocks), model, provider, etc.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path

from .base import SessionCollector, SessionData, SessionMessage

logger = logging.getLogger(__name__)

# Content blocks longer than this (in characters) are truncated.
_TOOL_RESULT_MAX_LEN = 500


def _parse_iso(ts: str | None) -> datetime | None:
    """Parse an ISO-8601 timestamp string, returning *None* on failure."""
    if not ts:
        return None
    try:
        # Python 3.11+ handles the trailing "Z" natively via fromisoformat.
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None


def _extract_text_content(content: list[dict] | str | None, *, role: str) -> str:
    """Flatten a content array into a single plain-text string.

    * For *assistant* messages: text blocks are kept; ``thinking`` blocks are
      skipped (too verbose); ``toolCall`` / ``tool_use`` blocks emit a short
      placeholder so the reader knows a tool was invoked.
    * For *toolResult* / *tool_result* messages: text is truncated to
      ``_TOOL_RESULT_MAX_LEN`` characters.
    * For *user* messages: all text blocks are concatenated.
    """
    if content is None:
        return ""
    if isinstance(content, str):
        text = content
        if role in ("toolResult", "tool_result") and len(text) > _TOOL_RESULT_MAX_LEN:
            return text[:_TOOL_RESULT_MAX_LEN] + "… (truncated)"
        return text

    parts: list[str] = []
    for block in content:
        if not isinstance(block, dict):
            continue
        block_type = block.get("type", "")

        # Skip thinking blocks – they're extremely verbose and rarely useful
        # for downstream summarisation.
        if block_type == "thinking":
            continue

        # Binary / image content – nothing useful to extract.
        if block_type in ("image", "binary"):
            continue

        if block_type == "text":
            text = block.get("text", "")
            if role in ("toolResult", "tool_result") and len(text) > _TOOL_RESULT_MAX_LEN:
                text = text[:_TOOL_RESULT_MAX_LEN] + "… (truncated)"
            parts.append(text)
        elif block_type in ("toolCall", "tool_use"):
            name = block.get("name", "unknown")
            parts.append(f"[tool_call: {name}]")
        elif block_type == "tool_result":
            inner = block.get("content", "")
            if isinstance(inner, str):
                if len(inner) > _TOOL_RESULT_MAX_LEN:
                    inner = inner[:_TOOL_RESULT_MAX_LEN] + "… (truncated)"
                parts.append(inner)
            elif isinstance(inner, list):
                parts.append(_extract_text_content(inner, role="toolResult"))

    return "\n".join(parts)


def _normalise_role(raw_role: str) -> str:
    """Map OpenClaw role names to canonical roles."""
    mapping = {
        "assistant": "assistant",
        "user": "user",
        "human": "user",
        "toolResult": "tool",
        "tool_result": "tool",
        "tool": "tool",
        "system": "system",
    }
    return mapping.get(raw_role, raw_role)


def _parse_session_file(path: Path) -> SessionData | None:
    """Parse a single OpenClaw JSONL session file into a `SessionData`."""
    messages: list[SessionMessage] = []
    model: str | None = None
    provider: str | None = None

    try:
        raw_lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        logger.warning("Cannot read %s: %s", path, exc)
        return None

    for lineno, line in enumerate(raw_lines, start=1):
        line = line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError as exc:
            logger.debug("Skipping malformed JSON at %s:%d – %s", path, lineno, exc)
            continue

        if entry.get("type") != "message":
            continue

        msg = entry.get("message")
        if not isinstance(msg, dict):
            continue

        raw_role = msg.get("role", "")
        content_raw = msg.get("content")
        timestamp = _parse_iso(entry.get("timestamp"))

        role = _normalise_role(raw_role)
        content = _extract_text_content(content_raw, role=raw_role)

        # Extract tool metadata.
        tool_name: str | None = None
        tool_call_id: str | None = None

        if raw_role in ("toolResult", "tool_result"):
            tool_name = msg.get("toolName") or msg.get("tool_name")
            tool_call_id = msg.get("toolCallId") or msg.get("tool_use_id")

        # Grab model / provider from assistant messages (first wins).
        if raw_role == "assistant":
            if model is None:
                model = msg.get("model")
            if provider is None:
                provider = msg.get("provider") or msg.get("api")

        if not content and not tool_name:
            continue

        messages.append(
            SessionMessage(
                role=role,
                content=content,
                tool_name=tool_name,
                tool_call_id=tool_call_id,
                timestamp=timestamp,
            )
        )

    if not messages:
        return None

    # Derive identifiers from the path:
    #   …/<agentId>/sessions/<sessionId>.jsonl
    session_id = path.stem
    agent_id: str | None = None
    try:
        # parent = sessions/, parent.parent = <agentId>/
        agent_id = path.parent.parent.name
    except (IndexError, AttributeError):
        pass

    started_at = messages[0].timestamp
    ended_at = messages[-1].timestamp

    return SessionData(
        source="openclaw",
        session_id=session_id,
        project=agent_id,
        messages=messages,
        started_at=started_at,
        ended_at=ended_at,
        model=model,
        provider=provider,
        metadata={"agent_id": agent_id} if agent_id else {},
    )


class OpenClawCollector(SessionCollector):
    """Collect session transcripts from the OpenClaw agent framework."""

    def __init__(self, sessions_dir: str = "~/.openclaw/agents") -> None:
        self.sessions_dir = Path(sessions_dir).expanduser()

    # ------------------------------------------------------------------
    # SessionCollector interface
    # ------------------------------------------------------------------

    def collect(
        self,
        since: datetime | None = None,
    ) -> list[SessionData]:
        """Return sessions modified after *since* (or all if *since* is None).

        Skips backup (``*.bak``), reset (``*.reset.*``), and trajectory
        (``*.trajectory*``) files.
        """
        if not self.sessions_dir.is_dir():
            logger.info(
                "OpenClaw sessions directory does not exist: %s",
                self.sessions_dir,
            )
            return []

        sessions: list[SessionData] = []

        for jsonl_path in sorted(self.sessions_dir.rglob("*.jsonl")):
            # Skip non-session artefacts.
            name = jsonl_path.name
            if name.endswith(".bak"):
                continue
            if ".reset." in name:
                continue
            if ".trajectory" in name:
                continue

            # Filter by modification time.
            if since is not None:
                mtime = datetime.fromtimestamp(
                    jsonl_path.stat().st_mtime, tz=timezone.utc
                )
                since_aware = (
                    since if since.tzinfo is not None
                    else since.replace(tzinfo=timezone.utc)
                )
                if mtime < since_aware:
                    continue

            session = _parse_session_file(jsonl_path)
            if session is not None:
                sessions.append(session)

        logger.info(
            "OpenClaw: collected %d session(s) from %s",
            len(sessions),
            self.sessions_dir,
        )
        return sessions
