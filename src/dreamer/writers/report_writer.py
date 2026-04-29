"""Writer that produces a standalone markdown report per dream execution.

Each run creates a timestamped file under ``~/.openclaw/dreamer/`` with a
summary of the run and a table listing every file that was written.
"""

from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path

from ..localtime import now as local_now
from .base import Writer

log = logging.getLogger(__name__)


class ReportWriter(Writer):
    """Creates per-run execution report files."""

    def __init__(self, reports_dir: str = "~/.openclaw/dreamer") -> None:
        super().__init__(reports_dir)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def write(self, data: dict) -> list[str]:
        """Write a per-run execution report.

        Parameters
        ----------
        data:
            Expected keys:

            - **sessions** – number of sessions processed
            - **facts** – number of facts found
            - **skills** – number of skills created
            - **files** – list of file paths written during this run
            - **errors** – list of error strings
            - **duration** – wall-clock seconds
            - **report** – optional dream narrative text

        Returns
        -------
        list[str]
            Single-element list with the path to the report file.
        """
        now = local_now()
        filename = now.strftime("%Y-%m-%d-%H%M%S") + ".md"
        target = self.output_dir / filename

        content = self._render(data, now)
        self._atomic_write(target, content)
        return [str(target)]

    # ------------------------------------------------------------------
    # Rendering
    # ------------------------------------------------------------------

    @staticmethod
    def _render(data: dict, ts: datetime) -> str:
        sessions: int = data.get("sessions", 0)
        facts: int = data.get("facts", 0)
        skills: int = data.get("skills", 0)
        files: list[str] = data.get("files", [])
        errors: list[str] = data.get("errors", [])
        duration: float = data.get("duration", 0.0)
        report: str = data.get("report", "")

        tz_label = ts.strftime("%Z") or "local"
        stamp = ts.strftime(f"%Y-%m-%d %H:%M:%S {tz_label}")
        lines: list[str] = [
            f"# Dreamer Run — {stamp}\n",
            "## Summary\n",
            f"| Metric | Value |",
            f"| --- | --- |",
            f"| Sessions processed | {sessions} |",
            f"| Facts extracted | {facts} |",
            f"| Skills created | {skills} |",
            f"| Files written | {len(files)} |",
            f"| Errors | {len(errors)} |",
            f"| Duration | {duration:.1f}s |",
            "",
        ]

        if files:
            lines.append("## Generated Files\n")
            lines.append("| # | File | Description |")
            lines.append("| --- | --- | --- |")
            for i, fpath in enumerate(files, 1):
                desc = _describe_file(fpath)
                # Use code-style path for readability
                lines.append(f"| {i} | `{fpath}` | {desc} |")
            lines.append("")

        if errors:
            lines.append("## Errors\n")
            for err in errors:
                lines.append(f"- {err}")
            lines.append("")

        if report:
            lines.append("## Dream Narrative\n")
            lines.append(report)
            lines.append("")

        return "\n".join(lines)


def _describe_file(path: str) -> str:
    """Return a brief human-readable description based on the file path."""
    p = path.lower()
    if "dreams/" in p and p.endswith(".md"):
        return "Daily dream consolidation"
    if "dreams.md" in p:
        return "Dream diary entry"
    if "/skills/" in p and "skill.md" in p:
        if "devin" in p:
            return "Devin skill definition"
        return "OpenClaw skill definition"
    if "/memory/" in p:
        return "Memory knowledge file"
    if "/dreamer/" in p:
        return "Execution report"
    return "Output file"
