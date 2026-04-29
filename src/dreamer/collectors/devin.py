"""Collector for Devin CLI session transcripts.

Devin stores sessions in a SQLite database at::

    ~/.local/share/devin/cli/sessions.db

Because the schema is undocumented and may change between versions, this
collector discovers tables and columns dynamically and degrades gracefully
when expected structures are missing.
"""

from __future__ import annotations

import logging
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from .base import SessionCollector, SessionData, SessionMessage

logger = logging.getLogger(__name__)

_TOOL_RESULT_MAX_LEN = 500

# Candidate column names we'll probe for when reading session data.
_SESSION_TABLE_CANDIDATES = ["sessions", "session", "conversations", "chats"]
_MESSAGE_TABLE_CANDIDATES = ["messages", "message", "events", "turns"]

_ID_COLUMN_CANDIDATES = ["id", "session_id", "sessionId", "uuid"]
_CONTENT_COLUMN_CANDIDATES = ["content", "text", "body", "message", "data"]
_ROLE_COLUMN_CANDIDATES = ["role", "sender", "author", "type"]
_TIMESTAMP_COLUMN_CANDIDATES = [
    "timestamp", "created_at", "createdAt", "time", "date", "ts",
]
_PROJECT_COLUMN_CANDIDATES = ["project", "project_name", "workspace", "repo"]
_MODEL_COLUMN_CANDIDATES = ["model", "model_name", "llm_model"]


# ---------------------------------------------------------------------------
# Schema introspection helpers
# ---------------------------------------------------------------------------

def _get_tables(conn: sqlite3.Connection) -> list[str]:
    """Return all user table names in the database."""
    cursor = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
    )
    return [row[0] for row in cursor.fetchall()]


def _get_columns(conn: sqlite3.Connection, table: str) -> list[str]:
    """Return column names for *table*."""
    cursor = conn.execute(f"PRAGMA table_info([{table}])")  # noqa: S608
    return [row[1] for row in cursor.fetchall()]


def _find_table(tables: list[str], candidates: list[str]) -> str | None:
    """Return the first table whose name matches a candidate (case-insensitive)."""
    lower_tables = {t.lower(): t for t in tables}
    for candidate in candidates:
        if candidate.lower() in lower_tables:
            return lower_tables[candidate.lower()]
    return None


def _find_column(columns: list[str], candidates: list[str]) -> str | None:
    """Return the first column whose name matches a candidate (case-insensitive)."""
    lower_cols = {c.lower(): c for c in columns}
    for candidate in candidates:
        if candidate.lower() in lower_cols:
            return lower_cols[candidate.lower()]
    return None


# ---------------------------------------------------------------------------
# Timestamp parsing
# ---------------------------------------------------------------------------

def _parse_ts(value: str | int | float | None) -> datetime | None:
    """Best-effort conversion of an unknown timestamp representation."""
    if value is None:
        return None

    # Numeric – epoch seconds or milliseconds.
    if isinstance(value, (int, float)):
        try:
            # If the number is implausibly large for seconds, assume ms.
            if value > 1e12:
                return datetime.fromtimestamp(value / 1000.0, tz=timezone.utc)
            return datetime.fromtimestamp(value, tz=timezone.utc)
        except (OSError, OverflowError, ValueError):
            return None

    # String – try ISO-8601 first, then some common variations.
    if isinstance(value, str):
        for fmt_func in (
            lambda s: datetime.fromisoformat(s.replace("Z", "+00:00")),
            lambda s: datetime.strptime(s, "%Y-%m-%d %H:%M:%S"),
        ):
            try:
                dt = fmt_func(value)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                return dt
            except (ValueError, TypeError):
                continue

    return None


# ---------------------------------------------------------------------------
# Message extraction
# ---------------------------------------------------------------------------

def _rows_to_messages(
    rows: list[dict],
    *,
    content_col: str,
    role_col: str | None,
    ts_col: str | None,
) -> list[SessionMessage]:
    """Convert raw DB rows into ``SessionMessage`` instances."""
    messages: list[SessionMessage] = []

    for row in rows:
        raw_content = row.get(content_col, "")
        if not raw_content:
            continue

        # Content might be JSON-encoded.
        text: str
        if isinstance(raw_content, str) and raw_content.startswith(("{", "[")):
            try:
                parsed = __import__("json").loads(raw_content)
                if isinstance(parsed, str):
                    text = parsed
                elif isinstance(parsed, dict):
                    text = parsed.get("text") or parsed.get("content") or str(parsed)
                elif isinstance(parsed, list):
                    parts = []
                    for item in parsed:
                        if isinstance(item, str):
                            parts.append(item)
                        elif isinstance(item, dict):
                            parts.append(
                                item.get("text") or item.get("content") or ""
                            )
                    text = "\n".join(p for p in parts if p)
                else:
                    text = str(parsed)
            except (ValueError, TypeError):
                text = str(raw_content)
        else:
            text = str(raw_content)

        if not text.strip():
            continue

        role = "unknown"
        if role_col and role_col in row:
            role = str(row[role_col]).lower()

        # Truncate tool results.
        if role in ("tool", "tool_result", "function") and len(text) > _TOOL_RESULT_MAX_LEN:
            text = text[:_TOOL_RESULT_MAX_LEN] + "… (truncated)"

        timestamp = _parse_ts(row.get(ts_col)) if ts_col and ts_col in row else None

        messages.append(
            SessionMessage(
                role=role,
                content=text,
                tool_name=None,
                tool_call_id=None,
                timestamp=timestamp,
            )
        )

    return messages


