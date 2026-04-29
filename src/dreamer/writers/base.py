"""Abstract base class for knowledge output writers.

Every writer targets a specific output format or destination (memory files,
skill definitions, dream diary, etc.) but shares common atomic-write and
append helpers defined here.
"""

from __future__ import annotations

import logging
import os
import tempfile
from abc import ABC, abstractmethod
from pathlib import Path

log = logging.getLogger(__name__)


class Writer(ABC):
    """Base class for knowledge output writers."""

    def __init__(self, output_dir: str | Path) -> None:
        self.output_dir = Path(output_dir).expanduser()
        self.output_dir.mkdir(parents=True, exist_ok=True)

    @abstractmethod
    async def write(self, data: dict) -> list[str]:
        """Write data and return list of files written."""
        ...

    def _atomic_write(self, path: Path, content: str) -> None:
        """Write file atomically using tempfile + rename."""
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(content)
            os.replace(tmp, path)
            log.info("Wrote %s (%d bytes)", path, len(content))
        except Exception:
            os.unlink(tmp)
            raise

    def _append_safe(self, path: Path, content: str) -> None:
        """Append to file, creating it if needed."""
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(content)
        log.info("Appended to %s (%d bytes)", path, len(content))
