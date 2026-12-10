"""Far-side jobs in a TUI test: they run in the Activity section, which
keeps the running (or last) one as its `view`."""
from waiting import until


def job_view(app):
    """The Activity section's current or last job view, if there is one."""
    section = app.section("activity") if hasattr(app, "section") else None
    return getattr(section, "view", None)


def job_named(app, name: str) -> bool:
    view = job_view(app)
    return view is not None and type(view).__name__ == name


def job_done(app) -> str:
    """The job's result text — "" until there is a job and it has one."""
    view = job_view(app)
    if view is None:
        return ""
    nodes = view.query("#run-done")
    return str(nodes.first().render()) if nodes else ""


async def wait_job(pilot, app, name: str, *, finished: bool = True, timeout: float = 30) -> object:
    """Wait for the job `name` to be running (and, by default, finished)."""
    await until(pilot, lambda: job_named(app, name) and job_view(app).is_mounted
                and (job_view(app).finished or not finished), timeout=timeout)
    return job_view(app)


async def close_job(pilot, app, back: str = "repositories") -> None:
    """Close the finished job, then go back to the section it came from
    (a run page used to drop you back there)."""
    view = job_view(app)
    view.query_one("#btn-run-close").press()
    await until(pilot, lambda: not view.display)
    await app.run_action(f"section('{back}')")
    await until(pilot, lambda: app.current_mode == back and app.screen.is_mounted)


async def stop_job(pilot, app) -> None:
    """Stop the running job: Stop asks first; yes."""
    from mmw.tui.ui.dialog import ConfirmDialog
    job_view(app).query_one("#btn-run-stop").press()
    await until(pilot, lambda: isinstance(app.screen, ConfirmDialog))
    app.screen.dismiss(True)


async def to_section(pilot, app, mode: str):
    """Switch to the far-side section `mode`, as its number key does; its page."""
    await app.run_action(f"section('{mode}')")
    await until(pilot, lambda: app.current_mode == mode and app.screen.is_mounted)
    return app.screen
