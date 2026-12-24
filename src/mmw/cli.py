import contextlib
import signal
import sys
import termios
import time
from pathlib import Path

import typer
from typer.core import TyperGroup

from mmw.core import config


# What to run instead where the TUI can't be drawn, by command.
_WITHOUT_TUI = {
    "mmw init": "mmw init --quiet writes mmw.toml without one (then `mmw add`), or mmw init --from-bundle BUNDLE "
                "recovers it",
    "mmw manage": "mmw manage --quiet lists the mirrors",
    "mmw sync": "for cron and pipes: mmw sync --quiet (with the same options)",
    "mmw publish": "for cron and pipes: mmw publish --quiet (with the same options)",
    "mmw site manage": "mmw site status shows the mirror, and mmw site --help every command",
}


def _can_draw() -> bool:
    """The TUI reads keys from stdin and draws on stderr: both a terminal."""
    return all(f is not None and f.isatty() for f in (sys.stdin, sys.__stderr__))


def _run_tui(app):
    """Run a Textual app, restoring terminal state even if driver cleanup fails.
    Without a terminal (cron, a pipe) it would wait for keys for good: said instead, exit 2."""
    if not _can_draw():
        import click
        ctx = click.get_current_context(silent=True)
        names = []
        while ctx is not None and ctx.parent is not None:
            names.insert(0, ctx.info_name)
            ctx = ctx.parent
        command = " ".join(["mmw", *names])
        typer.echo(f"{command} opens the TUI, and there is no terminal here — "
                   f"{_WITHOUT_TUI.get(command, 'run it in one')}", err=True)
        raise typer.Exit(2)
    fd = sys.stdin.fileno()
    try:
        saved_tc = termios.tcgetattr(fd)
    except termios.error:
        saved_tc = None
    saved_sigwinch = signal.getsignal(signal.SIGWINCH)
    try:
        result = app.run()
    finally:
        if saved_tc is not None:
            try:
                termios.tcsetattr(fd, termios.TCSADRAIN, saved_tc)
            except termios.error:
                pass
        signal.signal(signal.SIGWINCH, saved_sigwinch)
        # Disable terminal modes Textual may have left enabled
        sys.stdout.write(
            "\x1b[?2004l"   # bracketed paste off
            "\x1b[?1004l"   # focus events off
            "\x1b[?1003l"   # any-event mouse tracking off
            "\x1b[?1000l"   # basic mouse tracking off
            "\x1b[?1006l"   # SGR mouse extension off
            "\x1b[?1015l"   # URXVT mouse extension off
            "\x1b[<u"       # kitty keyboard protocol pop
            "\x1b[?25h"     # show cursor
            "\x1b[?1049l"   # leave alternate screen (no-op if already normal)
        )
        sys.stdout.flush()
    # An update finished inside the app: the new mmw starts only now, with the
    # terminal already restored above.
    from mmw.tui.update_flow import relaunch_if_updated
    relaunch_if_updated(app)
    return result


class _CompletionGroup(TyperGroup):
    def main(self, *args, **kwargs):
        from mmw.completion_setup import on_launch
        on_launch()
        return super().main(*args, **kwargs)


app = typer.Typer(
    cls=_CompletionGroup,
    name="mmw",
    help="Mirror Mirror on the Wall — APT, PyPI and VS Code mirrors for airgapped networks.",
    no_args_is_help=True,
)


def _version() -> str:
    try:
        from importlib.metadata import version
        return version("mirror-mirror-on-the-wall")
    except Exception:
        return "unknown (not installed as a package)"


# Where mmw.toml lives for this invocation. A module global rather than a
# parameter threaded through ten commands: typer callbacks run before the
# command body, so this is set by then, and the alternative is nine copies of
# `Path(".")` — which is what was here, and is why `--config` could not exist.
_CFG_DIR = Path(".")


def _cfg_dir() -> Path:
    return _CFG_DIR


def _config_callback(value: "Path | None") -> "Path | None":
    global _CFG_DIR
    if value is not None:
        _CFG_DIR = value
    return value


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(f"mmw {_version()}")
        raise typer.Exit(0)


@app.callback()
def _main(
    ctx: typer.Context,
    version: bool = typer.Option(
        False, "--version", "-V", callback=_version_callback, is_eager=True,
        help="Show the version and exit.",
    ),
    config_dir: Path = typer.Option(
        None, "--config", "-c", callback=_config_callback, is_eager=True,
        metavar="DIR",
        help="Directory holding mmw.toml (default: the working directory).",
    ),
) -> None:
    """Mirror Mirror on the Wall — APT, PyPI and VS Code mirrors for airgapped networks.

    `--version` matters more here than for most tools: the machine that hits a
    bug is often on the far side of an airgap, with no `git log`, no network
    and no way to tell which build produced the bundle it is holding.
    """
    _prepare_history(ctx)
    _start_update_check(ctx)


def _prepare_history(ctx: typer.Context) -> None:
    """Convert history from an older mmw — every network, all at once —
    before any command reads it. Not for the far side (`mmw site …`, which
    has no pool of its own here), `mmw update`, help, or the TUI (it
    converts on mount); and only where a config and a pool already are."""
    import sys
    if ctx.resilient_parsing or ctx.invoked_subcommand in (None, "site", "update"):
        return
    if {"--help", "-h"} & set(sys.argv[1:]):
        return
    try:
        from mmw.core import config
        cfg = config.load(_cfg_dir())
    except Exception:  # noqa: BLE001 — no loadable mmw.toml: the command says so itself
        return
    from mmw.core.points import prepare_history
    prepare_history(cfg.settings.mirror_dir, say=lambda line: typer.echo(line, err=True))


def _start_update_check(ctx: typer.Context) -> None:
    """Check PyPI for a newer mmw in the background; offered when the command
    is done. Never for the far side (`mmw site …`), `mmw update` itself, or
    the TUI (it asks for itself)."""
    from mmw.commands.update import NEVER, after_command
    from mmw.core import update as U
    import sys
    if ctx.invoked_subcommand in NEVER or ctx.invoked_subcommand is None or ctx.resilient_parsing:
        return
    if {"--help", "-h"} & set(sys.argv[1:]):
        return                                     # help is never followed by a question
    cfg = None
    try:
        from mmw.core import config
        cfg = config.load(_cfg_dir())
    except Exception:  # noqa: BLE001 — no mmw.toml here: checks stay on
        pass
    if U.checks_disabled(cfg):
        return
    checker = U.Checker().start()
    mirror_dir = cfg.settings.mirror_dir if cfg is not None else None
    # Inside the context's exit: exc_info is what is propagating (Exit on
    # success, or Ctrl-C, a usage error, a crash — no offer after those).
    ctx.call_on_close(lambda: after_command(checker, mirror_dir, exc=sys.exc_info()[1]))


def _load_config_or_exit(cfg_dir: Path):
    """Load mmw.toml, exiting with a readable message on any failure — the
    same door (`commands.common.load_config`) every headless verb uses."""
    from mmw.commands.common import ConfigError, load_config
    try:
        return load_config(cfg_dir)
    except ConfigError as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(1)


@contextlib.contextmanager
def _profiling(enabled: bool):
    """Run the block under the sampling profiler, yielding the report path.

    A TUI owns the screen, so the report goes to a file and the path is printed
    after the app tears down. Yields None when disabled, so callers need no
    second code path.
    """
    if not enabled:
        yield None
        return
    from mmw.core.profiler import SamplingProfiler

    yield_path = Path(f"mmw-profile-{time.strftime('%Y%m%d-%H%M%S')}.txt")
    # Interim reports every 10 minutes: a multi-hour sync must not lose its
    # profile to a crash, and the snapshots show the picture changing between
    # phases rather than only the average over the whole run.
    prof = SamplingProfiler(snapshot=yield_path, snapshot_every=600.0)
    prof.start()
    try:
        yield yield_path
    finally:
        prof.stop()
        try:
            prof.write(yield_path)
        except Exception as e:                       # never lose the run to this
            typer.echo(f"Could not write profile: {e}", err=True)


def _open_app(cfg, cfg_dir, section: str = "repositories", **kwargs):
    """Build MmwApp — the one TUI — at `section`. With no config it opens on Setup."""
    from mmw.tui.app import MmwApp
    return MmwApp(cfg, cfg_dir, initial_section=section, **kwargs)


