"""Cron-based scheduler for the Dreamer daemon.

Uses APScheduler to run the dream pipeline on a configurable cron schedule.
"""

from __future__ import annotations

import asyncio
import logging
import signal
import sys
from datetime import datetime, timezone
from typing import Callable, Coroutine

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

log = logging.getLogger(__name__)


class DreamerScheduler:
    """Wraps APScheduler for cron-driven dream runs."""

    def __init__(
        self,
        cron_expr: str = "0 3 * * *",
        timezone: str = "Asia/Shanghai",
        job_fn: Callable[[], Coroutine] | None = None,
    ):
        self.cron_expr = cron_expr
        self.timezone = timezone
        self.job_fn = job_fn
        self._scheduler: AsyncIOScheduler | None = None
        self._stop_event = asyncio.Event()

    def start(self) -> None:
        """Start the scheduler and add the dream job."""
        if self.job_fn is None:
            raise ValueError("No job_fn provided to scheduler")

        self._scheduler = AsyncIOScheduler(timezone=self.timezone)
        trigger = CronTrigger.from_crontab(self.cron_expr, timezone=self.timezone)

        self._scheduler.add_job(
            self.job_fn,
            trigger=trigger,
            id="dreamer_sweep",
            name="Dreamer Knowledge Sweep",
            replace_existing=True,
            misfire_grace_time=3600,
        )

        self._scheduler.start()
        next_run = self._scheduler.get_job("dreamer_sweep")
        if next_run and next_run.next_run_time:
            log.info(
                "Dreamer scheduled: cron=%s tz=%s next_run=%s",
                self.cron_expr,
                self.timezone,
                next_run.next_run_time.isoformat(),
            )
        else:
            log.info("Dreamer scheduled: cron=%s tz=%s", self.cron_expr, self.timezone)

    def stop(self) -> None:
        """Shut down the scheduler gracefully."""
        if self._scheduler and self._scheduler.running:
            self._scheduler.shutdown(wait=False)
            log.info("Scheduler stopped")
        self._stop_event.set()

    async def run_forever(self) -> None:
        """Block until a stop signal is received."""
        loop = asyncio.get_running_loop()

        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, self.stop)
            except NotImplementedError:
                # Windows doesn't support add_signal_handler
                pass

        self.start()
        log.info("Dreamer daemon running. Press Ctrl+C to stop.")
        await self._stop_event.wait()

    def get_next_run(self) -> datetime | None:
        """Return the next scheduled run time, or None."""
        if not self._scheduler:
            return None
        job = self._scheduler.get_job("dreamer_sweep")
        return job.next_run_time if job else None
