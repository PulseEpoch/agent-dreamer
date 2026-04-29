"""State tracking for the Dreamer daemon.

Persists which sessions have been processed to avoid re-analysis on
subsequent runs. State is stored as a single JSON file.
"""

from __future__ import annotations

import json
import logging
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

log = logging.getLogger(__name__)


class RunRecord(BaseModel):
    """Record of a single dream run."""

    timestamp: str
    sessions_processed: int = 0
    facts_found: int = 0
    skills_created: int = 0
    files_written: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    duration_seconds: float = 0.0


class DreamerState(BaseModel):
    """Persistent state for the Dreamer daemon."""

    processed_sessions: dict[str, str] = Field(default_factory=dict)
    """Map of session_id -> ISO timestamp when it was processed."""

    last_run: str | None = None
    """ISO timestamp of the last successful dream run."""

    run_history: list[RunRecord] = Field(default_factory=list)
    """Recent run records (capped at 30)."""

    version: int = 1


_MAX_HISTORY = 30


class StateManager:
    """Load, query, and save dreamer state."""

    def __init__(self, state_file: str | Path = "~/.openclaw/dreamer-state.json"):
        self.state_file = Path(state_file).expanduser()
        self._state: DreamerState | None = None

    @property
    def state(self) -> DreamerState:
        if self._state is None:
            self._state = self._load()
        return self._state

    def is_processed(self, session_id: str) -> bool:
        """Check whether a session has already been processed."""
        return session_id in self.state.processed_sessions

    def mark_processed(self, session_id: str) -> None:
        """Mark a session as processed with the current timestamp."""
        now = datetime.now(timezone.utc).isoformat()
        self.state.processed_sessions[session_id] = now

    def record_run(self, record: RunRecord) -> None:
        """Append a run record and update last_run timestamp."""
        self.state.last_run = record.timestamp
        self.state.run_history.append(record)
        # Cap history
        if len(self.state.run_history) > _MAX_HISTORY:
            self.state.run_history = self.state.run_history[-_MAX_HISTORY:]

    def prune_old_sessions(self, max_age_days: int = 30) -> int:
        """Remove session entries older than *max_age_days*. Returns count removed."""
        cutoff = datetime.now(timezone.utc).timestamp() - (max_age_days * 86400)
        to_remove = []
        for sid, ts_str in self.state.processed_sessions.items():
            try:
                ts = datetime.fromisoformat(ts_str).timestamp()
                if ts < cutoff:
                    to_remove.append(sid)
            except (ValueError, TypeError):
                to_remove.append(sid)

        for sid in to_remove:
            del self.state.processed_sessions[sid]

        if to_remove:
            log.info("Pruned %d old session entries from state", len(to_remove))
        return len(to_remove)

    def save(self) -> None:
        """Persist state to disk atomically."""
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_file.with_suffix(".tmp")
        try:
            tmp.write_text(
                self.state.model_dump_json(indent=2),
                encoding="utf-8",
            )
            tmp.replace(self.state_file)
            log.debug("State saved to %s", self.state_file)
        except Exception:
            if tmp.exists():
                tmp.unlink()
            raise

    def _load(self) -> DreamerState:
        """Load state from disk, returning defaults if the file is missing or corrupt."""
        if not self.state_file.exists():
            log.info("No existing state file; starting fresh")
            return DreamerState()
        try:
            data = json.loads(self.state_file.read_text(encoding="utf-8"))
            return DreamerState.model_validate(data)
        except Exception as exc:
            log.warning("Failed to load state from %s: %s — starting fresh", self.state_file, exc)
            return DreamerState()

    def get_status(self) -> dict[str, Any]:
        """Return a human-friendly status dict."""
        s = self.state
        return {
            "state_file": str(self.state_file),
            "total_processed": len(s.processed_sessions),
            "last_run": s.last_run,
            "recent_runs": len(s.run_history),
            "last_run_stats": s.run_history[-1].model_dump() if s.run_history else None,
        }
