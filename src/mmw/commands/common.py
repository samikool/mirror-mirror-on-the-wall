"""The three things every headless command needs, in one place.

`commands/` is the documented headless-frontend layer, but each verb grew its
own answer to the same three questions and they disagreed:

- **Loading the config.** Five commands caught only `FileNotFoundError` from
  `config.load`, so a one-line typo in `mmw.toml` — the *documented*
  `extra="forbid"` behaviour — escaped as a 50-80 line rich traceback.
  `cli._load_config_or_exit` already formatted it correctly, but only three
  commands routed through it. `load_config()` is now the single door, and
  `cli` delegates to it too.
- **Refusing an incomplete pool.** The TUI runs `verify_mirror` over a
  network's mirrors before it will publish or bundle; the headless verbs
  called `publish_network`/`bundle_network` straight out. `pool.mirror_files()`
  is `refs ⋈ packages`, so a ref whose blob the pool doesn't hold is
  *invisible* to it: it lands in neither tree nor tarball, the far side's apply
  passes, and the gap surfaces as a 404 during `apt install` on the far side
  of an airgap. For publish it is worse — the destination prune then runs
  against an under-complete keep set and deletes correct files out of a live
  tree. `incomplete_mirrors()` is that gate for both.
- **Ctrl-C.** Nothing in the codebase handled `KeyboardInterrupt`. Interrupting
  a sync mid-metadata-fetch could be swallowed by a provider's broad `except`,
  so the run "completed" and exited **0** — an operator's Ctrl-C was
  indistinguishable from a successful sync. `@interruptible` turns it into one
  line and exit 130 for every verb.
"""
import contextlib
import functools
import os
import signal
import sys
import threading
from pathlib import Path

from mmw.core import config

# Shell convention for "killed by SIGINT" (128 + 2). Distinguishable from both
# success and an ordinary failure, which is the whole point: a cron wrapper can
# tell "someone stopped it" from "it broke".
INTERRUPTED = 130


def eprint(*args, **kwargs) -> None:
    """Print to stderr. Failure output belongs there — a cron job mailing only
    stderr must get the thing that broke, and nothing else."""
    print(*args, file=sys.stderr, **kwargs)


class ConfigError(Exception):
    """mmw.toml could not be loaded. `str(e)` is the one line to print."""


def load_config(cfg_dir: Path = Path(".")) -> config.Config:
    """Load mmw.toml, raising `ConfigError` with a readable one-liner.

    Every failure mode collapses to this: a missing file, a TOML syntax error,
    and a pydantic `ValidationError` from an unknown key are all "your config
    is not usable and here is why", never a traceback.
    """
    try:
        return config.load(cfg_dir)
    except FileNotFoundError:
        raise ConfigError("No config found. Run `mmw init` first "
                                "(`mmw init --quiet` skips the wizard).") from None
    except Exception as e:
        raise ConfigError(f"Invalid config at {config.config_path(cfg_dir)}:\n{e}") from None


def load_config_or_none(cfg_dir: Path = Path("."), err=eprint) -> "config.Config | None":
    """`load_config` for the commands that return an exit code rather than raise."""
    try:
        return load_config(cfg_dir)
    except ConfigError as e:
        err(str(e))
        return None


@contextlib.contextmanager
def stop_on_interrupt():
    """An Event that Ctrl-C sets, for work that ends itself when it is: the
    caller then raises KeyboardInterrupt. A second Ctrl-C ends mmw at once
    (every write is one a kill may cut off)."""
    stop = threading.Event()
    on_main = threading.current_thread() is threading.main_thread()
    if not on_main or signal.getsignal(signal.SIGINT) is signal.SIG_IGN:
        yield stop
        return

    def pressed(*_):
        # os.write: a print here could interrupt one it can't be called within.
        if stop.is_set():
            os.write(2, b"\nStopped at once.\n")
            os._exit(INTERRUPTED)
        stop.set()
        os.write(2, b"\nStopping\xe2\x80\xa6 (Ctrl-C again: at once)\n")
    previous = signal.signal(signal.SIGINT, pressed)
    try:
        yield stop
    finally:
        signal.signal(signal.SIGINT, previous)


def interruptible(fn):
    """Turn a Ctrl-C inside a command into one line and exit 130."""
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except KeyboardInterrupt:
            eprint("\nInterrupted.")
            return INTERRUPTED
    return wrapper


