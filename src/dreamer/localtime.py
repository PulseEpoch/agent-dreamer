"""Shared local-time helper for user-facing timestamps.

Internal state tracking (state.py) stays UTC. Display-facing timestamps
(reports, skills, memory, diary) use the configured local timezone.

Call ``configure("Asia/Shanghai")`` once at startup; after that every
call to ``now()`` returns a tz-aware datetime in that zone.
"""

from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

_tz: ZoneInfo | None = None


def configure(tz_name: str) -> None:
    """Set the display timezone (e.g. ``"Asia/Shanghai"``)."""
    global _tz
    _tz = ZoneInfo(tz_name)


def now() -> datetime:
    """Return the current time in the configured local timezone.

    Falls back to the system local time if ``configure()`` was never called.
    """
    if _tz is not None:
        return datetime.now(_tz)
    return datetime.now().astimezone()
