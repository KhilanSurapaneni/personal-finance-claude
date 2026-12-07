from sync.scheduler import JOB_ID, build_scheduler


def test_scheduler_job_settings() -> None:
    scheduler = build_scheduler(lambda: None, minutes=30)
    job = scheduler.get_job(JOB_ID)
    assert job is not None
    assert job.coalesce is True and job.max_instances == 1 and job.misfire_grace_time is None
    assert job.trigger.interval.total_seconds() == 30 * 60
    assert job.next_run_time is not None  # first run is immediate