def incomplete_mirrors(net, cfg, mirror_dir: Path, *, only=None) -> list[str]:
    """One line per mirror of `net` the pool cannot fully serve. Read-only.

    The same check `tui/publish_flows.PublishFlows._run_pre_publish` runs, reached the same
    way — `resolve.network_mirrors()` for the mirror set, `verify_mirror()` for
    each. The pool is opened read-only, so this is safe alongside a running
    sync and creates nothing on disk.
    """
    from mmw.core import resolve
    from mmw.core.pool import Pool
    from mmw.core.verify import verify_publish_unit

    mirrors = resolve.network_mirrors(net, cfg, mirror_dir)
    if only is not None:
        from mmw.core.repos import repository_key
        mirrors = [m for m in mirrors if repository_key(m) in only]
    problems: list[str] = []
    with Pool(mirror_dir, read_only=True) as pool:
        for m in mirrors:
            r = verify_publish_unit(m, net, mirror_dir, pool)
            if r.error:
                problems.append(f"{r.mirror_name}: {r.error}")
            elif not r.complete:
                problems.append(f"{r.mirror_name}: {r.describe()}")
    return problems


def preflight_ok(verb: str, net, cfg, mirror_dir: Path, allow_incomplete: bool,
                 warn_only: bool = False, *, stdout_is_payload: bool = False, only=None) -> bool:
    """False when `net` must not be published/bundled. Prints the reason.

    `--allow-incomplete` is an escape hatch, not a silence: it still says what
    is missing, it just doesn't refuse.

    `warn_only` is for `--dry-run`, which writes nothing and prunes nothing.
    The gate exists because a publish *deletes* against an under-complete keep
    set and a bundle *ships* a silently short tar; a dry run does neither, so
    refusing to even estimate would withhold the very report that tells the
    operator what to sync. It still prints every problem it found.
    """
    from mmw.core.db_warm import warm_for_job
    # `--out -`: stdout is the bundle itself, so even progress goes to stderr.
    say = eprint if stdout_is_payload else print
    warm_for_job(mirror_dir, say=lambda message: say(f"  {message}"))
    try:
        problems = incomplete_mirrors(net, cfg, mirror_dir, **({'only': only} if only is not None else {}))
    except Exception as e:
        # A pre-flight that cannot run is not a licence to skip it: an
        # unreadable pool is exactly when the thing it guards against is most
        # likely. `--allow-incomplete` remains the way through.
        if allow_incomplete:
            eprint(f"  ⚠ completeness check failed ({e}) — continuing anyway")
            return True
        eprint(f"Network '{net.name}': completeness check could not run: {e}")
        eprint("  Pass --allow-incomplete to go ahead regardless.")
        return False

    if not problems:
        return True

    for p in problems:
        eprint(f"  ✗ {p}")
    if warn_only:
        eprint(f"  ⚠ {len(problems)} incomplete mirror(s) — the estimate below "
               f"covers only what the pool can actually serve")
        return True
    if allow_incomplete:
        eprint(f"  ⚠ {len(problems)} incomplete mirror(s) — continuing (--allow-incomplete)")
        return True
    eprint(
        f"Refusing to {verb} network '{net.name}': {len(problems)} incomplete mirror(s). "
        "Sync first, or pass --allow-incomplete."
    )
    return False


def check_first(cfg_dir: Path, source) -> int:
    """`mmw add pypi|vscode --check`: what upstream has for `source`; nothing
    is written. Without a config the check's cache is a temporary one."""
    import tempfile

    from mmw.commands.source import check
    from mmw.core.words import words
    from mmw.providers.pypi import uv
    try:
        cache = uv.cache_dir(load_config(cfg_dir).settings.mirror_dir)
    except ConfigError:
        cache = None
    try:
        with tempfile.TemporaryDirectory(prefix="mmw-uv-check-") as tmp:
            return check(source, config_dir=cfg_dir, cache_dir=cache or Path(tmp))
    except Exception as e:  # noqa: BLE001 — a host that can't be asked: said, never a traceback
        eprint(f"Check failed: {words(e)}")
        return 1


def write_single_source(cfg_dir: Path, source, describe, *, dry_run: bool, echo) -> int:
    """Write a provider's one-per-config source: add it, or **replace** the
    existing one (saying what it replaced) — never merge. `--dry-run` prints
    the TOML and needs no config."""
    import tomli_w
    if dry_run:
        echo(tomli_w.dumps({"sources": [config.source_to_dict(source)]}))
        return 0
    try:
        cfg = load_config(cfg_dir)
    except ConfigError as e:
        eprint(str(e))
        return 1
    existing = next((s for s in cfg.sources if s.provider == source.provider), None)
    sources = [source if s is existing else s for s in cfg.sources]
    if existing is None:
        sources.append(source)
    config.save(cfg.model_copy(update={"sources": sources}), cfg_dir)
    if existing is None:
        echo(f"Added the {source.provider} source.")
    else:
        echo(f"Replaced the {source.provider} source (was: {describe(existing)}; "
             f"now: {describe(source)}).")
    return 0