# ---------------------------------------------------------------------------
# Collector
# ---------------------------------------------------------------------------

class DevinCollector(SessionCollector):
    """Collect session transcripts from the Devin CLI SQLite database."""

    def __init__(
        self,
        sessions_db: str = "~/.local/share/devin/cli/sessions.db",
    ) -> None:
        self.db_path = Path(sessions_db).expanduser()

    def collect(
        self,
        since: datetime | None = None,
    ) -> list[SessionData]:
        """Return sessions from the Devin database.

        The schema is discovered dynamically; if expected tables or columns
        are missing the collector logs a warning and returns an empty list
        rather than crashing.
        """
        if not self.db_path.is_file():
            logger.info("Devin database not found: %s", self.db_path)
            return []

        try:
            conn = sqlite3.connect(
                f"file:{self.db_path}?mode=ro", uri=True,
            )
            conn.row_factory = sqlite3.Row
        except sqlite3.Error as exc:
            logger.warning("Cannot open Devin database %s: %s", self.db_path, exc)
            return []

        try:
            return self._collect_from(conn, since=since)
        except Exception:
            logger.exception("Unexpected error reading Devin database")
            return []
        finally:
            conn.close()

    # ------------------------------------------------------------------

    def _collect_from(
        self,
        conn: sqlite3.Connection,
        *,
        since: datetime | None,
    ) -> list[SessionData]:
        tables = _get_tables(conn)
        if not tables:
            logger.warning("Devin database has no tables")
            return []

        logger.debug("Devin DB tables: %s", tables)

        # ------------------------------------------------------------------
        # Strategy A: separate sessions + messages tables
        # ------------------------------------------------------------------
        session_table = _find_table(tables, _SESSION_TABLE_CANDIDATES)
        message_table = _find_table(tables, _MESSAGE_TABLE_CANDIDATES)

        if message_table:
            return self._collect_with_messages_table(
                conn,
                session_table=session_table,
                message_table=message_table,
                since=since,
            )

        # ------------------------------------------------------------------
        # Strategy B: everything in one table (session_table only)
        # ------------------------------------------------------------------
        if session_table:
            return self._collect_single_table(
                conn, table=session_table, since=since,
            )

        # ------------------------------------------------------------------
        # Strategy C: try every table and see if any has content-like columns
        # ------------------------------------------------------------------
        for table in tables:
            cols = _get_columns(conn, table)
            if _find_column(cols, _CONTENT_COLUMN_CANDIDATES):
                logger.info(
                    "Devin: falling back to table %r (has content column)", table,
                )
                return self._collect_single_table(
                    conn, table=table, since=since,
                )

        logger.warning(
            "Devin database: could not identify a suitable table among %s",
            tables,
        )
        return []

    # ------------------------------------------------------------------
    # Strategy A
    # ------------------------------------------------------------------

    def _collect_with_messages_table(
        self,
        conn: sqlite3.Connection,
        *,
        session_table: str | None,
        message_table: str,
        since: datetime | None,
    ) -> list[SessionData]:
        msg_cols = _get_columns(conn, message_table)
        content_col = _find_column(msg_cols, _CONTENT_COLUMN_CANDIDATES)
        if not content_col:
            logger.warning(
                "Devin messages table %r has no content column (cols: %s)",
                message_table, msg_cols,
            )
            return []

        role_col = _find_column(msg_cols, _ROLE_COLUMN_CANDIDATES)
        ts_col = _find_column(msg_cols, _TIMESTAMP_COLUMN_CANDIDATES)

        # Find a column that links messages → sessions.
        session_fk = _find_column(msg_cols, ["session_id", "sessionId", "session", "chat_id"])

        # -- Session metadata (optional) --
        session_meta: dict[str, dict] = {}
        sess_ts_col: str | None = None
        sess_id_col: str | None = None

        if session_table:
            sess_cols = _get_columns(conn, session_table)
            sess_id_col = _find_column(sess_cols, _ID_COLUMN_CANDIDATES)
            sess_ts_col = _find_column(sess_cols, _TIMESTAMP_COLUMN_CANDIDATES)
            project_col = _find_column(sess_cols, _PROJECT_COLUMN_CANDIDATES)
            model_col = _find_column(sess_cols, _MODEL_COLUMN_CANDIDATES)

            try:
                for row in conn.execute(f"SELECT * FROM [{session_table}]"):  # noqa: S608
                    row_dict = dict(row)
                    sid = str(row_dict.get(sess_id_col, "")) if sess_id_col else None
                    if sid:
                        session_meta[sid] = {
                            "project": row_dict.get(project_col) if project_col else None,
                            "model": row_dict.get(model_col) if model_col else None,
                            "ts": row_dict.get(sess_ts_col) if sess_ts_col else None,
                        }
            except sqlite3.Error as exc:
                logger.warning("Error reading session metadata: %s", exc)

        # -- Apply time filter at the SQL level if possible --
        where_clause = ""
        params: list[object] = []
        if since is not None and ts_col:
            since_aware = (
                since if since.tzinfo is not None
                else since.replace(tzinfo=timezone.utc)
            )
            # Try both epoch and ISO representations.
            where_clause = f" WHERE [{ts_col}] >= ? OR [{ts_col}] >= ?"
            params = [since_aware.timestamp(), since_aware.isoformat()]

        query = f"SELECT * FROM [{message_table}]{where_clause} ORDER BY rowid"  # noqa: S608
        try:
            rows = [dict(r) for r in conn.execute(query, params)]
        except sqlite3.Error as exc:
            logger.warning("Error querying messages: %s", exc)
            return []

        # Group by session.
        grouped: dict[str, list[dict]] = {}
        for row in rows:
            sid = str(row.get(session_fk, "default")) if session_fk else "default"
            grouped.setdefault(sid, []).append(row)

        sessions: list[SessionData] = []
        for sid, msg_rows in grouped.items():
            messages = _rows_to_messages(
                msg_rows, content_col=content_col, role_col=role_col, ts_col=ts_col,
            )
            if not messages:
                continue

            meta = session_meta.get(sid, {})

            # Apply since filter on session-level timestamp as well.
            if since is not None and meta.get("ts"):
                sess_dt = _parse_ts(meta["ts"])
                since_aware = (
                    since if since.tzinfo is not None
                    else since.replace(tzinfo=timezone.utc)
                )
                if sess_dt and sess_dt < since_aware:
                    continue

            sessions.append(
                SessionData(
                    source="devin",
                    session_id=sid,
                    project=meta.get("project"),
                    messages=messages,
                    started_at=messages[0].timestamp,
                    ended_at=messages[-1].timestamp,
                    model=meta.get("model"),
                    provider="devin",
                    metadata={},
                )
            )

        logger.info("Devin: collected %d session(s)", len(sessions))
        return sessions

    # ------------------------------------------------------------------
    # Strategy B / C – single table
    # ------------------------------------------------------------------

    def _collect_single_table(
        self,
        conn: sqlite3.Connection,
        *,
        table: str,
        since: datetime | None,
    ) -> list[SessionData]:
        cols = _get_columns(conn, table)
        content_col = _find_column(cols, _CONTENT_COLUMN_CANDIDATES)
        if not content_col:
            logger.warning(
                "Devin table %r has no content column (cols: %s)", table, cols,
            )
            return []

        id_col = _find_column(cols, _ID_COLUMN_CANDIDATES)
        role_col = _find_column(cols, _ROLE_COLUMN_CANDIDATES)
        ts_col = _find_column(cols, _TIMESTAMP_COLUMN_CANDIDATES)
        project_col = _find_column(cols, _PROJECT_COLUMN_CANDIDATES)
        model_col = _find_column(cols, _MODEL_COLUMN_CANDIDATES)

        where_clause = ""
        params: list[object] = []
        if since is not None and ts_col:
            since_aware = (
                since if since.tzinfo is not None
                else since.replace(tzinfo=timezone.utc)
            )
            where_clause = f" WHERE [{ts_col}] >= ? OR [{ts_col}] >= ?"
            params = [since_aware.timestamp(), since_aware.isoformat()]

        query = f"SELECT * FROM [{table}]{where_clause} ORDER BY rowid"  # noqa: S608
        try:
            rows = [dict(r) for r in conn.execute(query, params)]
        except sqlite3.Error as exc:
            logger.warning("Error querying table %r: %s", table, exc)
            return []

        sessions: list[SessionData] = []
        for i, row in enumerate(rows):
            messages = _rows_to_messages(
                [row], content_col=content_col, role_col=role_col, ts_col=ts_col,
            )
            if not messages:
                continue

            session_id = str(row.get(id_col, f"row-{i}")) if id_col else f"row-{i}"

            sessions.append(
                SessionData(
                    source="devin",
                    session_id=session_id,
                    project=row.get(project_col) if project_col else None,
                    messages=messages,
                    started_at=messages[0].timestamp,
                    ended_at=messages[-1].timestamp,
                    model=row.get(model_col) if model_col else None,
                    provider="devin",
                    metadata={},
                )
            )

        logger.info("Devin: collected %d session(s) from table %r", len(sessions), table)
        return sessions
