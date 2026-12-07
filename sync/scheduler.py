"""Run ``sync_all`` every 30 minutes.

Polling is free on the Trial plan (``/transactions/sync`` and ``/accounts/get``
are not billed per call) and far under Plaid's rate limits. It only shortens
the delay after Plaid's own 1-4 daily checks of each bank; it can't make the
data fresher than Plaid's.

``coalesce=True`` + unlimited misfire grace: if the laptop slept through one or
more runs, exactly one catch-up run happens on wake. ``max_instances=1`` stops
overlapping runs. The first run starts immediately.

Extra jobs (Phase 5) share the daemon: a nightly backup (cron, 03:00 local,
also run at start when the last backup is too old) and a one-minute
"rules only" job that re-applies owner decisions without calling Plaid. Jobs
that write the database take the same lock, so they never overlap.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime

from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from common.config import get_settings

log = logging.getLogger(__name__)

DEFAULT_INTERVAL_MINUTES = 30
JOB_ID = "sync_all"
BACKUP_JOB_ID = "nightly_backup"
RULES_JOB_ID = "rules_requests"
BACKUP_HOUR = 3


def build_scheduler(
    job: Callable[[], object], minutes: float = DEFAULT_INTERVAL_MINUTES
) -> BlockingScheduler:
    """Scheduler with one interval job that runs now and then every ``minutes``."""
    zone = get_settings().zone
    scheduler = BlockingScheduler(timezone=zone)
    scheduler.add_job(
        job,
        trigger=IntervalTrigger(minutes=minutes, timezone=zone),
        id=JOB_ID,
        next_run_time=datetime.now(tz=zone),
        coalesce=True,
        max_instances=1,
        misfire_grace_time=None,
    )
    return scheduler


def add_backup_job(
    scheduler: BlockingScheduler, job: Callable[[], object], *, run_now: bool
) -> None:
    """Run ``job`` every night at 03:00 local, and right away when ``run_now``.

    A run missed while the laptop slept happens once on wake.
    """
    zone = get_settings().zone
    scheduler.add_job(
        job,
        trigger=CronTrigger(hour=BACKUP_HOUR, minute=0, timezone=zone),
        id=BACKUP_JOB_ID,
        coalesce=True,
        max_instances=1,
        misfire_grace_time=None,
        **({"next_run_time": datetime.now(tz=zone)} if run_now else {}),
    )


def add_interval_job(
    scheduler: BlockingScheduler, job: Callable[[], object], job_id: str, *, minutes: float
) -> None:
    """Run ``job`` every ``minutes`` (first run after one interval); skipped runs coalesce."""
    zone = get_settings().zone
    scheduler.add_job(
        job,
        trigger=IntervalTrigger(minutes=minutes, timezone=zone),
        id=job_id,
        coalesce=True,
        max_instances=1,
        misfire_grace_time=None,
    )
