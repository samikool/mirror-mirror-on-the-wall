"""Reading a far-side run from a TUI test: its result, once it has one."""
from site_jobs import job_done


def run_done(app) -> str:
    """The job's result text — "" until it has one (runs show in Activity)."""
    return job_done(app)
