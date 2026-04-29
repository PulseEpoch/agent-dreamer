"""Collector for Claude Code session transcripts.

Claude Code stores session data in two places:

* **History index** – ``~/.claude/history.jsonl`` with one JSON object per
  line containing ``sessionId``, ``project``, ``display``, and ``timestamp``.
* **Session JSONL** – ``~/.claude/projects/<project-slug>/<session-id>.jsonl``
  where each line is a message record with a content array similar to the
  Anthropic messages API format.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path

from .base import SessionCollector, SessionData, SessionMessage

logger = logging.getLogger(__name__)

_TOOL_RESULT_MAX_LEN = 500

# Claude JSONL entry types that are metadata, not conversation messages.
_SKIP_ENTRY_TYPES = frozenset({
    "mode", "file-history-snapshot", "attribution-snapshot",
    "last-prompt", "summary", "config",
})


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _parse_iso(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None


def _epoch_ms_to_dt(ms: int | float | None) -> datetime | None:
    """Convert a millisecond-precision Unix epoch to a tz-aware datetime."""
    if ms is None:
        return None
    try:
        return datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc)
    except (OSError, OverflowError, ValueError):
        return None


def _project_to_slug(project_path: str) -> str:
    """Encode a project path the same way Claude Code does.

    Claude replaces ``/`` and ``.`` with ``-``::

        /Volumes/data/project/foo  →  -Volumes-data-project-foo
        /Users/jerry/.openclaw     →  -Users-jerry--openclaw
    """
    return project_path.replace("/", "-").replace(".", "-")


def _extract_text_content(content: list[dict] | str | None, *, role: str) -> str:
    """Flatten a Claude content array into plain text."""
    if content is None:
        return ""
    if isinstance(content, str):
        text = content
        if role in ("tool_result", "tool") and len(text) > _TOOL_RESULT_MAX_LEN:
            return text[:_TOOL_RESULT_MAX_LEN] + "… (truncated)"
        return text

    parts: list[str] = []
    for block in content:
        if not isinstance(block, dict):
            continue

        block_type = block.get("type", "")

        if block_type == "thinking":
            continue

        if block_type in ("image", "binary"):
            continue

        if block_type == "text":
            text = block.get("text", "")
            if role in ("tool_result", "tool") and len(text) > _TOOL_RESULT_MAX_LEN:
                text = text[:_TOOL_RESULT_MAX_LEN] + "… (truncated)"
            parts.append(text)
        elif block_type == "tool_use":
            name = block.get("name", "unknown")
            parts.append(f"[tool_call: {name}]")
        elif block_type == "tool_result":
            inner = block.get("content", "")
            if isinstance(inner, str):
                if len(inner) > _TOOL_RESULT_MAX_LEN:
                    inner = inner[:_TOOL_RESULT_MAX_LEN] + "… (truncated)"
                parts.append(inner)
            elif isinstance(inner, list):
                parts.append(_extract_text_content(inner, role="tool_result"))

    return "\n".join(parts)


def _normalise_role(raw_role: str) -> str:
    mapping = {
        "assistant": "assistant",
        "user": "user",
        "human": "user",
        "tool_result": "tool",
        "tool": "tool",
        "system": "system",
    }
    return mapping.get(raw_role, raw_role)


# ---------------------------------------------------------------------------
# History index
# ---------------------------------------------------------------------------

def _load_history(history_file: Path) -> list[dict]:
    """Load the ``history.jsonl`` index and return parsed entries."""
    entries: list[dict] = []
    if not history_file.is_file():
        logger.debug("Claude history file not found: %s", history_file)
        return entries

    try:
        for lineno, line in enumerate(
            history_file.read_text(encoding="utf-8").splitlines(), start=1
        ):
            line = line.strip()
            if not line:
                continue
            try:
                entries.append(json.loads(line))
            except json.JSONDecodeError as exc:
                logger.debug(
                    "Skipping malformed JSON in history at %s:%d – %s",
                    history_file, lineno, exc,
                )
    except OSError as exc:
        logger.warning("Cannot read history file %s: %s", history_file, exc)

    return entries


# ---------------------------------------------------------------------------
# Session parser
# ---------------------------------------------------------------------------

def _parse_session_file(
    path: Path,
    *,
    project: str | None = None,
) -> SessionData | None:
    """Parse a single Claude session JSONL file."""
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

        # Claude session files may wrap message in a "message" key or be
        # the message directly.  Handle both.
        msg = entry.get("message", entry) if isinstance(entry, dict) else entry
        if not isinstance(msg, dict):
            continue

        # Skip non-message entries (metadata like mode, snapshots, etc.).
        entry_type = entry.get("type") if isinstance(entry, dict) else None
        if entry_type in _SKIP_ENTRY_TYPES:
            continue

        raw_role = msg.get("role", "")
        if not raw_role:
            continue

        content_raw = msg.get("content")
        timestamp = _parse_iso(
            entry.get("timestamp") if isinstance(entry.get("timestamp"), str)
            else None
        )
        # Some Claude entries use epoch-ms timestamps.
        if timestamp is None and isinstance(entry.get("timestamp"), (int, float)):
            timestamp = _epoch_ms_to_dt(entry["timestamp"])

        role = _normalise_role(raw_role)
        content = _extract_text_content(content_raw, role=raw_role)

        tool_name: str | None = None
        tool_call_id: str | None = None

        if raw_role == "tool_result":
            tool_call_id = msg.get("tool_use_id")
        # For tool_use content blocks we already embed the name in the text.
        # But if the top-level message itself carries tool metadata:
        if "tool_name" in msg:
            tool_name = msg["tool_name"]

        # Extract tool info from content blocks for richer metadata.
        if isinstance(content_raw, list):
            for block in content_raw:
                if isinstance(block, dict):
                    if block.get("type") == "tool_use" and tool_name is None:
                        tool_name = block.get("name")
                    if block.get("type") == "tool_result" and tool_call_id is None:
                        tool_call_id = block.get("tool_use_id")

        # Model / provider from assistant messages.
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

    session_id = path.stem

    started_at = messages[0].timestamp
    ended_at = messages[-1].timestamp

    return SessionData(
        source="claude",
        session_id=session_id,
        project=project,
        messages=messages,
        started_at=started_at,
        ended_at=ended_at,
        model=model,
        provider=provider or "anthropic",
        metadata={},
    )


# ---------------------------------------------------------------------------
# Collector
# ---------------------------------------------------------------------------

class ClaudeCollector(SessionCollector):
    """Collect session transcripts from Claude Code."""

    def __init__(
        self,
        projects_dir: str = "~/.claude/projects",
        history_file: str = "~/.claude/history.jsonl",
    ) -> None:
        self.projects_dir = Path(projects_dir).expanduser()
        self.history_file = Path(history_file).expanduser()

    def collect(
        self,
        since: datetime | None = None,
    ) -> list[SessionData]:
        """Return sessions newer than *since* (or all if *since* is None)."""
        sessions: list[SessionData] = []

        # Build a lookup of session metadata from the history index.
        history_entries = _load_history(self.history_file)
        history_by_id: dict[str, dict] = {}
        for entry in history_entries:
            sid = entry.get("sessionId")
            if sid:
                history_by_id[sid] = entry

        # Build a slug-to-project reverse map from the authoritative history
        # data.  The slug encoding (replace / and . with -) is lossy, so we
        # cannot reliably reverse it; the history.jsonl project field is the
        # source of truth.
        slug_to_project: dict[str, str] = {}
        for entry in history_entries:
            project_path = entry.get("project")
            if project_path:
                slug = _project_to_slug(project_path)
                slug_to_project[slug] = project_path

        if not self.projects_dir.is_dir():
            logger.info(
                "Claude projects directory does not exist: %s",
                self.projects_dir,
            )
            return sessions

        # since-aware comparison helper.
        since_aware: datetime | None = None
        if since is not None:
            since_aware = (
                since if since.tzinfo is not None
                else since.replace(tzinfo=timezone.utc)
            )

        # Only match .jsonl files directly under <project-slug>/ directories
        # (depth=2).  This excludes subagent transcripts that live in deeper
        # paths like <project-slug>/<session-id>/subagents/*.jsonl.
        for jsonl_path in sorted(self.projects_dir.glob("*/*.jsonl")):
            # Filter by modification time.
            if since_aware is not None:
                mtime = datetime.fromtimestamp(
                    jsonl_path.stat().st_mtime, tz=timezone.utc
                )
                if mtime < since_aware:
                    continue

            session_id = jsonl_path.stem
            hist = history_by_id.get(session_id, {})

            # Also filter by history timestamp if available.
            if since_aware is not None and "timestamp" in hist:
                hist_dt = _epoch_ms_to_dt(hist["timestamp"])
                if hist_dt is not None and hist_dt < since_aware:
                    continue

            # Resolve the project path: prefer history, fall back to the
            # slug reverse map built from history data.
            dir_slug = jsonl_path.parent.name
            project = (
                hist.get("project")
                or slug_to_project.get(dir_slug)
                or dir_slug
            )

            session = _parse_session_file(jsonl_path, project=project)
            if session is not None:
                sessions.append(session)

        logger.info(
            "Claude: collected %d session(s) from %s",
            len(sessions),
            self.projects_dir,
        )
        return sessions