@app.command("init")
def cmd_init(
    mirror_dir: Path = typer.Option(Path("./mirror"), help="Mirror storage directory"),
    max_connections: int = typer.Option(10, min=1, max=config.MAX_THREADS, help="Concurrent download connections"),
    from_bundle: list[Path] = typer.Option(None, "--from-bundle", help="Recover mmw.toml from a kept bundle (repeatable)"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Print recovered TOML without writing (--from-bundle)"),
    force: bool = typer.Option(False, "--force", help="Re-initialize even if config exists"),
    quiet: bool = typer.Option(False, "--quiet", "-q", help="No TUI: write mmw.toml with these settings and no "
                                                            "sources (then mmw add, mmw network add)"),
):
    """Setup wizard, or recover mmw.toml from kept bundles.

    Without --from-bundle, launches manage if config already exists.
    Recovery never overwrites it; --dry-run prints the recovered TOML.
    Sources are optional: cancel Add sources, finish Setup, and add them later.
    """
    cfg_dir = _cfg_dir()
    if from_bundle:
        from mmw.commands.init_from_bundle import run
        raise typer.Exit(run(cfg_dir, from_bundle, mirror_dir, dry_run=dry_run))
    if dry_run:
        typer.echo("--dry-run needs --from-bundle", err=True)
        raise typer.Exit(1)
    cfg_path = config.config_path(cfg_dir)
    defaults = {"mirror_dir": mirror_dir, "max_connections": max_connections}

    if quiet:
        if cfg_path.exists() and not force:
            typer.echo(f"{cfg_path} exists — mmw settings changes it, --force starts it afresh", err=True)
            raise typer.Exit(1)
        config.save(config.Config(settings=config.Settings(**defaults)), cfg_dir)
        typer.echo(f"Wrote {cfg_path}")
        return
    if cfg_path.exists() and not force:
        typer.echo(f"Config found at {cfg_path} — launching manage.")
        cfg = _load_config_or_exit(cfg_dir)
        _run_tui(_open_app(cfg, cfg_dir, **defaults))
        return

    # --force keeps the old file until Setup writes the new one.
    _run_tui(_open_app(None, cfg_dir, "setup", **defaults))


@app.command("manage")
def cmd_manage(
    quiet: bool = typer.Option(False, "--quiet", "-q", help="Print mirror list to stdout, no TUI"),
    profile: bool = typer.Option(
        False, "--profile",
        help="Sample every thread's stack and CPU use; write a report on exit. "
             "In-process, so it needs no ptrace/root. Covers the whole session "
             "(publish, bundle, sync-from-manage), not just one action.",
    ),
):
    """Manage configured mirrors (add, remove)."""
    cfg_dir = _cfg_dir()
    cfg = _load_config_or_exit(cfg_dir)

    if quiet:
        # What the pool holds for the configured repositories (config
        # expansion only as a fallback before the first sync): a source left
        # at "all arches" expands to nothing offline, so `cfg.mirrors` listed
        # zero mirrors for exactly the configs the README suggests checking.
        from mmw.core.resolve import available_mirrors, needs_resolving
        mirrors = available_mirrors(cfg, cfg.settings.mirror_dir)
        typer.echo(f"Mirror dir : {cfg.settings.mirror_dir}")
        typer.echo(f"Connections: {cfg.settings.max_connections}")
        typer.echo(f"Mirrors    : {len(mirrors)}")
        typer.echo("")
        for m in mirrors:
            typer.echo(f"  {m.name}  ({m.provider})")
        if not mirrors and needs_resolving(cfg.sources):
            typer.echo("  (\"all\" suites/components/arches are resolved at the first "
                       "sync — `mmw dry-run` lists what they expand to)")
        return

    with _profiling(profile) as prof:
        _run_tui(_open_app(cfg, cfg_dir))
    if prof is not None:
        typer.echo(f"Profile written to {prof}")


@app.command("sync")
def cmd_sync(
    quiet: bool = typer.Option(False, "--quiet", "-q", help="No TUI — plain output for cron/headless use"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Show what would be downloaded without fetching"),
    profile: bool = typer.Option(
        False, "--profile",
        help="Sample every thread's stack and CPU use; write a report on exit. "
             "In-process, so it needs no ptrace/root.",
    ),
    as_of: str = typer.Option(None, "--as-of", metavar="DATE",
                              help="Add a past point: --repo's state on DATE, from its snapshot archive"),
    from_url: str = typer.Option(None, "--from-url", metavar="URL",
                                 help="Add a past point from a snapshot.debian.org / snapshot.ubuntu.com URL"),
    repo: list[str] = typer.Option(None, "--repo", metavar="NAME",
                                   help="Only this repository (name or URL), or one of its mirrors as `mmw manage "
                                        "--quiet` lists them; repeatable. With --as-of / --from-url: the repository "
                                        "the past point is for"),
):
    """Sync configured mirrors. Use --quiet for cron jobs.

    --as-of / --from-url record a Debian or Ubuntu repository's past state
    as points, from its snapshot archive; what the network is on now is
    untouched.
    """
    cfg_dir = _cfg_dir()
    cfg = _load_config_or_exit(cfg_dir)

    if as_of or from_url:
        if dry_run or profile:
            typer.echo("--as-of / --from-url don't take --dry-run or --profile", err=True)
            raise typer.Exit(2)
        if repo and len(repo) > 1:
            typer.echo("--as-of / --from-url take one --repo", err=True)
            raise typer.Exit(2)
        one = repo[0] if repo else None
        if quiet:
            from mmw.commands.past_points import run
            raise typer.Exit(run(cfg_dir, as_of=as_of, from_url=from_url, repo=one))
        _run_tui(_open_app(cfg, cfg_dir, "repositories", start_past=(as_of, from_url, one)))
        return

    # `raise typer.Exit(run(...))`, not a bare `run()`: both return a process
    # exit code and dropping it made `mmw sync --quiet` exit 0 no matter what
    # happened — the exact silent-cron failure the exit codes exist for.
    #
    # Wrapped in `_profiling` too. Both quiet branches used to `return` before
    # reaching it, so `--profile` was a silent no-op on precisely the run worth
    # profiling: a headless multi-hour cron sync. (The profiler exists because
    # ptrace is restricted on this machine, so there is no outside-in option.)
    if dry_run and quiet:
        from mmw.commands.dry_run import run
        with _profiling(profile) as prof:
            code = run(cfg_dir, repos=repo)
        if prof is not None:
            typer.echo(f"Profile written to {prof}")
        raise typer.Exit(code)

    if quiet:
        from mmw.commands.mirror import run
        with _profiling(profile) as prof:
            code = run(cfg_dir, repos=repo)
        if prof is not None:
            typer.echo(f"Profile written to {prof}")
        raise typer.Exit(code)

    from mmw.commands.mirror import selected
    if (selection := selected(cfg, repo)) is None:
        raise typer.Exit(1)
    with _profiling(profile) as prof:
        _run_tui(_open_app(cfg, cfg_dir, "sync", start_sync_selection=(selection, dry_run)))
    if prof is not None:
        typer.echo(f"Profile written to {prof}")


@app.command("retry-failed")
def cmd_retry_failed(
    network: str = typer.Option(None, "--network", "-n", help="Limit recovery to this network"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Count missing files without downloading"),
    repo: list[str] = typer.Option(None, "--repo", metavar="NAME", help="Only this repository (repeatable)"),
):
    """Fetch the PyPI and VS Code files the last sync couldn't, without a full sync.

    Runs headless. Reads neither the index nor the marketplace again: it goes by
    what the last sync wanted. Once nothing is missing, the result is recorded, so
    publish and bundle ship it.
    """
    from mmw.commands.retry_failed import run
    raise typer.Exit(run(_cfg_dir(), network=network, dry_run=dry_run, repos=repo))


@app.command("dry-run")
def cmd_dry_run(repo: list[str] = typer.Option(None, "--repo", metavar="NAME",
                                               help="Only this repository (repeatable)")):
    """Show what would be downloaded without fetching anything."""
    from mmw.commands.dry_run import run
    raise typer.Exit(run(_cfg_dir(), repos=repo))


@app.command("publish")
def cmd_publish(
    quiet: bool = typer.Option(False, "--quiet", "-q", help="Headless publish — no TUI"),
    network: str = typer.Option(None, "--network", "-n", help="Publish a specific network by name"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Show what would be linked without writing"),
    allow_incomplete: bool = typer.Option(
        False, "--allow-incomplete",
        help="Publish even if the pool cannot serve everything the indexes promise "
             "(you are still told what is missing).",
    ),
    root: Path = typer.Option(
        None, "--root",
        help="Publish into this directory instead of the network's root. Its nginx "
             "config points there with the same hostnames, so serve it on its own "
             "address. Needs -n."),
    recheck: bool = typer.Option(
        False, "--recheck",
        help="Ignore the record of the last publish and recheck every published file."),
    as_of: str = typer.Option(
        None, "--as-of",
        help="Publish the network as it was recorded on this date (2026-11-03, 3nov, or a "
             "stamp): each repository as its last sync then had it. Needs -n."),
):
    """Publish mirrors to network targets. Without --quiet opens the TUI, at -n's network
    (--as-of / --root / --recheck / --allow-incomplete always run headless)."""
    cfg_dir = _cfg_dir()
    cfg = _load_config_or_exit(cfg_dir)

    if quiet or dry_run or root or recheck or allow_incomplete or as_of is not None:
        from mmw.commands.publish import run
        raise typer.Exit(run(cfg_dir, network=network, dry_run=dry_run,
                             allow_incomplete=allow_incomplete,
                             root=root, recheck=recheck, as_of=as_of))

    if network is not None and network not in (known := [n.name for n in cfg.networks]):
        typer.echo(f"Network '{network}' not found. Available: {', '.join(known) or 'none'}", err=True)
        raise typer.Exit(1)
    _run_tui(_open_app(cfg, cfg_dir, "networks", start_network=network))


# Which `mmw add` options each kind takes; any other given option is refused,
# never silently ignored.
_ADD_FLAGS = {
    "apt": {"--file", "--url", "--label", "--arch", "--keys-dir", "--key", "--key-url", "--deb-src"},
    "vscode": {"--kind", "--platform", "--quality", "--top-n", "--id", "--ids-file", "--all", "--prerelease",
               "--check"},
    "pypi": {"--python", "--platform", "--arch", "--glibc", "--musl", "--macos", "--sdists", "--all", "--req",
             "--requirements-file", "--check"},
    "local": {"--folder", "--url", "--structured", "--suite", "--component", "--key", "--contents"},
}


@app.command("add")
def cmd_add(
    what: str = typer.Argument(
        None, help="`vscode` or `pypi` to add (or replace) that source, `local` for a folder of "
                   ".debs; omit for apt files.",
        metavar="[vscode|pypi|local]"),
    file: list[Path] = typer.Option(
        None, "--file", "-f",
        help="apt config file(s) or a directory of them ('-' for stdin). "
             "Repeatable; joined with blank lines so records never run together. "
             "Defaults to stdin.",
    ),
    url: str = typer.Option(None, "--url", help="Fetch the config file from a URL. local: the "
                                                "address clients use, e.g. https://tools.lan/apt."),
    label: str = typer.Option(
        None, "--label",
        help="Override the key-grouping label (default: the host's domain name).",
    ),
    arch: list[str] = typer.Option(
        None, "--arch",
        help="apt: the architecture to use when the file does not state one "
             "(default: leave unset — every architecture upstream serves). "
             "pypi: amd64 or arm64 (repeatable; default both).",
    ),
    keys_dir: Path = typer.Option(
        None, "--keys-dir",
        help="Directory of keyrings (searched recursively). A `Signed-By:` path "
             "is matched by basename; .gpg and .asc are both accepted.",
    ),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Print the resulting [[sources]] TOML without writing.",
    ),
    kind: list[str] = typer.Option(
        None, "--kind", help="vscode: extensions, desktop, server (repeatable; default all)."),
    platform: list[str] = typer.Option(
        None, "--platform", help="vscode: target platform, e.g. linux-x64; pypi: linux-glibc, linux-musl, "
                                 "windows, macos (repeatable; default all)."),
    quality: list[str] = typer.Option(
        None, "--quality", help="vscode: stable or insider (repeatable; default both)."),
    top_n: int = typer.Option(None, "--top-n", min=1, help="vscode: the N most-installed extensions."),
    ext_id: list[str] = typer.Option(
        None, "--id", help="vscode: an extension id, publisher.name (repeatable)."),
    ids_file: Path = typer.Option(None, "--ids-file", help="vscode: a file of extension ids, one per line."),
    all_: bool = typer.Option(False, "--all", help="vscode: every extension on the marketplace; pypi: "
                                                  "every project, latest + dependencies (both very large)."),
    prerelease: bool = typer.Option(False, "--prerelease", help="vscode: allow prerelease versions."),
    python: list[str] = typer.Option(None, "--python", help="pypi: a Python version, e.g. 3.12 (repeatable; default all)."),
    glibc: str = typer.Option(None, "--glibc", help="pypi: oldest far-side glibc (default 2.31)."),
    musl: str = typer.Option(None, "--musl", help="pypi: oldest far-side musl (default 1.2)."),
    macos: str = typer.Option(None, "--macos", help="pypi: oldest far-side macOS (default 11.0)."),
    sdists: bool = typer.Option(False, "--sdists", help="pypi: also mirror every kept release's sdist."),
    req: list[str] = typer.Option(None, "--req", help="pypi: a requirement to resolve with the others, "
                                                     "e.g. 'numpy<2' (repeatable)."),
    requirements_file: str = typer.Option(None, "--requirements-file",
                                          help="pypi: a requirements.txt-style file, relative to mmw.toml."),
    folder: str = typer.Option(None, "--folder", help="local: the folder of .deb files (relative to mmw.toml)."),
    structured: bool = typer.Option(False, "--structured",
                                    help="local: a dists/{suite}/{component}/ layout instead of flat."),
    suite: str = typer.Option(None, "--suite", help="local: the suite (with --structured; default stable)."),
    component: str = typer.Option(None, "--component",
                                  help="local: the component (with --structured; default main)."),
    key: str = typer.Option(None, "--key", help="local: the signing key's name (default: one is "
                                                "generated, named after the repository). apt: a file with the "
                                                "public key of the one repository added."),
    key_url: str = typer.Option(None, "--key-url", help="apt: where the one repository added keeps its public key; "
                                                        "each sync fetches it and serves it at its own path."),
    deb_src: bool = typer.Option(None, "--deb-src/--no-deb-src", help="apt: source packages too, or not (default: "
                                                                      "as the file says)."),
    check: bool = typer.Option(False, "--check", help="pypi: resolve the requirements for each target; vscode: look "
                                                      "the ids up. Says what upstream has; writes nothing."),
    contents: bool = typer.Option(False, "--contents",
                                  help="local: Contents files, so apt-file finds these packages "
                                       "(slower to sync and sign)."),
):
    """Add sources from a sources.list or deb822 .sources file — or the VS Code source.

    Everything is taken from the file — no discovery, no prompts:

      mmw add -f /etc/apt/sources.list.d/ubuntu.sources
      cat ubuntu.sources | mmw add
      mmw add --url https://example.com/repo.list --dry-run
      mmw add -f /etc/apt/sources.list.d --keys-dir /path/to/keyrings
      mmw add vscode --kind extensions --top-n 200 --platform linux-x64
      mmw add pypi --python 3.12 --platform linux-glibc --arch amd64 --all
      mmw add local --folder ./debs --url https://tools.lan/apt
    """
    given = {"--file": file, "--url": url, "--label": label, "--keys-dir": keys_dir, "--arch": arch,
             "--kind": kind, "--platform": platform, "--quality": quality, "--top-n": top_n, "--id": ext_id,
             "--ids-file": ids_file, "--all": all_, "--prerelease": prerelease, "--python": python,
             "--glibc": glibc, "--musl": musl, "--macos": macos, "--sdists": sdists, "--req": req,
             "--requirements-file": requirements_file, "--folder": folder, "--structured": structured,
             "--suite": suite, "--component": component, "--key": key, "--contents": contents,
             "--key-url": key_url, "--deb-src": deb_src is not None, "--check": check}
    kind_name = what if what in _ADD_FLAGS else "apt"
    foreign = [flag for flag, value in given.items() if value and flag not in _ADD_FLAGS[kind_name]]
    if foreign:
        typer.echo(f"mmw add {'' if kind_name == 'apt' else kind_name + ' '}does not take "
                   f"{', '.join(foreign)}.", err=True)
        raise typer.Exit(2)
    if what == "local":
        from mmw.commands.add_local import run as run_local
        raise typer.Exit(run_local(
            _cfg_dir(), folder=folder, url=url, structured=structured, suite=suite,
            component=component, key=key, contents=contents, dry_run=dry_run, echo=typer.echo))
    if what == "pypi":
        from mmw.commands.add_pypi import run as run_pypi
        raise typer.Exit(run_pypi(
            _cfg_dir(), pythons=python, platforms=platform, arches=arch, glibc=glibc, musl=musl,
            macos=macos, sdists=sdists, all_=all_, dry_run=dry_run, echo=typer.echo,
            requirements=req, requirements_file=requirements_file, check=check))
    if what is not None:
        if what != "vscode":
            typer.echo(f"Unknown source kind {what!r} — use `mmw add vscode`, `mmw add pypi` or "
                       "`mmw add local`, or no argument for apt files.", err=True)
            raise typer.Exit(2)
        from mmw.commands.add_vscode import run as run_vscode
        raise typer.Exit(run_vscode(
            _cfg_dir(), kinds=kind, platforms=platform, qualities=quality, top_n=top_n,
            ids=ext_id, ids_file=ids_file, all_=all_, prerelease=prerelease,
            dry_run=dry_run, echo=typer.echo, check=check))
    if arch and len(arch) > 1:
        typer.echo("apt files take one --arch (the default for records that state none).", err=True)
        raise typer.Exit(2)
    from mmw.commands.add import run
    code = run(file=file, url=url, label=label, arch=arch[0] if arch else "", keys_dir=keys_dir,
               deb_src=deb_src, key=key, key_url=key_url, dry_run=dry_run, cfg_dir=_cfg_dir(), echo=typer.echo)
    raise typer.Exit(code)


source_app = typer.Typer(help="The repositories mmw.toml mirrors: list, change, remove or check them (mmw add adds).",
                         no_args_is_help=True)
app.add_typer(source_app, name="source")
_ALL = "'all' for every one"


@source_app.command("list")
def cmd_source_list():
    """Every configured repository and what it mirrors."""
    from mmw.commands.source import list_
    raise typer.Exit(list_(_cfg_dir()))


@source_app.command("edit")
def cmd_source_edit(
    ref: str = typer.Argument(..., metavar="NAME", help="The repository: its name or URL"),
    name: str = typer.Option(None, "--name", help="Rename it"),
    url: str = typer.Option(None, "--url", help="apt, folder: its address. Another address is another repository"),
    label: str = typer.Option(None, "--label", help="Its key group: keys/LABEL/"),
    type_: str = typer.Option(None, "--type", help="apt: apt (a dists/ tree) or apt-flat"),
    suite: list[str] = typer.Option(None, "--suite", help=f"apt: mirror these suites, {_ALL} (repeatable). folder: its suite"),
    component: list[str] = typer.Option(None, "--component", help=f"apt: these components, {_ALL}. folder: its component"),
    arch: list[str] = typer.Option(None, "--arch", help=f"apt, pypi: these architectures, {_ALL}"),
    suite_components: list[str] = typer.Option(None, "--suite-components", metavar="SUITE=COMP[,COMP]",
                                               help="apt: this suite's own components (repeatable; 'none' clears them)"),
    deb_src: bool = typer.Option(None, "--deb-src/--no-deb-src", help="apt: source packages too"),
    dist_upgrade: bool = typer.Option(None, "--dist-upgrade/--no-dist-upgrade", help="apt: Ubuntu's upgrade files too"),
    key: str = typer.Option(None, "--key", help="apt: a file with its public key. folder: the signing key's name"),
    key_url: str = typer.Option(None, "--key-url", help="apt: where its public key is, fetched at each sync ('none' clears it)"),
    no_key: bool = typer.Option(False, "--no-key", help="apt: forget its key"),
    extra_file: list[str] = typer.Option(None, "--extra-file", metavar="URL",
                                         help="apt: also mirror this file at its own path (repeatable; 'none' clears them)"),
    kind: list[str] = typer.Option(None, "--kind", help=f"vscode: extensions, desktop, server, or {_ALL}"),
    platform: list[str] = typer.Option(None, "--platform", help=f"vscode, pypi: these platforms, {_ALL}"),
    quality: list[str] = typer.Option(None, "--quality", help=f"vscode: stable, insider, {_ALL}"),
    top_n: str = typer.Option(None, "--top-n", help="vscode: the N most-installed extensions, or none"),
    ext_id: list[str] = typer.Option(None, "--id", help="vscode: these extension ids instead ('none' clears them)"),
    ids_file: Path = typer.Option(None, "--ids-file", help="vscode: the ids in this file, one per line, instead"),
    all_: bool = typer.Option(None, "--all/--no-all", help="vscode: every extension; pypi: every project"),
    prerelease: bool = typer.Option(None, "--prerelease/--no-prerelease", help="vscode: prereleases too"),
    python: list[str] = typer.Option(None, "--python", help=f"pypi: these Pythons, {_ALL}"),
    glibc: str = typer.Option(None, "--glibc", help="pypi: oldest far-side glibc"),
    musl: str = typer.Option(None, "--musl", help="pypi: oldest far-side musl"),
    macos: str = typer.Option(None, "--macos", help="pypi: oldest far-side macOS"),
    sdists: bool = typer.Option(None, "--sdists/--no-sdists", help="pypi: every kept release's sdist too"),
    req: list[str] = typer.Option(None, "--req", help="pypi: these requirements instead ('none' clears them)"),
    requirements_file: str = typer.Option(None, "--requirements-file", help="pypi: a requirements file, or none"),
    folder: str = typer.Option(None, "--folder", help="folder: where its .debs are"),
    structured: bool = typer.Option(None, "--structured/--flat", help="folder: a dists/ layout"),
    contents: bool = typer.Option(None, "--contents/--no-contents", help="folder: Contents files for apt-file"),
):
    """Change a repository: what you name is replaced, the rest stays. This is how
    a selection is narrowed (mmw add only ever widens one).

      mmw source edit ubuntu --suite noble --suite noble-updates --arch amd64
      mmw source edit vscode --top-n 300

    How many points it keeps: mmw keep.
    """
    from mmw.commands.add_vscode import _read_ids
    from mmw.commands.source import edit
    ids = ext_id
    if ids_file is not None:
        try:
            ids = [*(ext_id or []), *_read_ids(ids_file)]
        except OSError as e:
            typer.echo(f"Not saved: {e}", err=True)
            raise typer.Exit(1) from None
    given = {"name": name, "url": url, "label": label, "type": type_, "suite": suite, "component": component,
             "arch": arch, "suite_components": suite_components, "deb_src": deb_src, "dist_upgrade": dist_upgrade,
             "key": key, "key_url": key_url, "no_key": no_key or None, "extra_file": extra_file, "kind": kind,
             "platform": platform, "quality": quality, "top_n": top_n, "ids": ids, "all": all_,
             "prerelease": prerelease, "python": python, "glibc": glibc, "musl": musl, "macos": macos,
             "sdists": sdists, "req": req, "requirements_file": requirements_file, "folder": folder,
             "structured": structured, "contents": contents}
    raise typer.Exit(edit(_cfg_dir(), ref, {k: v for k, v in given.items() if v is not None and v != []}))


@source_app.command("remove")
def cmd_source_remove(
    refs: list[str] = typer.Argument(..., metavar="NAME...", help="The repositories: names or URLs"),
    yes: bool = typer.Option(False, "--yes", "-y", help="Don't ask"),
):
    """Take repositories out of mmw.toml. Downloaded files are kept (mmw prune deletes them)."""
    from mmw.commands.source import remove
    raise typer.Exit(remove(_cfg_dir(), refs, yes=yes))


@source_app.command("check")
def cmd_source_check(ref: str = typer.Argument(..., metavar="NAME", help="The repository: its name or URL")):
    """What upstream has for it: an APT repository's suites, components and architectures, whether a
    PyPI list resolves for each target, whether each VS Code extension id exists. Saves nothing."""
    from mmw.commands.source import run_check
    raise typer.Exit(run_check(_cfg_dir(), ref))


network_app = typer.Typer(help="The networks mmw publishes and transfers to: list, add, change or remove them.",
                          no_args_is_help=True)
app.add_typer(network_app, name="network")

_SELECT = typer.Option(None, "--select", metavar="REPO[:DIM=V,V…]",
                       help="Include this repository (name or URL), all of it or part: "
                            "ubuntu:suites=noble,noble-updates:arches=amd64 (repeatable). 'all': every repository, "
                            "ones added later too")
_NET_ROOT = typer.Option(None, "--root", help="The directory it is published into ('none': it isn't)")
_NET_BUNDLES = typer.Option(None, "--bundle-dir", help="Where its bundles and stages are written ('none': nowhere)")
_NET_RETENTION = typer.Option(None, "--retention", help="How long releases that left the mirror stay published (PyPI): "
                                                        "current, forever or days like 90d")
_NET_PRUNE = typer.Option(None, "--prune/--no-prune", help="Publish removes files no longer in the mirror")
_NET_UPGRADE = typer.Option(None, "--dist-upgrade/--no-dist-upgrade", help="Serve Ubuntu's release-upgrade files")
_NET_HISTORY = typer.Option(None, "--history/--no-history", help="Each transfer carries every point since the last, "
                                                                 "not only the newest")
_NET_CERTS = typer.Option(None, "--certs/--no-certs", help="HTTPS for its hostnames")
_NET_NGINX = typer.Option(None, "--nginx/--no-nginx", help="Its nginx setup")
_NET_ARCH = typer.Option(None, "--runtime-arch", help="The far side's machines: x86_64, aarch64 (repeatable)")
_NET_PYTHON = typer.Option(None, "--runtime-python", help="The Python mmw's installer ships, like 3.12")
_NET_KEYS = typer.Option(None, "--carry-key", help="A signing key whose PRIVATE part rides every bundle (repeatable; "
                                                   "'none' clears them)")
_DELETE_FILES = typer.Option(False, "--delete-files", help="Also delete the published files nothing uses any more")


@network_app.command("list")
def cmd_network_list():
    """Every network: where it is published, what it includes, its options."""
    from mmw.commands.network import list_
    raise typer.Exit(list_(_cfg_dir()))


@network_app.command("add")
def cmd_network_add(
    name: str = typer.Argument(..., help="Letters, digits, '.', '_' and '-'"),
    select: list[str] = _SELECT, root: str = _NET_ROOT, bundle_dir: str = _NET_BUNDLES,
    retention: str = _NET_RETENTION, prune: bool = _NET_PRUNE, dist_upgrade: bool = _NET_UPGRADE,
    history: bool = _NET_HISTORY, certs: bool = _NET_CERTS, nginx: bool = _NET_NGINX,
    runtime_arch: list[str] = _NET_ARCH, runtime_python: str = _NET_PYTHON, carry_key: list[str] = _NET_KEYS,
):
    """Add a network: `mmw network add lab --select ubuntu --root /srv/www/lab`."""
    from mmw.commands.network import add
    raise typer.Exit(add(_cfg_dir(), name, select=select, root=root, bundle_dir=bundle_dir, retention=retention,
                         prune=prune, dist_upgrade=dist_upgrade, history=history, certs=certs, nginx=nginx,
                         runtime_arches=runtime_arch or None, runtime_python=runtime_python,
                         carry_keys=carry_key or None))


@network_app.command("edit")
def cmd_network_edit(
    name: str = typer.Argument(..., help="The network"),
    new_name: str = typer.Option(None, "--name", help="Rename it: its certificates and transfer records follow"),
    select: list[str] = _SELECT,
    unselect: list[str] = typer.Option(None, "--unselect", metavar="REPO", help="Leave this repository out (repeatable)"),
    root: str = _NET_ROOT, bundle_dir: str = _NET_BUNDLES,
    retention: str = _NET_RETENTION, prune: bool = _NET_PRUNE, dist_upgrade: bool = _NET_UPGRADE,
    history: bool = _NET_HISTORY, certs: bool = _NET_CERTS, nginx: bool = _NET_NGINX,
    runtime_arch: list[str] = _NET_ARCH, runtime_python: str = _NET_PYTHON, carry_key: list[str] = _NET_KEYS,
    delete_files: bool = _DELETE_FILES, yes: bool = typer.Option(False, "--yes", "-y", help="Don't ask"),
):
    """Change a network: what you name is replaced, the rest stays."""
    from mmw.commands.network import edit
    raise typer.Exit(edit(_cfg_dir(), name, new_name=new_name, select=select, unselect=unselect, root=root,
                          bundle_dir=bundle_dir, retention=retention, prune=prune, dist_upgrade=dist_upgrade,
                          history=history, certs=certs, nginx=nginx, runtime_arches=runtime_arch or None,
                          runtime_python=runtime_python, carry_keys=carry_key or None,
                          delete_files=delete_files, yes=yes))


@network_app.command("remove")
def cmd_network_remove(
    name: str = typer.Argument(..., help="The network"), delete_files: bool = _DELETE_FILES,
    yes: bool = typer.Option(False, "--yes", "-y", help="Don't ask"),
):
    """Remove a network, its transfer records and its custom packages. Repository history stays."""
    from mmw.commands.network import remove
    raise typer.Exit(remove(_cfg_dir(), name, delete_files=delete_files, yes=yes))


@app.command("settings")
def cmd_settings(
    mirror_dir: Path = typer.Option(None, "--mirror-dir", help="The pool directory. Moves nothing: move it yourself"),
    max_connections: int = typer.Option(None, "--max-connections", min=1, max=config.MAX_THREADS, help="Parallel downloads"),
    disk_write_threads: int = typer.Option(None, "--disk-write-threads", min=1, max=config.MAX_THREADS,
                                           help="Hardlinks and deletes in flight per job"),
    disk_read_threads: int = typer.Option(None, "--disk-read-threads", min=1, max=config.MAX_THREADS,
                                          help="Stats and small reads in flight per job"),
    disk_readahead: int = typer.Option(None, "--disk-readahead", min=0, max=config.MAX_READAHEAD,
                                       help="Files opened ahead of a bundle or hash stream (0: off)"),
    update_check: bool = typer.Option(None, "--update-check/--no-update-check", help="Look for a newer mmw at each start"),
    theme: str = typer.Option(None, "--theme", help="The TUI's colours"),
):
    """Show mmw's settings, or change some. The database moves with mmw move-database,
    history with mmw keep."""
    from mmw.commands.settings import run
    raise typer.Exit(run(_cfg_dir(), mirror_dir=mirror_dir, max_connections=max_connections,
                         disk_write_threads=disk_write_threads, disk_read_threads=disk_read_threads,
                         disk_readahead=disk_readahead, update_check=update_check, theme=theme))


@app.command("wipe")
def cmd_wipe(yes: bool = typer.Option(False, "--yes", "-y", help="Don't ask")):
    """Delete the whole pool: every downloaded file and all history. mmw.toml, keys and
    published trees stay; the next sync downloads everything again."""
    from mmw.commands.wipe import run
    raise typer.Exit(run(_cfg_dir(), yes))


signing_key_app = typer.Typer(help="The keys mmw signs repositories with.", no_args_is_help=True)
app.add_typer(signing_key_app, name="signing-key")


@signing_key_app.command("generate")
def cmd_signing_key_generate(name: str = typer.Argument(..., help="A short name, e.g. tools")):
    """Make a new signing key (ed25519, no expiry)."""
    from mmw.commands.signing_key import generate
    raise typer.Exit(generate(_cfg_dir(), name))


@signing_key_app.command("import")
def cmd_signing_key_import(name: str = typer.Argument(..., help="The name mmw will know it by"),
                           file: Path = typer.Option(None, "--file", "-f",
                                                     help="An armoured private key ('-' or omitted: stdin)")):
    """Import an armoured private key to sign with."""
    from mmw.commands.signing_key import import_
    raise typer.Exit(import_(_cfg_dir(), name, file))


@signing_key_app.command("export")
def cmd_signing_key_export(name: str = typer.Argument(...),
                           private: bool = typer.Option(False, "--private",
                                                        help="The private key (anyone holding it can sign as you)")):
    """Print a key, armoured: the public half unless --private."""
    from mmw.commands.signing_key import export
    raise typer.Exit(export(_cfg_dir(), name, private))


@signing_key_app.command("list")
def cmd_signing_key_list():
    """The signing keys, and which repositories each signs."""
    from mmw.commands.signing_key import list_
    raise typer.Exit(list_(_cfg_dir()))


@signing_key_app.command("remove")
def cmd_signing_key_remove(name: str = typer.Argument(...)):
    """Delete a key no repository signs with."""
    from mmw.commands.signing_key import remove
    raise typer.Exit(remove(_cfg_dir(), name))


@app.command("sources-file")
def cmd_sources_file(
    name: str = typer.Argument(..., help="The repository's name"),
    fmt: str = typer.Option("deb822", "--format",
                            help="deb822 (Ubuntu 24.04+, Debian 12+) or list (one line: jammy, Debian 11)"),
    network: str = typer.Option(None, "--network", "-n",
                                help="An upstream mirror with custom packages: as this network serves it"),
):
    """Print the sources file a client saves in /etc/apt/sources.list.d/ — for a folder
    repository, or (with --network) an upstream mirror a network adds packages to."""
    from mmw.commands.sources_file import run
    raise typer.Exit(run(_cfg_dir(), name, fmt, network))


packages_app = typer.Typer(help="Your own .debs: into a folder repository, or into an upstream "
                                "mirror as one network serves it.", no_args_is_help=True)
app.add_typer(packages_app, name="packages")


@packages_app.command("add")
def cmd_packages_add(
    paths: list[Path] = typer.Argument(..., help=".deb files or folders of them"),
    into: str = typer.Option(..., "--into", help="The repository: a folder repository or an upstream mirror"),
    network: str = typer.Option(None, "--network", "-n", help="Upstream mirrors: the network that serves them"),
    suite: str = typer.Option(None, "--suite", help="Upstream: the suite (default: the first it publishes)"),
    component: str = typer.Option(None, "--component", help="Upstream: the component (default main)"),
    resign: str = typer.Option(None, "--resign", metavar="KEY",
                               help="Upstream: re-sign it with this mmw key (clients trust that key instead)"),
    unsigned: bool = typer.Option(False, "--unsigned",
                                  help="Upstream: serve it unsigned — unsafe, clients need [trusted=yes]"),
    on_clash: str = typer.Option(None, "--on-clash", help="keep or drop a deb that clashes with upstream's "
                                                          "(default: ask on a terminal, else keep)"),
):
    """Add .debs to a repository."""
    from mmw.commands.packages import add
    if on_clash not in (None, "keep", "drop"):
        typer.echo("--on-clash is keep or drop", err=True)
        raise typer.Exit(2)
    raise typer.Exit(add(_cfg_dir(), paths, into=into, network=network, suite=suite, component=component,
                         resign=resign, unsigned=unsigned, on_clash=on_clash))


@packages_app.command("list")
def cmd_packages_list(network: str = typer.Option(None, "--network", "-n", help="Only this network's")):
    """Every custom .deb, by repository."""
    from mmw.commands.packages import list_
    raise typer.Exit(list_(_cfg_dir(), network))


@packages_app.command("remove")
def cmd_packages_remove(
    filename: str = typer.Argument(..., help="The .deb's file name"),
    into: str = typer.Option(..., "--into", help="The repository it is in"),
    network: str = typer.Option(None, "--network", "-n", help="Upstream mirrors: the network"),
):
    """Remove a custom .deb (the next sync or publish drops it from the index)."""
    from mmw.commands.packages import remove
    raise typer.Exit(remove(_cfg_dir(), filename, into=into, network=network))


@packages_app.command("signing")
def cmd_packages_signing(
    into: str = typer.Argument(..., help="The upstream mirror"),
    network: str = typer.Option(..., "--network", "-n"),
    resign: str = typer.Option(None, "--resign", metavar="KEY", help="Re-sign with this mmw key"),
    unsigned: bool = typer.Option(False, "--unsigned", help="Serve unsigned (unsafe: clients need trusted=yes)"),
    upstream: bool = typer.Option(False, "--upstream", help="Keep upstream's signature (no custom packages)"),
    contents: bool = typer.Option(None, "--contents/--no-contents",
                                  help="Keep Contents files right for apt-file (can make signing much slower)"),
    drop_valid_until: bool = typer.Option(None, "--drop-valid-until/--keep-valid-until",
                                          help="Re-signing: drop Valid-Until, so an airgapped copy never "
                                               "expires (a client can no longer tell it is stale)"),
):
    """How a network serves an upstream mirror it adds packages to."""
    from mmw.commands.packages import signing
    raise typer.Exit(signing(_cfg_dir(), into, network=network, resign=resign, unsigned=unsigned,
                             upstream=upstream, contents=contents, drop_valid_until=drop_valid_until))


@app.command("move-database")
def cmd_move_database(
    path: Path = typer.Argument(..., help="New path for the pool database file, e.g. on a fast disk"),
):
    """Move the pool database (settings.database) and point mmw.toml at it."""
    from mmw.commands.move_database import run
    raise typer.Exit(run(_cfg_dir(), path))


@app.command("merge")
def cmd_merge(
    older: str = typer.Argument(..., help="The repository to fold in: its name, label or URL"),
    newer: str = typer.Argument(..., help="The repository it is: its history goes here"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Say what would move; change nothing"),
    yes: bool = typer.Option(False, "--yes", "-y", help="Merge without asking"),
):
    """Make one repository of an archive configured under two URLs (http and
    https, or a renamed host): OLDER's points join NEWER's history, an
    identical Release kept once, and OLDER leaves the config."""
    from mmw.commands.merge import run
    from mmw.core import config
    raise typer.Exit(run(config.load(_cfg_dir()), _cfg_dir(), older, newer, dry_run=dry_run, yes=yes))


@app.command("prune")
def cmd_prune(
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Report what would be removed without deleting anything"),
    yes: bool = typer.Option(
        False, "--yes", "-y", help="Skip the confirmation prompt (implied when not a TTY)"),
    costs: bool = typer.Option(
        False, "--costs", help="Preview what each keep_points choice would free, per repository "
                               "(implies --dry-run; reads the pool once per choice)"),
):
    """Remove orphaned pool packages not referenced by any mirror."""
    from mmw.commands.prune import run
    raise typer.Exit(run(_cfg_dir(), dry_run=dry_run, yes=yes, costs=costs))


@app.command("certs")
def cmd_certs(
    network: str = typer.Option(None, "--network", "-n", help="Generate certs for a specific network by name"),
    dry_run: bool = typer.Option(
        False, "--dry-run",
        help="Report what would be generated without writing any key material.",
    ),
    ca: Path = typer.Option(
        None, "--ca",
        help="CA certificate to sign with (PEM). With --ca-key, writes mirror.crt; "
             "the next publish/bundle then serves HTTPS.",
    ),
    ca_key: Path = typer.Option(
        None, "--ca-key",
        help="The CA's private key (PEM). Prompted for its passphrase if encrypted, "
             "or set MMW_CA_PASSPHRASE.",
    ),
    days: int = typer.Option(730, "--days", min=1, max=36500, help="Validity of the signed certificate."),
):
    """Generate (or refresh) TLS key/CSR material for `certs = true` networks,
    and sign it with your CA.

      mmw certs                                  # key + CSR, and check any signed cert
      mmw certs -n lab --ca ca.crt --ca-key ca.key
    """
    from mmw.commands.certs import run
    raise typer.Exit(run(_cfg_dir(), network=network, dry_run=dry_run,
                         ca=ca, ca_key=ca_key, days=days))


@app.command("bundle")
def cmd_bundle(
    network: str = typer.Option(None, "--network", "-n", help="Bundle one network by name"),
    out: Path = typer.Option(None, "--out", "-o",
                             help="Write here instead of the network's bundle_dir. "
                                  "'-' streams the tar to stdout (needs -n)."),
    allow_incomplete: bool = typer.Option(
        False, "--allow-incomplete",
        help="Bundle even if the pool cannot serve everything the indexes promise. "
             "The gap is invisible in the bundle and surfaces as a 404 during "
             "`apt install` on the far side, so you are told exactly what is missing.",
    ),
    since: str = typer.Option(None, "--since", help="Send what the far side lacks, as it was on DATE "
                              "(a kept bundle's manifest, else this side's points)"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Preview retained point ranges and payload without writing a transfer."),
    until: str = typer.Option(None, "--until", help="Carry each suite's newest retained point at or before DATE; never requests a far-side rollback."),
    bundles: list[Path] = typer.Option(None, "--bundles", help="Search kept bundles here too (repeatable)"),
    repo: list[str] = typer.Option(
        None, "--repo", help="Only this repository (URL or name; repeatable). Needs -n."),
    installer: bool = typer.Option(
        False, "--installer", help="Include mmw installer: write mmw-<version>-<arch>.tar beside it, "
                                   "for a far side to install mmw from."),
    runtime_wheel: Path = typer.Option(
        None, "--runtime-wheel", help="The mmw wheel the installer ships (default: this checkout's own "
                                      "build, or PyPI's for a release)."),
    history: bool = typer.Option(
        None, "--history/--newest", help="mmw far side: every point since the last bundle, or each suite's "
                                         "newest (default: the network's `history`)."),
    whole: list[str] = typer.Option(
        None, "--whole", help="Send this part in full whatever --since says — what the far side never had: "
                              "[REPO:]DIMENSION=VALUE[,VALUE], DIMENSION one of arches, components, suites; "
                              "e.g. ubuntu:arches=i386 (repeatable)."),
    full: bool = typer.Option(False, "--full", help="Carry every file again, sent before or not."),
):
    """Transfer recorded points: from each repository's last transfer to its
    latest recorded points. Use --since / --until for earlier dates."""
    from mmw.commands.bundle import run
    raise typer.Exit(run(_cfg_dir(), network=network, out=out,
                         allow_incomplete=allow_incomplete,
                         repos=repo or None,
                         installer=installer, runtime_wheel=runtime_wheel, history=history, full=full,
                         since=since, kept=bundles, until=until, dry_run=dry_run, whole=whole or None))


@app.command("stage")
def cmd_stage(
    network: str = typer.Option(..., "--network", "-n", help="The network to stage"),
    out: Path = typer.Option(None, "--out", "-o",
                             help="Directory to stage into instead of the network's bundle_dir"),
    allow_incomplete: bool = typer.Option(
        False, "--allow-incomplete",
        help="Stage even if the pool cannot serve everything the indexes promise."),
    since: str = typer.Option(None, "--since", help="Send what the far side lacks as of DATE, "
                              "from a kept manifest or retained points"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Preview retained point ranges and payload without writing a transfer."),
    until: str = typer.Option(None, "--until", help="Carry each suite's newest retained point at or before DATE; never requests a far-side rollback."),
    bundles: list[Path] = typer.Option(None, "--bundles", help="Search kept bundles here too (repeatable)"),
    repo: list[str] = typer.Option(
        None, "--repo", help="Only this repository (URL or name; repeatable)."),
    installer: bool = typer.Option(
        False, "--installer", help="Include mmw installer: write mmw-<version>-<arch>.tar beside it, "
                                   "for a far side to install mmw from."),
    runtime_wheel: Path = typer.Option(
        None, "--runtime-wheel", help="The mmw wheel the installer ships (default: this checkout's own "
                                      "build, or PyPI's for a release)."),
    history: bool = typer.Option(
        None, "--history/--newest", help="mmw far side: every point since the last bundle, or each suite's "
                                         "newest (default: the network's `history`)."),
    whole: list[str] = typer.Option(
        None, "--whole", help="Send this part in full whatever --since says — what the far side never had: "
                              "[REPO:]DIMENSION=VALUE[,VALUE], DIMENSION one of arches, components, suites; "
                              "e.g. ubuntu:arches=i386 (repeatable)."),
    full: bool = typer.Option(False, "--full", help="Carry every file again, sent before or not."),
):
    """Lay a bundle out as a directory of hardlinks to the pool — the same
    members as `mmw bundle`, almost no disk — to tar, rsync or inspect without
    mmw."""
    from mmw.commands.stage import run
    raise typer.Exit(run(_cfg_dir(), network=network, out=out, allow_incomplete=allow_incomplete,
                         repos=repo or None,
                         installer=installer, runtime_wheel=runtime_wheel, history=history, full=full,
                         since=since, kept=bundles, until=until, dry_run=dry_run, whole=whole or None))


@app.command("installer")
def cmd_installer(
    out: Path = typer.Option(Path("."), "--out", "-o", help="Directory to write mmw-<version>-<arch>.tar into (default: here)"),
    network: str = typer.Option(
        None, "--network", "-n", help="Take the architectures and Python from this network's "
                                      "runtime_arches and runtime_python"),
    runtime_wheel: Path = typer.Option(
        None, "--runtime-wheel", help="The mmw wheel to ship (default: this checkout's own build, "
                                      "or PyPI's for a release)."),
):
    """Write mmw's installer on its own: `tar -xf mmw-….tar && sh mmw-…/install.sh`
    on the far side puts mmw on the path, offline."""
    from mmw.commands.installer import run
    raise typer.Exit(run(_cfg_dir(), out=out, network=network, runtime_wheel=runtime_wheel))


site_app = typer.Typer(
    help="mmw on the far side of the airgap: apply bundles to your mirror's roots, serve any kept version.",
    no_args_is_help=True,
)
app.add_typer(site_app, name="site")
_ROOT = typer.Option(None, "--root", help="Any root of the mirror — a folder or [user@]host:/path "
                                          "(default: the one this machine has opened)")
_BREAK_LOCK = typer.Option(False, "--break-lock", help="Clear a lock a dead run left behind")
_REPO = typer.Argument(..., help="Repository (URL or name)")
_YES = typer.Option(False, "--yes", help="Don't ask")
_VERSION_HELP = ("A date (2026-11-03, 3nov), a label, or a point's digest (6+ hex) — "
                 "see mmw site history")
_TRACK = typer.Option(None, "--track", help="Only this suite (bookworm, bookworm-updates, …)")


@site_app.command("apply")
def cmd_site_apply(src: str = typer.Argument(..., help="A bundle .tar, a stage directory, or - for stdin"),
                   root: list[str] = typer.Option(
                       None, "--root", help="HOST=PATH: put a new hostname in the root at PATH "
                                            "('*'=PATH: every new hostname). Known hostnames go where they are."),
                   forward: list[str] = typer.Option(None, "--forward",
                                                     help="Also move this held repository forward"),
                   forward_all: bool = typer.Option(False, "--forward-all",
                                                    help="Move every held repository forward"),
                   dry_run: bool = typer.Option(False, "--dry-run", help="Check it; change nothing"),
                   yes: bool = typer.Option(False, "--yes", help="Apply even into a root that held a mirror and "
                                                                 "is empty now (else it asks: it may be an "
                                                                 "unmounted share), or over a mirror mmw "
                                                                 "didn't make, replacing its files"),
                   deploy: list[str] = typer.Option(
                       None, "--deploy", help="Another network's bundle: also deploy this repository (its "
                                              "label), which this mirror doesn't hold yet"),
                   hold: list[str] = typer.Option(None, "--hold", help="Store this repository's new points and hold it "
                                                                       "at what it serves (repeatable)"),
                   break_lock: bool = _BREAK_LOCK):
    """Apply a bundle: each hostname goes to its root, everything is checked
    before anything served changes, and held repositories keep serving what
    they serve. The first apply makes the roots it names. Another network's
    bundle merges its repositories' history; its network files stay out.
    Ctrl-C stops before the next hostname, holding the rest (as the TUI's
    Stop); Ctrl-C again stops at once."""
    from mmw.commands.site import apply
    raise typer.Exit(apply(src, root, forward, forward_all, dry_run, break_lock, yes, deploy=deploy, hold=hold))


@site_app.command("adopt")
def cmd_site_adopt(path: Path = typer.Argument(..., help="A folder holding APT trees mmw didn't make "
                                                          "(on another machine: [user@]host:/path)"),
                   root: Path = typer.Option(None, "--root", help="A root of the mirror to adopt into"),
                   repo: str = typer.Option(None, "--repo", help="Adopt into this repository (label or key)"),
                   as_base: str = typer.Option(None, "--as", help="HOST/PATH a new repository is served at "
                                                                 "(deb.debian.org/debian)"),
                   key: Path = typer.Option(None, "--key", help="Upstream's public key, to check signatures with "
                                                               "(default: the keys this mirror serves)"),
                   unverified: bool = typer.Option(False, "--unverified", hidden=True,
                                                   help="Ignored: adopting without a key always marks "
                                                        "'signature not checked'"),
                   dry_run: bool = typer.Option(False, "--dry-run", help="Find and check; adopt nothing"),
                   yes: bool = _YES, break_lock: bool = _BREAK_LOCK):
    """Take over APT trees mmw didn't make: each found, checked against its
    Release and indexes, and linked into the store as a point of its suite —
    the newest served. The trees themselves are never changed. A folder on
    another machine, or a root over ssh, is adopted there: mmw runs on that
    host, over ssh."""
    from mmw.commands.site import adopt
    raise typer.Exit(adopt(path, root, repo, as_base, key, unverified, dry_run, yes, break_lock))


@site_app.command("check-signatures")
def cmd_site_check_signatures(root: Path = typer.Option(None, "--root", help="Any root of the mirror — a folder or "
                                                        "[user@]host:/path (default: the one this machine has opened)"),
                              key: Path = typer.Option(None, "--key", help="Upstream's public key "
                                                       "(default: the keys this mirror serves)"),
                              break_lock: bool = _BREAK_LOCK):
    """Check the signatures of points adopted without a key; each that
    verifies stops saying 'signature not checked'. A root over ssh is
    checked on its host. Exit 1 when one doesn't verify or can't be checked."""
    from mmw.commands.site import check_signatures
    raise typer.Exit(check_signatures(root, key, break_lock))


@site_app.command("adopted")
def cmd_site_adopted(root: Path = typer.Option(None, "--root", help="Any root of the mirror — a folder or "
                                               "[user@]host:/path (default: the one this machine has opened)"),
                     remove: Path = typer.Option(None, "--remove", help="Delete this adopted tree (HOST:/PATH as "
                                                 "listed, for one over ssh)"),
                     yes: bool = _YES):
    """The trees adopted from, each with what removing it frees; --remove one
    once you're satisfied (what was adopted stays served)."""
    from mmw.commands.site import adopted
    raise typer.Exit(adopted(root, remove, yes))


@site_app.command("open")
def cmd_site_open(path: str = typer.Argument(..., help="A root of a mirror: a folder, or [user@]host:/path over ssh"),
                  install: Path = typer.Option(None, "--install", help="Push this mmw installer (mmw-<version>-<arch>.tar) "
                                                                       "to the ssh host first, over the same key-based ssh"),
                  new: bool = typer.Option(False, "--new", help="PATH is an empty folder: make it another root of the "
                                                                "mirror this machine has opened"),
                  root: Path = typer.Option(None, "--root", help="With --new: any root of the mirror it joins "
                                                                 "(default: the one this machine has opened)")):
    """Remember a root on this machine, so commands and the TUI find its mirror."""
    if new and install is not None or root is not None and not new:
        typer.echo("--new doesn't go with --install, and --root needs --new", err=True)
        raise typer.Exit(2)
    if new:
        from mmw.commands.site import new_root
        raise typer.Exit(new_root(path, root))
    from mmw.commands.site import open_root
    raise typer.Exit(open_root(path, install))


@site_app.command("roots")
def cmd_site_roots(root: Path = _ROOT):
    """The mirror's roots: where each is, its hostnames, its nginx setup and
    HTTPS (signed by which CA and until when, expiring, expired, or off), or MISSING."""
    from mmw.commands.site import roots
    raise typer.Exit(roots(root))


site_key_app = typer.Typer(help="The far side's signing keys: site layers re-sign with them.",
                           no_args_is_help=True)
site_app.add_typer(site_key_app, name="signing-key")


def _site_keys(root):
    from mmw.commands.signing_key import site_keyring
    try:
        return site_keyring(root)
    except (FileNotFoundError, ValueError, LookupError) as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(1) from None


@site_key_app.command("generate")
def cmd_site_key_generate(name: str = typer.Argument(...), root: Path = _ROOT):
    """Make a signing key on this side."""
    from mmw.commands.signing_key import generate
    raise typer.Exit(generate(_cfg_dir(), name, _site_keys(root)[0]))


@site_key_app.command("import")
def cmd_site_key_import(name: str = typer.Argument(...),
                        file: Path = typer.Option(None, "--file", "-f", help="Armoured private key ('-': stdin)"),
                        root: Path = _ROOT):
    """Import an armoured private key to sign with."""
    from mmw.commands.signing_key import import_
    raise typer.Exit(import_(_cfg_dir(), name, file, _site_keys(root)[0]))


@site_key_app.command("export")
def cmd_site_key_export(name: str = typer.Argument(...), private: bool = typer.Option(False, "--private"),
                        root: Path = _ROOT):
    """Print a key, armoured: the public half unless --private."""
    from mmw.commands.signing_key import export
    raise typer.Exit(export(_cfg_dir(), name, private, _site_keys(root)[0]))


@site_key_app.command("list")
def cmd_site_key_list(root: Path = _ROOT):
    """This side's signing keys (carried ones included)."""
    from mmw.commands.signing_key import list_
    raise typer.Exit(list_(_cfg_dir(), _site_keys(root)[0]))


@site_key_app.command("remove")
def cmd_site_key_remove(name: str = typer.Argument(...), root: Path = _ROOT):
    """Delete a key no site layer signs with."""
    from mmw.commands.signing_key import remove
    keyring, in_use = _site_keys(root)
    raise typer.Exit(remove(_cfg_dir(), name, keyring, in_use))


site_packages_app = typer.Typer(help="Local .debs, wheels and sdists this site adds to a repository it serves.",
                                no_args_is_help=True)
site_app.add_typer(site_packages_app, name="packages")


@site_packages_app.command("add")
def cmd_site_packages_add(
    paths: list[Path] = typer.Argument(..., help=".deb files, wheels or sdists, or folders of them "
                                             "(searched all the way down)"),
    repo: str = typer.Option(None, "--repo", help="Repository (URL or name); wheels and sdists alone go "
                                                  "to PyPI, which is created when there is none"),
    suite: str = typer.Option(None, "--suite", help="Default: the first it has"),
    component: str = typer.Option(None, "--component", help="Default main"),
    resign: str = typer.Option(None, "--resign", metavar="KEY", help="Re-sign with this site key"),
    unsigned: bool = typer.Option(False, "--unsigned", help="Serve unsigned — unsafe, clients need trusted=yes"),
    on_clash: str = typer.Option(None, "--on-clash", help="keep or drop a deb that clashes with upstream's"),
    root: Path = _ROOT,
    yes: bool = typer.Option(False, "--yes", help="Make a new mirror even where one was and is empty now "
                                                  "(it may be an unmounted share)"),
):
    """Add local .debs to a repository this site serves, or wheels and sdists (a wheelhouse) to its
    PyPI mirror; it is served again with them, through every bundle after. With no mirror on this
    machine, a wheelhouse makes one at --root PATH, an empty folder."""
    from mmw.commands.site_packages import add
    if on_clash not in (None, "keep", "drop"):
        typer.echo("--on-clash is keep or drop", err=True)
        raise typer.Exit(2)
    raise typer.Exit(add(paths, repo=repo, suite=suite, component=component, resign=resign,
                         unsigned=unsigned, on_clash=on_clash, root=root, yes=yes))


@site_packages_app.command("list")
def cmd_site_packages_list(root: Path = _ROOT):
    """Every local .deb, wheel and sdist, by repository."""
    from mmw.commands.site_packages import list_
    raise typer.Exit(list_(root))


@site_packages_app.command("remove")
def cmd_site_packages_remove(filename: str = typer.Argument(...),
                             repo: str = typer.Option(..., "--repo"), root: Path = _ROOT):
    """Remove a local .deb, wheel or sdist; the repository is served again without it."""
    from mmw.commands.site_packages import remove
    raise typer.Exit(remove(filename, repo=repo, root=root))


@site_packages_app.command("signing")
def cmd_site_packages_signing(
    repo: str = _REPO,
    resign: str = typer.Option(None, "--resign", metavar="KEY"),
    unsigned: bool = typer.Option(False, "--unsigned"),
    upstream: bool = typer.Option(False, "--upstream"),
    contents: bool = typer.Option(None, "--contents/--no-contents",
                                  help="Keep Contents right for apt-file (can make signing much slower)"),
    drop_valid_until: bool = typer.Option(None, "--drop-valid-until/--keep-valid-until"),
    root: Path = _ROOT,
):
    """How this site serves a repository it adds local packages to."""
    from mmw.commands.site_packages import signing
    raise typer.Exit(signing(repo, resign=resign, unsigned=unsigned, upstream=upstream, contents=contents,
                             drop_valid_until=drop_valid_until, root=root))


@site_app.command("sources-file")
def cmd_site_sources_file(repo: str = _REPO,
                          fmt: str = typer.Option("deb822", "--format", help="deb822 or list"),
                          root: Path = _ROOT):
    """The sources file clients use for a repository with local packages."""
    from mmw.commands.site_packages import sources_file
    raise typer.Exit(sources_file(repo, fmt, root))


site_local_app = typer.Typer(help="Another mmw instance this site serves — its folder repositories — "
                                   "read, never written to.", no_args_is_help=True)
site_app.add_typer(site_local_app, name="local")


@site_local_app.command("add")
def cmd_site_local_add(path: Path = typer.Argument(..., help="The instance's directory (its mmw.toml)"),
                       network: str = typer.Option(..., "--network", "-n", help="Its network to serve"),
                       root: Path = _ROOT):
    """Serve another mmw instance's network here (kept current there by hand, cron or CI)."""
    from mmw.commands.site import local_add
    raise typer.Exit(local_add(path, network, root))


@site_local_app.command("list")
def cmd_site_local_list(root: Path = _ROOT):
    """The local instances this site serves."""
    from mmw.commands.site import local_list
    raise typer.Exit(local_list(root))


@site_local_app.command("remove")
def cmd_site_local_remove(network: str = typer.Argument(...), root: Path = _ROOT):
    """Stop bringing a local instance in (what it brought stays served)."""
    from mmw.commands.site import local_remove
    raise typer.Exit(local_remove(network, root))


@site_local_app.command("update")
def cmd_site_local_update(root: Path = _ROOT):
    """Bring every local instance in: unchanged repositories store nothing new."""
    from mmw.commands.site import local_update
    raise typer.Exit(local_update(root))


@site_app.command("update")
def cmd_site_update(src: str = typer.Argument(..., help="A bundle (.tar or stage folder) the new mmw came "
                                                         "with, or its installer (mmw-VERSION-ARCH.tar)"),
                    root: Path = _ROOT, yes: bool = _YES):
    """Update mmw — here and on every ssh root of the mirror, or none — from
    the installer next to a bundle (mmw site apply offers the same)."""
    from mmw.commands.site import update_mmw
    raise typer.Exit(update_mmw(src, root, yes))


@site_app.command("serve")
def cmd_site_serve(repo: str = _REPO, version: str = typer.Argument(..., help=_VERSION_HELP),
                   track: str = _TRACK, root: Path = _ROOT, yes: bool = _YES, break_lock: bool = _BREAK_LOCK):
    """Serve a repository as it was on a date (each suite's newest then), or
    one point — relinking, never copying. It stays pinned there until
    `mmw site forward`."""
    from mmw.commands.site import serve
    raise typer.Exit(serve(repo, version, root, yes, break_lock, track=track))


@site_app.command("bundle")
def cmd_site_bundle(to: str = typer.Option(..., "--to", help="The network it is for (a name you choose; "
                                                            "what went there before is remembered under it)"),
                    out: str = typer.Option(..., "--out", help="The bundle to write (.tar), or - for stdout"),
                    repo: list[str] = typer.Option(None, "--repo", help="Only this repository (repeatable)"),
                    since: str = typer.Option(None, "--since", help="Points dated after this day, sent before or not"),
                    all_: bool = typer.Option(False, "--all", help="Every point again (the other side's store "
                                                                  "keeps one copy)"),
                    dry_run: bool = typer.Option(False, "--dry-run", help="Say what it would send; write nothing"),
                    root: Path = _ROOT, break_lock: bool = _BREAK_LOCK,
                    yes: bool = _YES):
    """Send this mirror's repository history to another network: the points it
    hasn't sent there before (or --since a day, or --all). The other side
    applies it with `mmw site apply`; its own network files never change."""
    from mmw.commands.site import bundle
    raise typer.Exit(bundle(to, out, repo, since, all_, dry_run, root, break_lock, yes))


@site_app.command("serve-bundle")
def cmd_site_serve_bundle(when: str = typer.Argument(..., help="The bundle: its date (28oct, 2026-10-28), "
                                                               "stamp or label"),
                          root: Path = _ROOT, yes: bool = _YES, break_lock: bool = _BREAK_LOCK):
    """Serve every repository as it was once a bundle was applied — each at its
    newest version from then; repositories that came later stay as they are."""
    from mmw.commands.site import serve_bundle
    raise typer.Exit(serve_bundle(when, root, yes, break_lock))


@site_app.command("forward")
def cmd_site_forward(repo: str = typer.Argument(None, help="Repository (URL or name)"),
                     all_: bool = typer.Option(False, "--all", help="Every held repository"),
                     root: Path = _ROOT, break_lock: bool = _BREAK_LOCK):
    """Serve the newest version kept here and clear the hold."""
    from mmw.commands.site import forward
    raise typer.Exit(forward(repo, root, all_, break_lock))


@site_app.command("hold")
def cmd_site_hold(repo: str = _REPO, root: Path = _ROOT, break_lock: bool = _BREAK_LOCK):
    """Keep a repository where it is; bundles store its new versions unserved."""
    from mmw.commands.site import hold
    raise typer.Exit(hold(repo, root, break_lock))


@site_app.command("space")
def cmd_site_space(root: Path = _ROOT):
    """What each kept version takes, and what deleting it would free."""
    from mmw.commands.site import space
    raise typer.Exit(space(root))


@site_app.command("delete")
def cmd_site_delete(repo: str = _REPO, version: str = typer.Argument(..., help=_VERSION_HELP),
                    track: str = _TRACK, root: Path = _ROOT, yes: bool = _YES, break_lock: bool = _BREAK_LOCK):
    """Delete a kept point (its record stays). The one served only with
    --yes, after a warning; never one pinned or served just before."""
    from mmw.commands.site import delete
    raise typer.Exit(delete(repo, version, root, yes, break_lock, track=track))


@site_app.command("label")
def cmd_site_label(repo: str = _REPO, version: str = typer.Argument(..., help=_VERSION_HELP),
                   name: str = typer.Argument(None, help="The name, e.g. golden-q4"),
                   clear: bool = typer.Option(False, "--clear", help="Clear the point's name instead"),
                   track: str = _TRACK, root: Path = _ROOT, break_lock: bool = _BREAK_LOCK):
    """Name a kept point: Clean up keeps it whatever the retention, and
    `mmw site serve REPO NAME` serves it. Names given on the connected side
    arrive with bundles and win."""
    from mmw.commands.site import label
    raise typer.Exit(label(repo, version, name, root, clear, break_lock, track=track))


@site_app.command("settings")
def cmd_site_settings(root: Path = _ROOT,
                      keep: str = typer.Option(None, "--keep", help="History per suite: N points, all, or an "
                                                                   "age like 90d (Clean up applies it)"),
                      keep_all: bool = typer.Option(False, "--keep-all", help="Keep every point"),
                      auto_clean: bool = typer.Option(None, "--auto-clean/--no-auto-clean",
                                                      help="Clean up after each apply, by the setting"),
                      dated: bool = typer.Option(None, "--dated/--no-dated",
                                                 help="Every held point at HOST/PATH/@YYYY-MM-DD/"),
                      costs: bool = typer.Option(False, "--costs", help="Also say what each setting would "
                                                 "free (reads every point's file list)"),
                      lag: str = typer.Option(None, "--lag", help="Serve each suite's newest point at least "
                                                                  "this old (7d), or none")):
    """Show or change what the mirror keeps and how far behind it serves (in
    every root here); --costs says what each choice would free."""
    from mmw.commands.site import settings
    raise typer.Exit(settings(root, keep, keep_all, auto_clean, dated, costs, lag))


@site_app.command("clean")
def cmd_site_clean(root: Path = _ROOT,
                   dry_run: bool = typer.Option(False, "--dry-run", help="Say what would go; delete nothing"),
                   yes: bool = _YES):
    """Clean up: delete the points past each suite's setting — never one served,
    pinned or served before — saying what each frees. Their records stay."""
    from mmw.commands.site import clean
    raise typer.Exit(clean(root, dry_run, yes))


@site_app.command("merge")
def cmd_site_merge(older: str = typer.Argument(..., help="The repository to fold in: its label or key"),
                   newer: str = typer.Argument(..., help="The repository it is: its history goes here"),
                   dry_run: bool = typer.Option(False, "--dry-run", help="Say what would move; change nothing"),
                   abandon: bool = typer.Option(False, "--abandon",
                                                help="Give up an unfinished merge: NEWER keeps the points already "
                                                     "carried, OLDER keeps its own; run the merge again later"),
                   yes: bool = _YES, root: Path = _ROOT):
    """Make one repository of an archive held here under two URLs (http and
    https, or a renamed host): OLDER's points join NEWER's history, NEWER
    serves, and OLDER's paths stop being served. Run again, it finishes one
    that was interrupted."""
    from mmw.commands.site import merge
    raise typer.Exit(merge(older, newer, dry_run, yes, root, abandon))


@site_app.command("combine")
def cmd_site_combine(repo: str = typer.Argument(None, help="Repository (URL or name)"),
                     whens: list[str] = typer.Argument(None, help="The points to start from: their dates (an APT suite: "
                                                                  "two or more; default: each network's newest)"),
                     track: str = typer.Option(None, "--track", help="APT: the suite"),
                     key: str = typer.Option(None, "--key", help="APT: the site signing key to re-sign with "
                                                                 "(mmw site signing-key)"),
                     arch: list[str] = typer.Option([], "--arch", help="APT: an architecture to keep (repeatable; "
                                                                       "default: those the points have)"),
                     component: list[str] = typer.Option([], "--component", help="APT: a component to keep (repeatable)"),
                     block: list[str] = typer.Option([], "--block", help="PyPI, VS Code: leave this project or extension "
                                                                         "out, also when a bundle brings it (repeatable)"),
                     unblock: list[str] = typer.Option([], "--unblock", help="Let a blocked one in again (repeatable)"),
                     again: bool = typer.Option(False, "--again", help="Bring it up to date now, as every apply does"),
                     stop: bool = typer.Option(False, "--stop", help="No longer: the newest point is served again"),
                     list_: bool = typer.Option(False, "--list", help="What is kept combined, from which days, and how "
                                                                      "far each part is behind"),
                     yes: bool = _YES, root: Path = _ROOT):
    """Serve what several networks send of one repository together, and keep
    it so with every bundle. An APT suite: each architecture and component
    from the newest day that has it, re-signed with a site key — said first,
    since clients then need that key. PyPI and VS Code: every package any
    network sent."""
    from mmw.commands.site import combine
    raise typer.Exit(combine(repo, whens or [], track, key, arch, component, block, unblock, again, stop, list_, yes, root))


@site_app.command("keep")
def cmd_site_keep(repo: str = _REPO,
                  track: str = typer.Option(..., "--track", help="The suite"),
                  value: str = typer.Argument(..., help="N, all, an age like 90d, or default (the site's)"),
                  root: Path = _ROOT):
    """One suite's own history setting."""
    from mmw.commands.site import keep_suite
    raise typer.Exit(keep_suite(repo, track, value, root))


@site_app.command("lag")
def cmd_site_lag(repo: str = _REPO,
                 track: str = typer.Option(..., "--track", help="The suite"),
                 value: str = typer.Argument(..., help="An age like 7d, none, or default (the site's)"),
                 root: Path = _ROOT):
    """One suite's own lag: it serves its newest point at least that old."""
    from mmw.commands.site import lag_suite
    raise typer.Exit(lag_suite(repo, track, value, root))


@site_app.command("status")
def cmd_site_status(root: Path = _ROOT):
    """Every repository: the version it serves, the newest here, held or current."""
    from mmw.commands.site import status
    raise typer.Exit(status(root))


@site_app.command("history")
def cmd_site_history(repo: str = _REPO, root: Path = _ROOT,
                     package: str = typer.Option(None, "--package",
                                                 help="When each version of this package arrived (and left)")):
    """A repository's kept versions, with what each takes and would free."""
    from mmw.commands.site import history, package_history
    raise typer.Exit(package_history(repo, package, root) if package else history(repo, root))


@site_app.command("diff")
def cmd_site_diff(repo: str = _REPO,
                  a: str = typer.Argument(..., help="The older point: a date, a label or its digest"),
                  b: str = typer.Argument(None, help="The newer point (default: the next kept point after A)"),
                  track: str = typer.Option(None, "--track", help="Only this suite"),
                  root: Path = _ROOT):
    """List the packages added, removed, upgraded and downgraded between two kept points."""
    from mmw.commands.site import diff
    raise typer.Exit(diff(repo, a, b, track, root))


@site_app.command("verify")
def cmd_site_verify(root: Path = _ROOT,
                    points: bool = typer.Option(False, "--points", help="Check every kept point's APT consistency"),
                    repair: bool = typer.Option(False, "--repair", help="Put wrong or missing files back"),
                    break_lock: bool = _BREAK_LOCK):
    """Hash every served file against what the mirror says it serves."""
    from mmw.commands.site import verify
    raise typer.Exit(verify(root, repair, break_lock, points=points))


@site_app.command("manage")
def cmd_site_manage(root: Path = _ROOT):
    """The far-side TUI: repositories, their history, applying bundles."""
    from mmw.commands.site import manage
    raise typer.Exit(manage(root))


@site_app.command("move")
def cmd_site_move(repo: str = _REPO, to_root: str = typer.Argument(..., help="The root to move it to (its name)"),
                  root: Path = _ROOT, yes: bool = _YES, break_lock: bool = _BREAK_LOCK):
    """Move a repository, every kept version, to another root of the mirror."""
    from mmw.commands.site import move
    raise typer.Exit(move(repo, to_root, root, yes, break_lock))


@site_app.command("tidy")
def cmd_site_tidy(root: Path = _ROOT, yes: bool = _YES, break_lock: bool = _BREAK_LOCK):
    """Clear moved repositories' old copies — once nginx has been recreated."""
    from mmw.commands.site import tidy
    raise typer.Exit(tidy(root, break_lock, yes))


@site_app.command("_root", hidden=True,
                  context_settings={"allow_extra_args": True, "ignore_unknown_options": True})
def cmd_site_root_remote(ctx: typer.Context):
    """The remote side of a root reached over ssh (JSON lines; not for people)."""
    import sys
    from mmw.site.remote import serve_root_command
    raise typer.Exit(serve_root_command(list(ctx.args), sys.stdin.buffer, sys.stdout.buffer))


site_ca_app = typer.Typer(help="The certificate authority (its location is kept on this machine).",
                          no_args_is_help=True)
site_app.add_typer(site_ca_app, name="ca")


@site_ca_app.command("load")
def cmd_site_ca_load(cert: Path = typer.Option(..., "--cert", help="The CA certificate (PEM)"),
                     key: Path = typer.Option(..., "--key", help="Its private key (PEM); never copied")):
    """Use an existing CA. mmw records where it is — nothing more."""
    from mmw.commands.site import ca_load
    raise typer.Exit(ca_load(cert, key))


@site_ca_app.command("make")
def cmd_site_ca_make(out: Path = typer.Option(..., "--out", help="Directory for ca.crt and ca.key"),
                     name: str = typer.Option("mmw mirror CA", "--name", help="The CA's name"),
                     encrypt: bool = typer.Option(False, "--encrypt", help="Protect ca.key with a passphrase")):
    """Make a new CA (never over an existing one) and use it."""
    from mmw.commands.site import ca_make
    raise typer.Exit(ca_make(out, name, encrypt))


@site_ca_app.command("show")
def cmd_site_ca_show():
    """The CA: name, expiry, where it is."""
    from mmw.commands.site import ca_show
    raise typer.Exit(ca_show())


@site_app.command("certs")
def cmd_site_certs(root: Path = _ROOT,
                   days: int = typer.Option(730, "--days", min=1, max=36500, help="Validity of each certificate"),
                   force: bool = typer.Option(False, "--force", help="Re-sign even a certificate that is fine"),
                   out: Path = typer.Option(None, "--out", help="Also collect each root's NETWORK-ROOT.crt and "
                                                                ".key, and ca.crt, here — for Nginx Proxy Manager")):
    """Sign every root's certificate with the CA and turn HTTPS on."""
    from mmw.commands.site import certs
    raise typer.Exit(certs(root, days, force, out))


@app.command("update")
def cmd_update(yes: bool = typer.Option(False, "--yes", help="Don't ask")):
    """Update mmw to the newest release, the way it was installed (uv tool, pipx, pip)."""
    from mmw.commands.update import run
    raise typer.Exit(run(_cfg_dir(), yes))


@app.command("verify")
def cmd_verify(
    points: bool = typer.Option(False, "--points", help="Check every kept point’s APT consistency"),
    network: str = typer.Option(None, "--network", "-n", help="Verify only this network's mirrors"),
    stat_blobs: bool = typer.Option(False, "--stat",
                                    help="Also stat every blob (slow: one stat per file)"),
    hash_blobs: bool = typer.Option(False, "--hash",
                                    help="Also re-hash every blob (slowest: reads the whole pool)"),
    repair: bool = typer.Option(False, "--repair",
                                help="Drop damaged blobs so the next sync downloads them again "
                                     "(implies --stat)"),
):
    """Check the pool holds every blob its mirrors' refs want."""
    from mmw.commands.verify import run
    raise typer.Exit(run(_cfg_dir(), network=network, stat_blobs=stat_blobs,
                         hash_blobs=hash_blobs, repair=repair, points=points))


@app.command("keep")
def cmd_keep(
    value: str = typer.Argument(..., help="Points to keep: a count, all, an age such as 90d, or default (--repo)"),
    repo: str = typer.Option(None, "--repo", help="Repository name or URL; omitted sets the global default"),
    suite: str = typer.Option(None, "--suite", help="Override this suite of --repo"),
):
    """Set repository history retention, independently of networks."""
    from mmw.commands.retention import run
    raise typer.Exit(run(_cfg_dir(), value, repo, suite))


history_app = typer.Typer(help="Repository history: list the points syncs recorded, compare two, name some "
                                "or delete some.")
app.add_typer(history_app, name="history")


@history_app.callback(invoke_without_command=True)
def cmd_history(
    ctx: typer.Context,
    network: str = typer.Option(None, "--network", "-n", help="Limit to this network's current selection"),
    repo: list[str] = typer.Option(None, "--repo", help="Repository name or URL (repeatable)"),
    since: str = typer.Option(None, "--since", help="Show points on or after DATE"),
    as_json: bool = typer.Option(False, "--json", help="Print the rows as JSON, for scripts"),
    package: str = typer.Option(None, "--package", help="When each version of this package arrived (and left)"),
):
    """List repository-owned points: each one's size and whether it is the latest sync,
    published, sent, waiting to be sent or due to be pruned."""
    if ctx.invoked_subcommand is not None:
        return
    if package:
        from mmw.commands.history import run_package
        raise typer.Exit(run_package(_cfg_dir(), package, network=network, repos=repo, since=since,
                                     as_json_output=as_json))
    from mmw.commands.history import run
    raise typer.Exit(run(_cfg_dir(), network=network, repos=repo, since=since, as_json_output=as_json))


@history_app.command("delete")
def cmd_history_delete(
    repo: str = typer.Argument(..., help="Repository (URL or name)"),
    when: str = typer.Argument(..., help="A date (2026-11-03, 3nov) or a point's stamp"),
    suite: str = typer.Option(None, "--suite", help="Only this suite's points"),
    before: bool = typer.Option(False, "--before", help="Every kept point dated before WHEN, not on it"),
    yes: bool = typer.Option(False, "--yes", help="Don't ask; also delete protected points "
                                                  "(the latest sync, published, not yet sent)"),
    dry_run: bool = typer.Option(False, "--dry-run", help="List what would go and what it frees"),
):
    """Delete kept points by hand: their records stay, their files go unless something else keeps them."""
    from mmw.commands.history import run_delete
    raise typer.Exit(run_delete(_cfg_dir(), repo, when, suite=suite, before=before, yes=yes, dry_run=dry_run))


@history_app.command("label")
def cmd_history_label(
    repo: str = typer.Argument(..., help="Repository (URL or name)"),
    when: str = typer.Argument(..., help="A date (2026-11-03, 3nov) or a point's stamp"),
    name: str = typer.Argument(None, help="The name, e.g. golden-q4"),
    suite: str = typer.Option(None, "--suite", help="Only this suite's point"),
    clear: bool = typer.Option(False, "--clear", help="Clear the point's name instead"),
):
    """Name a kept point (each suite's newest that day): it is never pruned, and its
    name travels to the far side, where `mmw site serve REPO NAME` serves it."""
    from mmw.commands.history import run_label
    raise typer.Exit(run_label(_cfg_dir(), repo, when, name, suite=suite, clear=clear))


@history_app.command("diff")
def cmd_history_diff(
    repo: str = typer.Argument(..., help="Repository (URL or name)"),
    a: str = typer.Argument(..., help="The older point: a date (2026-11-03, 3nov) or a stamp"),
    b: str = typer.Argument(None, help="The newer point (default: the next kept point after A)"),
    suite: str = typer.Option(None, "--suite", help="Only this suite"),
):
    """List the packages added, removed, upgraded and downgraded between two kept points."""
    from mmw.commands.history import run_diff
    raise typer.Exit(run_diff(_cfg_dir(), repo, a, b, suite=suite))


# Keep Typer's shell protocol and path handling; add saved-object suggestions.
from mmw.completion import configure as _configure_completion  # noqa: E402

_configure_completion(app)
