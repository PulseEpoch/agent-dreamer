"""Writer that appends dream reports to the central DREAMS.md diary.

Each invocation adds a timestamped, separator-delimited section to
``~/.openclaw/workspace/DREAMS.md`` — the file is created on first use and
is **never** overwritten.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from pathlib import Path

from .base import Writer

log = logging.getLogger(__name__)


class DreamDiaryWriter(Writer):
    """Appends dream reports to DREAMS.md."""

    def __init__(
        self, dreams_file: str = "~/.openclaw/workspace/DREAMS.md"
    ) -> None:
        self.dreams_file = Path(dreams_file).expanduser()
        super().__init__(self.dreams_file.parent)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def write(self, data: dict) -> list[str]:
        """Append a dream report entry to DREAMS.md.

        Parameters
        ----------
        data:
            Must contain the key ``report`` with the markdown text of the
            dream report.

        Returns
        -------
        list[str]
            Single-element list with the path to ``DREAMS.md``, or empty
            if there was nothing to write.
        """
        report: str = data.get("report", "").strip()
        if not report:
            log.debug("Empty dream report – nothing to append.")
            return []

        entry = self._render_entry(report)

        if not self.dreams_file.exists():
            header = "# DREAMS.md\n\nAuto-generated dream diary — do not edit by hand.\n"
            self._atomic_write(self.dreams_file, header + entry)
        else:
            self._append_safe(self.dreams_file, entry)

        return [str(self.dreams_file)]

    # ------------------------------------------------------------------
    # Rendering
    # ------------------------------------------------------------------

    @staticmethod
    def _render_entry(report: str) -> str:
        """Format a single dream report entry with separator and timestamp."""
        now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")
        return f"\n---\n\n## Dream — {now}\n\n{report}\n"
