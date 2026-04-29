"""Base types and abstract collector for Dreamer session ingestion.

Defines the canonical data models (``SessionMessage``, ``SessionData``) and
the ``SessionCollector`` abstract base class that every source-specific
collector must implement.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field


class SessionMessage(BaseModel):
    """A single message within a coding session."""

    role: str
    content: str
    tool_name: str | None = None
    tool_call_id: str | None = None
    timestamp: datetime | None = None


class SessionData(BaseModel):
    """Normalised representation of one coding session.

    Every collector maps its source-specific format into this model so that
    downstream processing can work uniformly across OpenClaw, Claude and Devin
    sessions.
    """

    source: Literal["openclaw", "claude", "devin"]
    session_id: str
    project: str | None = None
    messages: list[SessionMessage] = Field(default_factory=list)
    started_at: datetime | None = None
    ended_at: datetime | None = None
    model: str | None = None
    provider: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class SessionCollector(ABC):
    """Abstract base class for source-specific session collectors.

    Subclasses must implement :meth:`collect` to return a list of
    ``SessionData`` instances gathered from their respective source.

    Parameters
    ----------
    config:
        The source-specific configuration object (e.g.
        ``OpenClawSourceConfig``, ``ClaudeSourceConfig``).
    """

    def __init__(self, config: Any) -> None:
        self.config = config

    @abstractmethod
    def collect(self, since: datetime | None = None) -> list[SessionData]:
        """Collect sessions, optionally filtering to those after *since*.

        Parameters
        ----------
        since:
            If provided, only sessions that started at or after this
            timestamp are returned.

        Returns
        -------
        list[SessionData]
            Collected and normalised session data.
        """

    @staticmethod
    def _expand_path(path: str) -> Path:
        """Expand ``~`` and resolve a filesystem path.

        Parameters
        ----------
        path:
            A string path, possibly containing a leading ``~``.

        Returns
        -------
        Path
            The fully expanded and resolved path.
        """
        return Path(path).expanduser().resolve()
