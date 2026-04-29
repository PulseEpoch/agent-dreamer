"""Writer that creates SKILL.md files for both OpenClaw and Devin.

Each discovered procedure is written as a standalone markdown skill file.
OpenClaw skills live under ``~/.openclaw/workspace/skills/<slug>/SKILL.md``
and Devin skills under ``~/.config/devin/skills/<slug>/SKILL.md`` (the latter
includes YAML frontmatter with trigger metadata).
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from pathlib import Path

from .base import Writer

log = logging.getLogger(__name__)


def _slugify(name: str) -> str:
    """Convert a human-readable skill name to a filesystem-safe slug.

    Lowercases, replaces non-alphanumeric runs with a single dash, and strips
    leading/trailing dashes.
    """
    slug = name.lower()
    slug = re.sub(r"[^a-z0-9]+", "-", slug)
    return slug.strip("-")


class SkillWriter(Writer):
    """Writes auto-generated skills from discovered procedures."""

    def __init__(
        self,
        openclaw_skills_dir: str = "~/.openclaw/workspace/skills",
        devin_skills_dir: str = "~/.config/devin/skills",
    ) -> None:
        self.openclaw_dir = Path(openclaw_skills_dir).expanduser()
        self.devin_dir = Path(devin_skills_dir).expanduser()
        # Use the OpenClaw directory as the canonical output_dir for the base
        # class (ensures it exists).
        super().__init__(openclaw_skills_dir)
        self.devin_dir.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def write(self, data: dict) -> list[str]:
        """Write procedure entries as SKILL.md files.

        Parameters
        ----------
        data:
            Must contain the key ``procedures`` — a list of dicts each with:

            - **name** – skill name (will be slugified for the directory)
            - **description** – short description
            - **steps** – list of step strings
            - **source** – which agent / tool it came from

        Returns
        -------
        list[str]
            Paths of all created or updated skill files.
        """
        procedures: list[dict] = data.get("procedures", [])
        if not procedures:
            log.debug("No procedures to write – skipping skill output.")
            return []

        written: list[str] = []
        for proc in procedures:
            try:
                paths = self._write_procedure(proc)
                written.extend(paths)
            except Exception:
                log.exception("Failed to write skill for procedure: %s", proc.get("name"))

        return written

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _write_procedure(self, proc: dict) -> list[str]:
        """Write a single procedure to both OpenClaw and Devin directories."""
        name: str = proc.get("name", "").strip()
        if not name:
            log.warning("Skipping procedure with empty name.")
            return []

        slug = _slugify(name)
        description: str = proc.get("description", "")
        steps: list[str] = proc.get("steps", [])
        source: str = proc.get("source", "unknown")

        written: list[str] = []

        # --- OpenClaw SKILL.md ---
        oc_path = self.openclaw_dir / slug / "SKILL.md"
        oc_content = self._render_openclaw(name, description, steps, source)
        written.extend(self._write_or_append(oc_path, oc_content, steps, source))

        # --- Devin SKILL.md ---
        dv_path = self.devin_dir / slug / "SKILL.md"
        dv_content = self._render_devin(name, description, steps, source)
        written.extend(self._write_or_append(dv_path, dv_content, steps, source))

        return written

    def _write_or_append(
        self, path: Path, full_content: str, steps: list[str], source: str
    ) -> list[str]:
        """Create or append to a SKILL.md file.

        If the file already exists the original content is kept and a new
        *Additional Steps* section is appended (if there are genuinely new
        steps to add).
        """
        if path.exists():
            existing = path.read_text(encoding="utf-8")
            new_steps = [s for s in steps if s not in existing]
            if not new_steps:
                log.debug("Skill %s already up-to-date – skipping.", path)
                return []
            addendum = self._render_addendum(new_steps, source)
            self._append_safe(path, addendum)
            return [str(path)]

        self._atomic_write(path, full_content)
        return [str(path)]

    # ------------------------------------------------------------------
    # Rendering
    # ------------------------------------------------------------------

    @staticmethod
    def _render_openclaw(
        name: str, description: str, steps: list[str], source: str
    ) -> str:
        """Render an OpenClaw-format SKILL.md (plain markdown)."""
        now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        lines: list[str] = [
            f"# {name}\n",
            f"{description}\n" if description else "",
            f"**Source:** {source}  \n",
            f"**Generated:** {now}\n",
            "\n## Steps\n",
        ]
        for i, step in enumerate(steps, 1):
            lines.append(f"{i}. {step}")
        lines.append("")  # trailing newline
        return "\n".join(lines)

    @staticmethod
    def _render_devin(
        name: str, description: str, steps: list[str], source: str
    ) -> str:
        """Render a Devin-format SKILL.md (YAML frontmatter + markdown)."""
        now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        # YAML frontmatter — kept deliberately simple to avoid extra deps.
        fm_lines: list[str] = [
            "---",
            f"name: \"{name}\"",
            f"description: \"{description}\"",
            "triggers:",
            "  - user",
            "  - model",
            f"source: \"{source}\"",
            f"generated: \"{now}\"",
            "---",
        ]
        body_lines: list[str] = [
            "",
            f"# {name}\n",
            f"{description}\n" if description else "",
            "## Steps\n",
        ]
        for i, step in enumerate(steps, 1):
            body_lines.append(f"{i}. {step}")
        body_lines.append("")  # trailing newline
        return "\n".join(fm_lines + body_lines)

    @staticmethod
    def _render_addendum(new_steps: list[str], source: str) -> str:
        """Render an addendum section for appending to an existing skill."""
        now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        lines: list[str] = [
            f"\n\n## Additional Steps ({now})\n",
            f"**Source:** {source}\n",
        ]
        for i, step in enumerate(new_steps, 1):
            lines.append(f"{i}. {step}")
        lines.append("")
        return "\n".join(lines)
