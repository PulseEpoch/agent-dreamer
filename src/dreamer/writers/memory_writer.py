"""Writer that persists consolidated facts and insights to memory markdown files.

Creates daily dream-consolidation files under
``~/.openclaw/workspace/memory/dreams/YYYY-MM-DD.md``, grouping entries by
category (facts, patterns, tools, lessons) with source attribution and
confidence scores.
"""

from __future__ import annotations

import logging
from pathlib import Path

from ..localtime import now as local_now
from .base import Writer

log = logging.getLogger(__name__)

# Categories we recognise in incoming data dicts.
_CATEGORIES: list[tuple[str, str]] = [
    ("facts", "Facts"),
    ("patterns", "Patterns"),
    ("tools", "Tools & Techniques"),
    ("lessons", "Lessons Learned"),
]


class MemoryWriter(Writer):
    """Writes consolidated facts and insights to memory markdown files."""

    def __init__(self, memory_dir: str = "~/.openclaw/workspace/memory") -> None:
        super().__init__(memory_dir)
        self.dreams_dir = self.output_dir / "dreams"
        self.dreams_dir.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def write(self, data: dict) -> list[str]:
        """Write analysis results to memory files.

        Parameters
        ----------
        data:
            Should contain any combination of the keys ``facts``,
            ``patterns``, ``tools``, ``lessons``.  Each value is a list of
            dicts with at least a ``content`` key and optionally ``source``
            and ``confidence``.

        Returns
        -------
        list[str]
            Paths of files that were written or appended to.
        """
        today = local_now().strftime("%Y-%m-%d")
        target = self.dreams_dir / f"{today}.md"

        section = self._render_section(data, today)
        if not section:
            log.debug("No entries to write – skipping memory output.")
            return []

        if target.exists():
            # Append a new timestamped section rather than overwriting.
            self._append_safe(target, section)
            log.info("Appended dream consolidation section to %s", target)
        else:
            header = f"# Dream Consolidation — {today}\n"
            self._atomic_write(target, header + section)

        return [str(target)]

    # ------------------------------------------------------------------
    # Rendering helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _render_section(data: dict, date_label: str) -> str:
        """Build the markdown text for one consolidation pass."""
        ts = local_now()
        now = ts.strftime(f"%Y-%m-%d %H:%M {ts.strftime('%Z') or 'local'}")
        parts: list[str] = [f"\n## Session — {now}\n"]

        any_entries = False
        for key, heading in _CATEGORIES:
            entries: list[dict] = data.get(key, [])
            if not entries:
                continue
            any_entries = True
            parts.append(f"\n### {heading}\n")
            for entry in entries:
                line = MemoryWriter._format_entry(entry)
                parts.append(line)

        if not any_entries:
            return ""

        parts.append("")  # trailing newline
        return "\n".join(parts)

    @staticmethod
    def _format_entry(entry: dict) -> str:
        """Format a single entry as a markdown bullet."""
        content = entry.get("content", "").strip()
        if not content:
            return ""

        fragments: list[str] = [f"- {content}"]

        source = entry.get("source")
        confidence = entry.get("confidence")
        meta: list[str] = []
        if source:
            meta.append(f"source: {source}")
        if confidence is not None:
            meta.append(f"confidence: {confidence}")
        if meta:
            fragments.append(f"  *({', '.join(meta)})*")

        return "\n".join(fragments)
