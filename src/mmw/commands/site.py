"""`mmw site …` — mmw on the far side of the airgap. A mirror is a set of
roots; this machine remembers where it has seen them (`mmw site open`)."""
import contextlib
import re
from pathlib import Path

from mmw.commands.common import eprint
from mmw.core import disk_io


def _set(root: Path | None, break_lock: bool = False, *, convert: bool = True):
    """The mirror: the set `root` belongs to, or the one this machine has opened."""
    from mmw.site import recents
    from mmw.site.mset import open_set, root_at
    set_id = None
    if root is not None:
        found = root_at(str(root))
        if found is None:
            raise FileNotFoundError(f"no mirror at {root} — to make one there: "
                                    f"mmw site apply BUNDLE --root '*'={root}; "
                                    "to use a mirror elsewhere: mmw site open PATH")
        recents.remember(str(root))
        set_id = found.info.set_id
    mset = open_set(set_id=set_id)
    if break_lock:
        for line in break_locks(mset):
            eprint(line)
    if convert:
        from mmw.site import ops
        ops.set_status(mset)
        for notice in conversion_notices(mset):
            eprint(notice)
    return mset


def _all_of(mset):
    """`mset`, for a command over every root: the ones it can't reach are said."""
    for line in mset.left_out():
        eprint(f"! {line}")
    return mset


def break_locks(mset, names: set[str] | None = None) -> list[str]:
    """Remove the site lock a dead run left, in every root of the mirror (or
    the roots `names`) — what mmw site verify --break-lock does, and the TUI's Break lock. One line
    per lock removed."""
    return [f"removed the lock in {r.info.name}" for r in mset.roots
            if (names is None or r.info.name in names) and r.break_lock()]


def conversion_notices(mset) -> list[str]:
    """The shared CLI/TUI door to the roots' one-time conversion messages."""
    notices = []
    for root in mset.roots:
        take = getattr(root, "converted_notice", None)
        notice = take() if take else None
        notices.extend(f"{root.info.name}: {line}" for line in (notice or "").splitlines() if line)
    return notices


FINISHING_WAIT = 10.0          # seconds status waits for another run to finish a merge record and say it


def lock_line(state: dict, *, timed_out: bool) -> str | None:
    """What an unfinished merge's wait found of the lock's holder, when
    there is nothing to wait for (or the wait ran out): who, and the command
    that frees the site if that run is gone."""
    holder, kind = state.get("holder") or state.get("stale"), state.get("kind")
    free = "if that run is gone: mmw site verify --break-lock"
    what = state.get("waiting") or "an unfinished merge"
    if state.get("stale"):
        return (f"the site lock is held by {state['stale']}, which looks gone — {what} waits for it; "
                f"{free}")
    if kind == "elsewhere":
        return f"the site lock is held by {holder} on another machine — {what} waits for it; {free}"
    if kind == "unknown":
        return f"the site lock is held by {holder}, and whether that run is alive can't be told here; {free}"
    if timed_out:
        doing = state.get("waiting") or "running the merge's last steps"
        return (f"the site lock is still held by {holder} after {FINISHING_WAIT:.0f} s — it is {doing}; "
                f"look again shortly, {free}")
    return None


def merge_notes(mset, locks: dict[str, str] | None = None) -> dict[str, list[tuple[str | None, str]]]:
    """What became of merges nobody finished, by root — taken: status (CLI
    and TUI) is where they are said last. Another run finishing one right now
    is waited for, so its note is said on this look, not the next. What the
    wait found of a lock's holder is said with the notes — or, given `locks`,
    kept there by root (the TUI shows it beside its Break lock)."""
    import time
    out = {}
    for root in mset.roots:
        take = getattr(root, "merge_notes", None)
        if take is None:
            continue
        finishing = getattr(root, "merge_finishing", lambda: {"finishing": False, "stale": None})
        end = time.monotonic() + FINISHING_WAIT
        state = finishing()
        while state["finishing"] and time.monotonic() < end:
            time.sleep(0.1)
            state = finishing()
        out[root.info.name] = take(take=True)
        line = lock_line(state, timed_out=bool(state["finishing"]))
        if line and locks is not None:
            locks[root.info.name] = line
        elif line:
            out[root.info.name].append((None, line))
    return out


def removable_conversion_backups(mset) -> list[str]:
    paths = []
    for root in mset.roots:
        get = getattr(root, "conversion_backups", None)
        paths.extend(f"{root.info.name}: removable conversion backup: {path}" for path in (get() if get else []))
    return paths


def _repo(root: Path | None, repo: str, break_lock: bool = False):
    """The root holding repository `repo`, and its key."""
    from mmw.site import ops
    return ops.on_repo(_set(root, break_lock), repo)


def _fail(e: Exception) -> int:
    from mmw.site.db import error_words
    from mmw.site.lock import LockHeld
    eprint(error_words(e))
    return 5 if isinstance(e, LockHeld) else 1


def _ssh_error():
    from mmw.site.ssh import SshError
    return SshError


def _sqlite_error():
    import sqlite3
    return sqlite3.Error


def _lock_held():
    from mmw.site.lock import LockHeld
    return LockHeld


_ERRORS = (ValueError, LookupError, OSError, KeyError, _sqlite_error(), _ssh_error(), _lock_held())


def _place(specs: list[str]) -> dict[str, str]:
    """`HOST=PATH` (or `*=PATH`) → {hostname: root location}."""
    out = {}
    for spec in specs:
        host, sep, loc = spec.partition("=")
        if not sep or not host or not loc:
            raise ValueError(f"--root wants HOST=PATH (or '*'=PATH), not {spec!r}")
        out[host] = loc
    return out


# What stopping an apply part-way keeps. A hostname switches whole, and Stop
# — the TUI's, or the first Ctrl-C in `mmw site apply` — is looked at before
# each: the rest are stored and held. A second Ctrl-C stops at once and holds
# nothing: the rest just keep serving what they did.
APPLY_KEEPS = "every repository already switched stays switched"
APPLY_STOP_NOTE = (f"stopping finishes the hostname switching now — {APPLY_KEEPS}; the rest keep serving what "
                   "they did, their new points stored and held until you forward them (stopped before any "
                   "switch, nothing served changes)")
APPLY_INTERRUPTED = (f"interrupted — {APPLY_KEEPS} (one cut short mid-switch is finished by the next change to "
                     "the mirror), and the rest keep serving what they did; what arrived is stored — apply the "
                     "bundle again to finish")


def apply(src: str, root: list[str] | None = None, forward: list[str] | None = None,
          forward_all: bool = False, dry_run: bool = False, break_lock: bool = False, yes: bool = False,
          deploy: list[str] | None = None, hold: list[str] | None = None) -> int:
    from mmw.commands.common import INTERRUPTED
    applying = [False]                 # Ctrl-C while the bundle is being applied (not asked, not a dry run)
    try:
        return _apply(src, root, forward, forward_all, dry_run, break_lock, yes, deploy, applying, hold or [])
    except KeyboardInterrupt:
        eprint(f"\n{APPLY_INTERRUPTED}" if applying[0] else "\nInterrupted.")
        return INTERRUPTED


@contextlib.contextmanager
def _ctrl_c_is_stop(stop):
    """While an apply runs: the first Ctrl-C is Stop (`stop` is set, as the
    TUI's Stop sets it), said; a second one interrupts at once."""
    import signal
    import threading
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    before = signal.getsignal(signal.SIGINT)

    def first(_signum, _frame) -> None:
        stop.set()
        signal.signal(signal.SIGINT, signal.default_int_handler)
        eprint(f"\nCtrl-C: {APPLY_STOP_NOTE} — Ctrl-C again stops at once")
    signal.signal(signal.SIGINT, first)
    try:
        yield
    finally:
        signal.signal(signal.SIGINT, before)


def _apply(src: str, root: list[str] | None, forward: list[str] | None, forward_all: bool, dry_run: bool,
           break_lock: bool, yes: bool, deploy: list[str] | None, applying: list[bool],
           held: list[str]) -> int:
    import sys
    import threading

    from mmw.commands.common import INTERRUPTED
    from mmw.site.apply import ApplyError, MaybeUnmounted, apply_to_set
    from mmw.site.lock import LockHeld
    from mmw.site.mset import MirrorGone, root_at
    stop = threading.Event()

    def applied(**kw):
        if dry_run:
            return apply_to_set(mset, src, place=place, forward=keys, forward_all=forward_all, dry_run=True,
                                deploy=set(deploy or ()), hold=held, **kw)
        applying[0] = True
        with _ctrl_c_is_stop(stop):
            return apply_to_set(mset, src, place=place, forward=keys, forward_all=forward_all, dry_run=False,
                                deploy=set(deploy or ()), hold=held, stop_event=stop, **kw)
    try:
        place = _place(root or [])
        at = next((loc for loc in place.values() if root_at(loc) is not None), None)
        _remember_together(at, place)
        gone = None
        try:
            mset = _set(at, break_lock, convert=not dry_run)
        except MirrorGone as e:
            if not place:
                raise LookupError(f"{e}\nnothing was applied; to start a new mirror instead: --root '*'=PATH") from None
            others = {loc: why for loc, why in e.shut.items() if loc not in place.values()}
            for loc, why in others.items():
                eprint(f"! the mirror at {loc} isn't here ({why}) — this bundle starts a new one")
            mset, gone = None, e.rootless()
        except LookupError:
            mset = None                             # a first apply: every hostname is placed
        if src != "-" and _offer_far_update(src, mset or gone):
            return 0
        keys = None
        if forward and mset is not None:
            from mmw.site import ops
            keys = {ops.on_repo(mset, ref)[1] for ref in forward}
        try:
            r = applied(apply_anyway=set(place.values()) if yes else None)
        except MaybeUnmounted as e:
            applying[0] = False                     # refused before anything: asking, not applying
            eprint(str(e))
            if not sys.stdin.isatty() and not _interactive():
                eprint("pass --yes to apply anyway (no terminal to ask on)")
                return e.code
            if input("Apply anyway? [y/N] ").strip().lower() not in ("y", "yes"):
                return e.code
            r = applied(apply_anyway=set(e.locations))
    except ApplyError as e:
        eprint(str(e))
        return INTERRUPTED if stop.is_set() else e.code
    except (LockHeld, *_ERRORS) as e:
        return _fail(e)
    from mmw.site.apply import nginx_steps
    print(f"applied {r.created}" if not dry_run else f"would apply {r.created}")
    for line in r.lines:
        print(line)
    for action in r.actions:
        print(f"! {action}")
    for name, verb, cmds in nginx_steps(r):
        print(f"! {verb} nginx in {name}:")
        for cmd in cmds:
            print(f"    {cmd}")
    if stop.is_set():
        return INTERRUPTED                          # stopped part-way (Ctrl-C): scripts hear it
    if r.unknown:
        return 1                                    # asked for something the bundle doesn't have
    # A refused suite is damage somewhere (the bundle or this mirror): scripts hear it.
    return 3 if any(x.refused or x.refused_suites for x in r.per_root.values()) else 0


def _remember_together(at: str | None, place: dict[str, str]) -> None:
    """Every root of one mirror that --root names is opened, not the first
    alone: a first apply that was killed may have made several nothing else
    on this machine knows of."""
    from mmw.site import recents
    from mmw.site.mset import root_at
    first = root_at(at) if at is not None else None
    if first is None or first.info.set_id is None:
        return
    for loc in dict.fromkeys(place.values()):
        if loc != at and loc not in recents.known():
            other = root_at(loc)
            if other is not None and other.info.set_id == first.info.set_id:
                recents.remember(loc)


def _interactive_far() -> bool:
    import sys
    return (sys.stdin.isatty() and sys.stdout.isatty() and sys.stderr.isatty()) or _interactive()


def _offer_far_update(src: str, mset) -> bool:
    """A newer mmw next to the bundle: asked before applying (the newest code
    applies it). True when mmw was updated and has started again."""
    import os
    from mmw.site.update import apply_far_update, far_offer, preflight
    if os.environ.get("MMW_NO_UPDATE_CHECK") == "1":
        return False
    far = far_offer(src, mset)
    if far is None or far.offer is None:
        return False
    offer = far.offer
    if not _interactive_far():
        eprint(f"mmw {offer.newest} is next to this bundle (you have {offer.current}) — "
               "run mmw site apply in a terminal to update first")
        return False
    behind = far_update_left_behind(mset)
    if behind:
        eprint(f"! {behind}")
    from mmw.commands.update import ask
    if not ask(offer):
        return False
    problem = preflight(far)
    if problem:
        eprint(problem)
        return False
    try:
        apply_far_update(far, lambda line: eprint(line))
    except (ValueError, OSError, _ssh_error()) as e:
        eprint(f"the update failed: {e}")
        return False
    eprint(f"mmw updated to {offer.newest} — applying with it now")
    from mmw.tui.update_flow import relaunch
    relaunch(offer.current)                         # the same apply, run by the new mmw
    return True


def _interactive() -> bool:
    """A test's CliRunner gives input on a stdin that isn't a tty; MMW_ASSUME_TTY says to ask anyway."""
    import os
    return os.environ.get("MMW_ASSUME_TTY") == "1"


def new_root(path: str, root: Path | None = None) -> int:
    """`mmw site open PATH --new`: an empty folder becomes a root of the mirror (Mirror's Add root…)."""
    from mmw.site import ops
    try:
        print(ops.add_root(_set(root), str(path)))
    except _ERRORS as e:
        return _fail(e)
    return 0


def open_root(path: str, install: Path | None = None) -> int:
    from mmw.site import recents, ssh
    from mmw.site.mset import root_at
    try:
        kind, host, _p = ssh.parse_location(str(path))
        if install is not None:
            if kind != "ssh":
                raise ValueError("--install pushes mmw to an ssh root (host:/path); here, run install.sh yourself")
            ssh.check_access(host)
            ssh.install_remote(host, install)
            print(f"mmw installed on {host}")
        found = root_at(str(path))
    except _ERRORS as e:
        return _fail(e)
    if found is None and install is not None:        # installed, as asked: a new host has no mirror yet
        print(f"no mirror at {path} yet — make one with: mmw site apply BUNDLE --root '*'={path}")
        return 0
    if found is None:
        eprint(f"no mirror at {path}")
        return 1
    recents.remember(str(path))
    if found.info.set_id is not None:
        try:
            _set(Path(path))
        except _ERRORS as e:
            return _fail(e)
    from mmw.site.mset import network_name
    print(f"opened {found.info.name} — a root of {network_name(found.info.network)}")
    return 0


def roots(root: Path | None = None) -> int:
    try:
        mset = _set(root)
    except _ERRORS as e:
        return _fail(e)
    from mmw.site.mset import network_name
    print(f"{network_name(mset.network)}:")
    from mmw.site.ops import serving_facts
    for r, f in zip(mset.roots, serving_facts(mset)):
        if not f.https:                              # out of reach: its line says why, and nothing else is known
            print(f"  {r.info.name:<12} {r.info.location}  {'; '.join(f.notes)}")
            continue
        hosts = ", ".join(f.hostnames) or "no hostnames yet"
        print(f"  {r.info.name:<12} {r.info.location}  {hosts}")
        print(f"    nginx: changed {f.nginx_changed} UTC — recreate nginx if it hasn't been since"
              if f.nginx_changed is not None else "    nginx: none")
        print(f"    https: {f.https}")
        for note in f.notes:
            print(f"    {note}")
    for name in mset.missing:
        print(f"  {name:<12} MISSING — {mset.missing_hint(name, 'mount it, then: mmw site open PATH')}")
    return 0




def _when(stamp: str) -> str:
    from mmw.site.versionref import when_list
    return when_list([stamp])[0]


def serve(repo: str, version: str, root: Path | None = None, yes: bool = False,
          break_lock: bool = False, track: str | None = None) -> int:
    import sys
    from mmw.site.lock import LockHeld
    try:
        r_, key = _repo(root, repo, break_lock)
        p = r_.serve_preview(key, version, track)
        print(f"{p.label}: now serving {', '.join(p.current) or 'nothing'}")
        print(f"  would serve {', '.join(p.target)} · relinks {p.relinks} file(s) · nothing to copy · "
              "indexes switch last · pinned until mmw site forward")
        for line in p.warnings:
            eprint(f"  ⚠ {line}")
        if not yes:
            if not sys.stdin.isatty():
                eprint("pass --yes to serve it (no terminal to ask on)")
                return 1
            if input("Serve it? [y/N] ").strip().lower() not in ("y", "yes"):
                return 1
        r = r_.serve(key, version, track)
    except (LockHeld, *_ERRORS) as e:
        return _fail(e)
    if getattr(r, "held", None):
        eprint(f"{p.label}: not switched — held: {r.held}")
        return 1
    for w in getattr(r, "warnings", ()):
        if w not in p.warnings:
            eprint(w)
    print(f"{p.label} serves {', '.join(p.target)} ({r.placed} placed, {r.removed} removed)")
    return 0


def serve_bundle(when: str, root: Path | None = None, yes: bool = False, break_lock: bool = False) -> int:
    """Serve every repository as it was once the bundle `when` was applied."""
    import sys
    from mmw.site import ops
    from mmw.site.lock import LockHeld
    try:
        steps = ops.bundle_plan(_set(root, break_lock), when)
        for s in steps:
            print(s.line())
        if not any(s.changes for s in steps):
            print("nothing to change")
            return 0
        if not yes:
            if not sys.stdin.isatty():
                eprint("pass --yes to serve it (no terminal to ask on)")
                return 1
            if input("Serve these? [y/N] ").strip().lower() not in ("y", "yes"):
                return 1
        done = ops.serve_bundle(steps, warn=lambda line: eprint(f"  ⚠ {line}"))
    except (LockHeld, *_ERRORS) as e:
        return _fail(e)
    print(f"served: {len(done)} repositor{'y' if len(done) == 1 else 'ies'} — each held where not its newest; "
          "mmw site forward --all moves them on")
    return 0


def forward(repo: str | None, root: Path | None = None, all_: bool = False, break_lock: bool = False) -> int:
    from mmw.site.lock import LockHeld
    if repo is None and not all_:
        eprint("name a repository, or --all for every held one")
        return 1
    try:
        if repo is not None:
            r_, key = _repo(root, repo, break_lock)
            moved = r_.forward(key)
        else:
            moved = forward_every(_all_of(_set(root, break_lock)))
    except (LockHeld, *_ERRORS) as e:
        return _fail(e)
    print(f"moved forward: {len(moved)} repositor{'y' if len(moved) == 1 else 'ies'}")
    return 0


def forward_every(mset) -> list[str]:
    """Every held or pinned repository of the mirror to its newest points: the ones moved."""
    return [m for r in mset.roots for m in r.forward(None)]


def hold(repo: str, root: Path | None = None, break_lock: bool = False) -> int:
    from mmw.site.lock import LockHeld
    try:
        r_, key = _repo(root, repo, break_lock)
        label = r_.hold(key)
    except (LockHeld, *_ERRORS) as e:
        return _fail(e)
    print(f"{label} is held: bundles store its new versions without serving them")
    return 0


def label(repo: str, version: str, name: str | None, root: Path | None = None, clear: bool = False,
          break_lock: bool = False, track: str | None = None) -> int:
    from mmw.site.lock import LockHeld
    if clear and name:
        eprint("give a NAME or --clear, not both")
        return 2
    if not clear and not name:
        eprint("give the point a NAME, or --clear its name")
        return 2
    try:
        r_, key = _repo(root, repo, break_lock)
        lines = r_.label(key, version, None if clear else name, track)
    except (LockHeld, *_ERRORS) as e:
        return _fail(e)
    for line in lines:
        print(line)
    return 0


def space(root: Path | None = None) -> int:
    from mmw.core.format import fmt_size
    from mmw.site import ops
    try:
        reports = ops.set_space(_all_of(_set(root)))
    except _ERRORS as e:
        return _fail(e)
    history = 0
    for name, rep in reports.items():
        for repo, rows in rep.repos.items():
            print(rep.labels[repo])
            for v in rows:
                tag = "serving" if v.serving else f"frees {fmt_size(v.frees)}"
                label = f" {v.snap_label}" if v.snap_label else ""
                print(f"  {v.suite:<20} {_day_time(v.date)}  {v.ident.split(':', 1)[-1][:6]}{label}  "
                      f"{fmt_size(v.total):>10}  {tag}")
        for _n, (used, free) in rep.roots.items():
            print(f"root {name}: {fmt_size(used)} used, {fmt_size(free)} free")
        history += rep.history_bytes
    print(f"older points hold {fmt_size(history)}")
    return 0


def delete(repo: str, version: str, root: Path | None = None, yes: bool = False,
           break_lock: bool = False, track: str | None = None) -> int:
    import sys
    from mmw.core.format import fmt_size
    from mmw.site.lock import LockHeld
    named = f"{repo} {version}" + (f" ({track})" if track else "")
    try:
        r_, key = _repo(root, repo, break_lock)
        if not yes:
            if not sys.stdin.isatty():
                eprint("pass --yes to delete it (no terminal to ask on)")
                return 1
            if input(f"Delete {named}? [y/N] ").strip().lower() not in ("y", "yes"):
                return 1
        try:
            freed = r_.delete(key, version, track)
        except ValueError as e:
            if "pass --yes" not in str(e):
                raise
            # The point being served: said, then done only when asked for.
            eprint(str(e).split(" — pass --yes", 1)[0] + " — " + str(e).split("; ", 1)[-1])
            if not yes and input("Delete it anyway? [y/N] ").strip().lower() not in ("y", "yes"):
                return 1
            freed = r_.delete(key, version, track, force=True)
    except (LockHeld, *_ERRORS) as e:
        return _fail(e)
    print(f"deleted {named}; freed {fmt_size(freed)} (its record stays in history)")
    return 0


def _keep_words(keep) -> str:
    from mmw.site.home import keep_words
    return keep_words(keep)


def settings(root: Path | None = None, keep: str | None = None, keep_all: bool = False,
             auto_clean: bool | None = None, dated: bool | None = None, costs: bool = False,
             lag: str | None = None) -> int:
    from mmw.core.format import fmt_size
    from mmw.site import ops
    from mmw.site.home import lag_words, parse_lag
    from mmw.site.lock import LockHeld
    if keep_all and keep is not None:
        eprint("--keep and --keep-all are one choice — pass one")
        return 2
    try:
        if lag is not None:
            parse_lag(lag)                            # said before any root changes
        mset = _all_of(_set(root))
        if keep_all:
            keep = "all"
        if keep is not None:
            ops.set_keep(mset, keep)
        for r in mset.roots:
            if lag is not None:
                r.set_options(lag=lag)
            if auto_clean is not None or dated is not None:
                r.set_options(auto_clean=auto_clean, dated=dated)
            print(f"root {r.info.name} ({r.info.location}): keeps {_keep_words(r.keep_setting())} per suite"
                  f" · serves {lag_words(r.lag_setting())}")
            s = r.site_settings()
            if s is not None:                         # None: over ssh, and its mmw is older
                print(f"  {'cleans after each apply' if s.auto_clean else 'cleans only when asked: mmw site clean'}"
                      f" · dated URLs {'on' if s.dated else 'off'}")
            if costs:                                 # reads every point's files: only when asked
                print("  Clean up would free now, keeping — " + ", ".join(
                    f"{_keep_words(k)}: {fmt_size(v)}" for k, v in r.keep_costs().items()))
            else:
                print("  what each setting would free: mmw site settings --costs")
    except (LockHeld, *_ERRORS) as e:
        return _fail(e)
    return 0


def clean(root: Path | None = None, dry_run: bool = False, yes: bool = False) -> int:
    """Clean up: what each root's setting lets go, with what each point frees."""
    import sys

    from mmw.site.lock import LockHeld

    from mmw.core.format import fmt_size
    try:
        mset = _all_of(_set(root))
        plans = [(r, r.clean_plan()) for r in mset.roots]
    except (LockHeld, *_ERRORS) as e:                  # an ssh root that can't be reached: said, not a traceback
        return _fail(e)
    if not any(plan for _r, plan in plans):
        print("nothing to clean — every point is kept by the setting, or served, pinned or served before")
        return 0
    for r, plan in plans:
        for i in plan:
            print(f"  {r.info.name:<10} {i.label}  {i.suite} {i.date}  frees {fmt_size(i.frees)}")
    if dry_run:
        return 0
    if not yes:
        if not sys.stdin.isatty():
            eprint("pass --yes to clean up (no terminal to ask on)")
            return 1
        if input("Delete these points? Their records stay. [y/N] ").strip().lower() not in ("y", "yes"):
            return 1
    try:
        freed = [r.clean({i.point for i in plan}) for r, plan in plans if plan]
    except (LockHeld, *_ERRORS) as e:
        return _fail(e)
    from mmw.site.ops import cleaned_words
    print(f"cleaned up {cleaned_words(freed, sum(len(p) for _r, p in plans), fmt_size)}")
    return 0


def keep_suite(repo: str, track: str, value: str, root: Path | None = None) -> int:
    """One suite's own history setting ("default": the site's)."""
    try:
        r, key = _repo(root, repo)
        if not hasattr(r, "set_track_keep"):
            eprint(f"{r.info.name} is over ssh — run it on that machine")
            return 1
        r.set_track_keep(key, track, None if value == "default" else value)
    except _ERRORS as e:
        return _fail(e)
    print(f"{repo} {track}: keeps {'the site setting' if value == 'default' else value}")
    return 0


def lag_suite(repo: str, track: str, value: str, root: Path | None = None) -> int:
    """One suite's own lag: "Nd", "none" (no lag, whatever the site's), or
    "default" (the site's)."""
    from mmw.site.home import lag_words, parse_lag
    from mmw.site.lock import LockHeld
    try:
        lag = None if value == "default" else (parse_lag(value) or "none")
        r, key = _repo(root, repo)
        r.set_track_lag(key, track, lag)
    except (LockHeld, *_ERRORS) as e:
        return _fail(e)
    print(f"{repo} {track}: serves {'by the site setting' if lag is None else lag_words(None if lag == 'none' else lag)}")
    return 0


def status(root: Path | None = None) -> int:
    from mmw.site import ops
    try:
        mset = _set(root, convert=False)
        rows = ops.set_status(mset)
        # Said by status, so forgotten — taken before the one-time notices, which would say them again.
        notes = merge_notes(mset)
        for notice in conversion_notices(mset):
            eprint(notice)
    except _ERRORS as e:
        return _fail(e)
    shown = {(name, s.repo) for name, s in rows}
    for name, found in notes.items():
        for _repo_key, text in found:
            if (name, _repo_key) not in shown:
                print(f"  {name}: {text}" if len(mset.roots) > 1 else f"  {text}")
    if not rows:
        print("nothing applied yet — `mmw site apply BUNDLE --root '*'=PATH`")
        return 0
    several = len(mset.roots) > 1 or mset.missing
    roots_by = {r.info.name: r for r in mset.roots}
    from mmw.site.mset import MOUNT_IT
    from mmw.site.ops import networks_of, suite_of
    from mmw.site.versionref import day
    dated_by_root: dict[str, list] = {}
    expired_by_root: dict[str, list] = {}
    from mmw.site.home import lag_words
    from mmw.site.timeline import lag_of
    lag_by_root: dict[str, str | None] = {}
    waiting = {r.info.name for r in mset.roots if getattr(r, "merge_finishing", dict)().get("waiting")}
    for name, s in rows:
        hist = roots_by[name].history(s.repo)
        if name not in lag_by_root:
            lag_by_root[name] = roots_by[name].lag_setting()
        served, newer, pinned, lags = [], False, False, set()
        for t, points in hist:
            pinned = pinned or t.pinned is not None
            if lag_of(lag_by_root[name], t):
                lags.add(lag_of(lag_by_root[name], t))
            for i, (p, _total, _frees, mark) in enumerate(points):
                if mark == "serving":
                    served.append(f"{suite_of(t)} {day(p.date)}")
                    newer = newer or any(m in ("", "previous", "newest") for _p, _t, _f, m in points[:i])
        serving = ", ".join(served) or ("not converted yet" if name in waiting and s.serving is not None else "nothing")
        state = ("held" if s.held else "pinned" if pinned
                 else ", ".join(lag_words(x) for x in sorted(lags)) if lags
                 else "newer stored" if newer else "current")
        where = f"{name:<10} " if several else ""
        extra = roots_by[name].layer_details(s.repo)
        local = f" + local packages ({extra['local']})" if extra.get("local") else ""
        print(f"  {where}{s.label:<36} {serving:<36} {state}{local}")
        sent = networks_of([t for t, _points in hist], mset.network)
        if sent:
            print(f"  {where}{'':<36} from {', '.join(sent)}")
        if extra.get("layer_hold"):
            print(f"  {where}{'':<36} held by its local packages: {extra['layer_hold']}")
        if s.merge_from:
            old = s.merge_label or s.merge_from
            if s.merge_gating:
                print(f"  {where}{'':<36} unfinished merge of {old} — mmw site merge {old} {s.label} (or --abandon)")
            else:
                print(f"  {where}{'':<36} unfinished merge of {old} — its last steps didn't finish on their own; "
                      f"mmw site merge {old} {s.label} finishes them (and says why, if it can't)")
        for _repo_key, text in notes.get(name, []):
            if _repo_key == s.repo:
                print(f"  {where}{'':<36} {text}")
        for line in roots_by[name].narrowing(s.repo):
            print(f"  {where}{'':<36} {line}")
        if name not in dated_by_root:                   # one read per root, not one per repository
            dated_by_root[name] = getattr(roots_by[name], "dated_urls", lambda: [])()
        dated = [u for lab, u in dated_by_root[name] if lab == s.label]
        if dated:
            span = dated[0] if len(dated) == 1 else f"{dated[0]} … {dated[-1]}"
            print(f"  {where}{'':<36} dated: {span} ({len(dated)})")
            if name not in expired_by_root:
                expired_by_root[name] = getattr(roots_by[name], "dated_expired", lambda: [])()
            old = [u for lab, u in expired_by_root[name] if lab == s.label]
            if old:
                print(f"  {where}{'':<36} past Valid-Until: {len(old)} (newest {old[-1]}) — apt refuses "
                      "them unless the sources line says [check-valid-until=no]")
        marks = getattr(roots_by[name], "marks", None)
        for line in (marks(s.repo) if marks is not None else []):
            print(f"  {where}{'':<36} {line}")
    for name in mset.missing:
        print(f"  {name:<10} MISSING — its repositories aren't shown; {mset.missing_hint(name, MOUNT_IT)}")
    return 0


def _day_time(stamp: str) -> str:
    from mmw.site.versionref import day
    return f"{day(stamp)} {stamp[9:11]}:{stamp[11:13]}" if len(stamp) >= 13 else stamp


def history(repo: str, root: Path | None = None) -> int:
    from mmw.core.format import fmt_size
    try:
        r_, key = _repo(root, repo)
        tracks = r_.history(key)
        if not tracks and (line := lock_line(getattr(r_, "merge_finishing", dict)(), timed_out=False)):
            eprint(line)
            return 5
    except _ERRORS as e:
        return _fail(e)
    from mmw.core.point_diff import summary_counts
    from mmw.site.dated import sources_line
    from mmw.site.versionref import day_time
    from mmw.site.ops import heading_of, suite_of
    try:
        said = r_.point_notes(key) if hasattr(r_, "point_notes") else {}
    except _ERRORS:                                    # notes are extra: the history shows without them
        said = {}
    try:
        extra = r_.point_rows(key) if hasattr(r_, "point_rows") else {}
    except _ERRORS:
        extra = {}
    several = len({n for t, rows in tracks for n in (*t.networks, *(p.bundle.partition(" ")[2] for p, *_x in rows
                                                                    if p.bundle))}) > 1
    for t, rows in tracks:
        print(heading_of(t) + (f"  from {', '.join(t.networks)}" if several and t.networks else ""))
        for p, total, frees, mark in rows:
            arrow = "▶" if mark == "serving" else " "
            label = f" {p.snap_label}" if p.snap_label else ""
            tail = mark if mark else f"frees {fmt_size(frees)}"
            if several and p.bundle and not p.ident.startswith("combined:"):                 # whose bundle brought it
                tail += f" · {p.bundle.partition(' ')[2]}"
            row = extra.get(p.id) or {}
            changes = summary_counts(row["changes"]) if row.get("changes") is not None else ""
            print(f"{arrow} {day_time(p.date)}  {p.ident.split(':', 1)[-1][:6]}{label}  {changes:<12} "
                  f"{fmt_size(total):>10}  {tail}")
            if said.get(p.id):
                print(f"    {said[p.id]}")
            if row.get("dated"):                     # a suite: the line that pins a client; else the URL
                print("    " + (sources_line(row["dated"], suite_of(t), row.get("components") or []) if t.name
                                else row["dated"] + "/"))
    return 0


def diff(repo: str, a: str, b: str | None = None, track: str | None = None, root: Path | None = None) -> int:
    """`mmw site diff`: the packages that changed between two kept points."""
    from mmw.core.point_diff import describe
    try:
        r_, key = _repo(root, repo)
        print(describe(r_.diff(key, a, b, track)))
    except _ERRORS as e:
        return _fail(e)
    return 0


def package_history(repo: str, name: str, root: Path | None = None) -> int:
    """`mmw site history REPO --package NAME`: when each version arrived."""
    from mmw.core.point_diff import describe_package
    try:
        r_, key = _repo(root, repo)
        print(describe_package(name, r_.package_history(key, name)))
    except _ERRORS as e:
        return _fail(e)
    return 0


def merge(older: str, newer: str, dry_run: bool = False, yes: bool = False, root: Path | None = None,
          abandon: bool = False) -> int:
    """Make one repository of an archive held here under two URLs: `older`'s
    points join `newer`'s history, `newer` serves, `older` is forgotten.
    `abandon`: give up an unfinished one instead (`mmw.site.merge.abandon`)."""
    import sys
    from mmw.site.merge import describe
    if abandon:
        try:
            r_, _k = _repo(root, newer)
            said = r_.abandon_merge(older, newer, dry_run=True)        # what it would do: asked about, as merge is
            for line in said:
                print(line)
            if dry_run or said[0].startswith("no unfinished merge"):
                return 0
            if not yes:
                if not sys.stdin.isatty():
                    eprint("pass --yes to abandon it (no terminal to ask on)")
                    return 1
                from mmw.site.merge import FINISH_INSTEAD
                ask = (f"Finish the merge of {older} into {newer}?" if FINISH_INSTEAD in said[0]
                       else f"Abandon the merge of {older} into {newer}?")
                if input(f"{ask} [y/N] ").strip().lower() not in ("y", "yes"):
                    return 1
            lines = r_.abandon_merge(older, newer)
        except _ERRORS as e:
            return _fail(e)
        for line in lines:
            print(line)
        return 0
    try:
        from mmw.site import ops
        mset = _set(root)
        apart = ops.merge_apart(mset, older, newer)
        if apart is not None:
            raise ValueError(apart)
        r_, _k = ops.on_repo(mset, newer)
        plan = r_.merge_plan(older, newer)
    except _ERRORS as e:
        return _fail(e)
    if plan.already:
        print(f"{older} and {newer} are already one repository")
        return 0
    print(describe(plan))
    if plan.proof is None:
        eprint(f"nothing shows they are one repository ({plan.older}, {plan.newer}): no identical Release, "
               "no suite in common — merging them would mix two archives' histories")
        return 1
    if dry_run:
        return 0
    if not yes:
        if not sys.stdin.isatty():
            eprint("pass --yes to merge them (no terminal to ask on)")
            return 1
        if input(f"Merge {plan.older} into {plan.newer}? [y/N] ").strip().lower() not in ("y", "yes"):
            return 1
    try:
        from mmw.site.space import full_at
        with full_at(r_.info.location):
            lines = r_.merge(plan.older, plan.newer, confirmed=True)
    except (*_ERRORS, PermissionError) as e:
        return _fail(e)
    for line in lines:
        print(line)
    return 0


def combine(repo: str | None, whens: list[str], track: str | None = None, key: str | None = None,
            arches: list[str] = (), components: list[str] = (), block: list[str] = (), unblock: list[str] = (),
            again: bool = False, stop: bool = False, list_them: bool = False, yes: bool = False,
            root: Path | None = None) -> int:
    """Keep slices of a suite, or what several networks send of PyPI and VS
    Code, served together — what it changes for clients said first."""
    import sys
    editing = [o for o, v in (("--arch", arches), ("--component", components), ("--key", key), ("--block", block),
                              ("--unblock", unblock)) if v]
    if list_them or (again or stop) and (whens or editing) or again and stop:
        if whens or editing or again or stop:
            eprint(f"{'--list' if list_them else '--again' if again else '--stop'} goes by itself: "
                   "one thing at a time")
            return 1
        return _list_combined(repo, root)
    if repo is None:
        eprint("which repository? mmw site combine REPO …, or --list for what is kept combined")
        return 1
    if whens and (block or unblock):
        eprint("days start a merge, --block and --unblock edit one: one thing at a time")
        return 1
    ask = {"track": track, "whens": list(whens), "key": key, "arches": list(arches), "components": list(components),
           "block": list(block), "unblock": list(unblock), "again": again, "stop": stop}
    try:
        r_, k = _repo(root, repo)
        if not again:                              # that changes nothing it wasn't asked for already
            for line in r_.combine(k, dry_run=True, **ask).lines:
                print(line)
            if not yes:
                if not sys.stdin.isatty():
                    eprint("pass --yes to do it (no terminal to ask on)")
                    return 1
                if input("Go on? [y/N] ").strip().lower() not in ("y", "yes"):
                    return 1
        res = r_.combine(k, **ask)
    except _ERRORS as e:
        return _fail(e)
    name = " ".join(x for x in (repo, res.suite) if x)
    if not stop:
        print(f"combined {name} from {', '.join(res.sources)}" + (f", signed by {res.key}" if res.key_url else ""))
        if res.key_url:
            print(f"  clients trust it with: {res.key_url}")
    for line in res.lines:
        print(line)
    return 0


def _list_combined(repo: str | None, root: Path | None) -> int:
    try:
        if repo is not None:
            r_, key = _repo(root, repo)
            found = [(r_, r_.recipes(key))]
        else:
            mset = _set(root)
            found = [(r, r.recipes()) for r in mset.roots]
    except _ERRORS as e:
        return _fail(e)
    if not any(rows for _r, rows in found):
        print("nothing is kept combined — mmw site combine REPO starts it")
    for _r, rows in found:
        for row in rows:
            for line in row["lines"]:
                print(f"{row['label']}  {line}")
    return 0


def verify(root: Path | None = None, repair: bool = False, break_lock: bool = False, points: bool = False) -> int:
    from mmw.site import ops
    from mmw.site.lock import LockHeld
    try:
        mset = _all_of(_set(root, break_lock))
        if points:
            from mmw.commands.verify import describe_points
            found = check_points(mset)
            print(describe_points(found))
            return int(bool(found or mset.missing))
        if repair:
            fixed = sum(ops.set_verify(mset, repair_too=True).values())
            print(f"put {fixed} file(s) back from the store")
        problems = [f"{name}: {p}" for name, ps in ops.set_verify(mset).items() for p in ps]
    except (LockHeld, *_ERRORS) as e:
        return _fail(e)
    for p in problems:
        eprint(f"  ✗ {p}")
    if problems:
        eprint(f"{len(problems)} problem(s): `mmw site verify --repair` puts them back from the store")
        return 4
    if mset.missing:                                # what wasn't looked at is never called good
        print(f"every served file in {', '.join(r.info.name for r in mset.roots)} is what the mirror says it serves; "
              f"not checked: {', '.join(mset.missing)}")
        return 1
    print("every served file is what the mirror says it serves")
    return 0


def manage(root: Path | None = None) -> int:
    from mmw.site.mset import MirrorGone, SeveralMirrors, open_set
    problem, gone, several = "", False, False
    try:
        try:
            mset = _set(root)
        except SeveralMirrors as e:                 # the one opened last, and the page to pick another over it
            several, mset = True, open_set(set_id=e.mirrors[0][0])
    except MirrorGone as e:
        gone = True
        problem, mset = str(e), e.rootless()        # on a host that is down: open it as that, never as none
    except LookupError as e:
        problem = str(e)
        mset = None                                 # nothing opened yet: the TUI starts there
    except _ERRORS as e:
        return _fail(e)
    from mmw.cli import _run_tui
    from mmw.tui.site.app import SiteApp
    _run_tui(SiteApp(mset, problem, gone=gone, choose=several))                # restores the terminal, then restarts after an update
    return 0


def move(repo: str, to_root: str, root: Path | None = None, yes: bool = False, break_lock: bool = False) -> int:
    import sys
    from mmw.core.format import fmt_size
    from mmw.site import ops
    from mmw.site.lock import LockHeld
    try:
        mset = _set(root, break_lock)
        p = ops.move_preview(mset, repo, to_root)
        what = repo
        if p.whole_host:
            # A hostname is served from one root: the whole host moves.
            what = f"the whole host {', '.join(p.hosts)}"
            print(f"{', '.join(p.hosts)} is served from one root, so {repo} can't move on its own: "
                  f"{', '.join(p.labels)} move together, and switch together once everything is copied")
        print(f"moving {what} to {to_root} copies {fmt_size(p.copies)} first")
        if not yes:
            if not sys.stdin.isatty():
                eprint("pass --yes to move it (no terminal to ask on)")
                return 1
            if input(f"Move {what} to {to_root}? [y/N] ").strip().lower() not in ("y", "yes"):
                return 1
        r = ops.move_repo(mset, repo, to_root)
    except (LockHeld, *_ERRORS) as e:
        return _fail(e)
    print(f"moved {', '.join(r.moved)}: {r.files} file(s), {fmt_size(r.copied_bytes)} copied")
    for note in r.notes:
        print(f"! {note}")
    for note in r.tls_notes:
        print(f"! {note}")
    if r.nginx_changed:
        print(f"! nginx changed in {', '.join(r.nginx_changed)} — recreate them on the serving host")
    print("the old root still serves its copy until you run `mmw site tidy`")
    return 0


# What clearing the old copies rests on: mmw can't see whether it was done.
TIDY_ASKS = ("The old root's nginx goes on serving a moved repository's old copy until it is recreated. Recreate nginx in "
             "both roots first: clients still sent to the old copy find its files gone.")


def tidy(root: Path | None = None, break_lock: bool = False, yes: bool = False) -> int:
    import sys

    from mmw.site import ops
    from mmw.site.lock import LockHeld
    if not yes and sys.stdin.isatty():                 # a script, as before, isn't asked
        print(TIDY_ASKS)
        if input("Clear the old copies? [y/N] ").strip().lower() not in ("y", "yes"):
            return 1
    try:
        mset = _all_of(_set(root, break_lock))
        done = ops.tidy_set(mset)
    except (LockHeld, *_ERRORS) as e:
        return _fail(e)
    print(f"cleared the old copies of: {', '.join(done)}" if done else "nothing to tidy")
    for note in removable_conversion_backups(mset):
        print(note)
    return 0


def _passphrase(prompt: str = "CA key passphrase: ", confirm: bool = False) -> bytes | None:
    import getpass
    import os
    import sys
    env = os.environ.get("MMW_CA_PASSPHRASE")
    if env:
        return env.encode()
    if not sys.stdin.isatty():
        return None
    first = getpass.getpass(prompt)
    if confirm and getpass.getpass("Again: ") != first:
        eprint("the two passphrases differ — nothing made")
        return None
    return first.encode()


def ca_load(cert: Path, key: Path) -> int:
    from mmw.core.certs import CAKeyEncrypted
    from mmw.site import certs
    try:
        try:
            subject = certs.load_ca(cert, key, None)
        except CAKeyEncrypted:
            password = _passphrase()
            if password is None:
                eprint(f"{key} is encrypted — run this in a terminal, or set MMW_CA_PASSPHRASE")
                return 1
            subject = certs.load_ca(cert, key, password)
    except (ValueError, FileNotFoundError) as e:
        eprint(str(e))
        return 1
    print(f"CA {subject} loaded (mmw keeps only where it is: {cert}, {key})")
    return 0


def ca_make(out: Path, name: str, encrypt: bool = False) -> int:
    from mmw.site import certs
    try:
        password = None
        if encrypt:
            password = _passphrase("Passphrase for the new CA key: ", confirm=True)
            if not password:
                eprint("--encrypt needs a passphrase: run this in a terminal, or set MMW_CA_PASSPHRASE")
                return 1
        crt, key = certs.make_ca(out, name, password)
        certs.load_ca(crt, key, password)
    except (ValueError, FileExistsError, FileNotFoundError) as e:
        eprint(str(e))
        return 1
    print(f"made CA {name!r}: {crt}, {key}")
    print(certs.TRUST.format(crt=crt, key=key, name=name))
    return 0


def ca_show() -> int:
    from mmw.site import certs
    try:
        info = certs.show_ca()
    except (ValueError, FileNotFoundError) as e:
        eprint(str(e))
        return 1
    if info is None:
        print("no CA yet — mmw site ca load --cert … --key …, or mmw site ca make --out …")
        return 0
    subject, expires, crt, key = info
    print(f"{subject}\n  expires {expires:%Y-%m-%d}\n  certificate {crt}\n  key {key}")
    return 0


def certs(root: Path | None = None, days: int = 730, force: bool = False, out: Path | None = None) -> int:
    from mmw.core.certs import CAKeyEncrypted
    from mmw.site import certs as site_certs
    try:
        h = _all_of(_set(root))
        try:
            results = site_certs.sign_set(h, password=None, days=days, force=force)
        except CAKeyEncrypted:
            password = _passphrase()
            if password is None:
                eprint("the CA key is encrypted — run this in a terminal, or set MMW_CA_PASSPHRASE")
                return 1
            results = site_certs.sign_set(h, password=password, days=days, force=force)
    except _ERRORS as e:
        eprint(str(e))
        return 1
    recreate = []
    for r in results:
        hosts = f" ({len(r.hostnames)} hostname(s))" if r.hostnames else ""
        print(f"  {r.root:<12} {r.action}{hosts}")
        for note in r.notes:
            print(f"    {note}")
        if r.action == "signed" or any("recreate" in n for n in r.notes):
            recreate.append(r.root)
    if recreate:
        print(f"! recreate nginx in {', '.join(recreate)} on the serving host")
    if out is not None:
        try:
            for line in collect(h, out):
                print(line)
        except (ValueError, OSError) as e:
            eprint(str(e))
            return 1
    return 0


def collect(mset, out: Path) -> list[str]:
    """Each root's certificate and key, and the CA's certificate, in `out` —
    for a proxy in front of the mirror. What was done."""
    from mmw.site import certs as site_certs
    local = [(r.info.name, Path(r.info.path)) for r in mset.roots if r.is_local]
    # An older site records its CA in a root's own settings: whichever has one.
    settings = next((s for s in (r.site_settings() for r in mset.roots if r.is_local)
                     if s is not None and s.ca_cert is not None), None)
    names = site_certs.collect_certs(local, mset.network, Path(out).expanduser(), settings=settings)
    skipped = [r.info.name for r in mset.roots if not r.is_local]
    return [f"collected in {out}: {', '.join(names)}",
            *([f"  (over ssh, collect on that machine: {', '.join(skipped)})"] if skipped else [])]


def bundle(to: str, out: str, repos: list[str] | None, since: str | None, all_: bool, dry_run: bool,
           root: Path | None = None, break_lock: bool = False, yes: bool = False) -> int:
    """`mmw site bundle`: this mirror's points for another network."""
    import sys
    from mmw.core.format import fmt_size
    from mmw.site.export import export_bundle, is_bundle, replaces
    from mmw.site.lock import LockHeld
    if since and all_:
        eprint("choose one: --since or --all")
        return 2
    if not dry_run and not yes and (there := replaces(out)):
        if sys.stdin.isatty():
            if input(f"{there}. Replace it? [y/N] ").strip().lower() not in ("y", "yes"):
                return 1
        elif not is_bundle(Path(out).expanduser()):    # a script's last bundle is replaced, as ever; nothing else
            eprint(f"{there} — name another file, or pass --yes to replace it")
            return 1
    mode = "all" if all_ else "since" if since else "new"
    say = eprint if out == "-" else print            # stdout carries the tar itself
    try:
        mset = _set(root, break_lock)
        def summary(plan) -> None:
            if plan.new_target and mode == "new":
                known = f" (known targets: {', '.join(plan.known_targets)})" if plan.known_targets else ""
                say(f"first export to '{plan.target}': nothing recorded as sent there, so everything goes{known}")
            n = len(plan.per_repo)
            say(f"{mset.network or 'this mirror'} → {plan.target}: {plan.points} point(s) of {n} "
                f"repositor{'y' if n == 1 else 'ies'}, {plan.files} file(s), {fmt_size(plan.bytes)}")
            for label, points in sorted(plan.per_repo.items()):
                say(f"  {label}  {', '.join(points)}")
            for s in plan.skipped:
                say(f"  skipped: {s}")
            for note in plan.notes:
                eprint(f"warning: {note}")
        # One plan: what is said is what is written.
        export_bundle(mset, to, out, repos=set(repos) if repos else None, mode=mode, since=since,
                      dry_run=dry_run, on_plan=summary)
        if dry_run:
            say(f"would write {out}")
            return 0
    except (LockHeld, *_ERRORS) as e:
        return _fail(e)
    if out != "-":
        print(f"wrote {out}")
    return 0


def _hash_progress(where: Path):
    """Every few thousand files hashed, a line on stderr — adopting a big
    tree takes a while."""
    import sys
    seen = [0, 0]

    def tick(_rel: str, size: int) -> None:
        seen[0] += 1
        seen[1] += size
        if seen[0] % 5000 == 0:
            from mmw.core.format import fmt_size
            print(f"  {where}: {seen[0]:,} files read ({fmt_size(seen[1])})", file=sys.stderr)
    return tick


def _served_elsewhere(mset, target, bases) -> dict:
    """APT bases of the tree, and "pypi"/"vscode", that a root of the mirror
    other than `target` serves → that root."""
    from mmw.site import ops
    roots = {r.info.name: r for r in mset.roots}
    out = {}
    for name, st in ops.set_status(mset):
        if name == target.info.name:
            continue
        for b in st.bases:
            if b in bases:
                out[b] = roots[name]
        if st.repo in ("pypi", "vscode"):
            out[st.repo] = roots[name]
    return out


def _apply_providers_elsewhere(managed, elsewhere: dict, r, hashing) -> None:
    """The tree's PyPI and VS Code points into the root that serves each
    already (one over ssh: left out, said)."""
    from mmw.site.adopt import apply_provider_tree, apt_bases, provider_of
    from mmw.site.provider_tree import PROVIDER_LABELS
    bases = apt_bases(managed.rows)
    has = {provider_of(rel) for rel in managed.rows if not any(rel.startswith(b + "/") for b in bases)}
    for repo in ("pypi", "vscode"):
        other = elsewhere.get(repo)
        if other is None or repo not in has:
            continue
        label = PROVIDER_LABELS[repo]
        if not other.is_local:
            r.lines.append(f"  {label}: served by root {other.info.name}, over ssh — left out here; adopt this "
                           f"tree on that machine to add its point")
            continue
        got = other.adopt_provider_tree(apply_provider_tree(managed, repo), progress=hashing(managed.path))
        r.lines.append(f"  {label}: into root {other.info.name}, as a point of its repository")
        r.lines.extend(got.lines)
        r.differs.update({f"{label} (root {other.info.name})": n for n in got.differs.values()})
        r.incomplete.update({f"{label} (root {other.info.name})": n for n in got.incomplete.values()})
        r.refused.update({f"{label} (root {other.info.name})": why for why in got.refused.values()})


def _adopt_apply(managed, root: Path | None, dry_run: bool, yes: bool, break_lock: bool,
                 say=print, err=eprint, hashing=_hash_progress) -> int:
    """A tree apply.py manages: converted in place (no --root), or adopted
    into the mirror --root names."""
    import sys

    from mmw.site import recents
    from mmw.site.adopt import HELD_BACK, apt_bases, blocks_in_place, check_apply_tree, held_back
    from mmw.site.lock import LockHeld
    bases = apt_bases(managed.rows)
    say(f"An apply.py tree of {managed.network} at {managed.path} (as of {managed.created}): "
          f"{len(managed.rows):,} files")
    for b in bases:
        say(f"  {b}  — an APT repository (named by the network's next bundle)")
    say("  the rest — the network's own files (keys, nginx, other repositories)")
    target, elsewhere = None, {}
    if root is not None:
        try:
            mset = _set(root, break_lock)
            target = mset.roots[0]
            elsewhere = _served_elsewhere(mset, target, bases)
        except _ERRORS as e:
            return (err(str(e).strip("'\"")) or 1)
        if not target.is_local:
            err(f"{target.info.name} is over ssh — run mmw site adopt on that machine")
            return 1
        say(f"→ into {target.info.name}")
    else:
        say("→ in place: it becomes a root of an mmw mirror; served files stay as they are")
    if dry_run:
        try:
            checked = check_apply_tree(managed, progress=hashing(managed.path))
        except _ERRORS as e:
            return (err(str(e)) or 1)
        say(f'Checked {len(checked.present):,} files against the recorded manifest.')
        held = held_back(checked) if target is None else []      # in place: files missing keep them the network's
        for what, found in checked.differs.items():
            say(f'  {what}: differs from the manifest: {_files(len(found))} — ' +
                ('kept as they are, with the rest of it' if what in held else 'adopted as they are, marked'))
        for what, n in checked.missing.items():
            say(f'  {what}: {n} file(s) missing from the original tree' + (f' — {HELD_BACK}' if what in held else ''))
        for rel in checked.missing_paths[:10]:
            say(f'  missing: {rel}')
        if len(checked.missing_paths) > 10:
            say(f'  … and {len(checked.missing_paths) - 10:,} more missing files')
        if target is None and blocks_in_place(checked):
            err('Not ready to upgrade — restore the named files and Look again; nothing has been changed.')
            return 1
        return 0
    if not yes:
        if not sys.stdin.isatty():
            err("pass --yes to adopt it (no terminal to ask on)")
            return 1
        if input("Adopt it? [y/N] ").strip().lower() not in ("y", "yes"):
            return 1
    try:
        if target is None:
            from mmw.site.adopt import adopt_apply_tree
            if break_lock:
                from mmw.site.home import root_home
                from mmw.site.lock import break_lock as clear_lock
                clear_lock(root_home(managed.path))
            r = adopt_apply_tree(managed, progress=hashing(managed.path))
        else:
            r = target.adopt_apply_tree(managed, progress=hashing(managed.path),
                                        elsewhere={g: other.info.name for g, other in elsewhere.items()})
            _apply_providers_elsewhere(managed, elsewhere, r, hashing)
    except (*_ERRORS, LockHeld) as e:
        if target is None:
            from mmw.site.home import root_home
            if disk_io.ops.exists(root_home(managed.path) / 'adoption.json'):
                err('Upgrade is unfinished; progress is saved. Fix the problem, then Look and Adopt the same folder again.')
        return (err(str(e).strip("'\"")) or (5 if isinstance(e, LockHeld) else 1))
    complete = r.converted
    if target is None and complete:
        recents.remember(str(managed.path))
    for line in r.lines:
        say(line)
    for what, why in r.refused.items():
        say(f"  {what} refused: {why}")
    for what, n in r.differs.items():
        say(f"  {what}: differs from the manifest: {_files(n)}")
    for what, n in r.incomplete.items():
        say(f"  {what} stored incomplete: {n} file(s) missing")
    if target is None and not complete:
        err('Not adopted — restore the named files and Look again; the original mirror is unchanged.')
        return 1
    say(f"adopted ({r.linked} linked" + (f", {r.copied} copied" if r.copied else "") + ") — the "
          "network's next mmw bundle names its repositories")
    return 0


def _exists(path: Path) -> bool:
    try:
        disk_io.ops.stat(path)
        return True
    except OSError:
        return False


def _adopt_host(path: Path, root: Path | None, repo: str | None) -> tuple[str, str, str | None] | None:
    """Where adopting `path` runs, when not here: (host, the folder there,
    the root there or None for that host's own). A `HOST:/PATH` folder runs
    on HOST; a plain one on the root over ssh that --root or --repo names, or
    — when it isn't a folder here — the mirror's first root, when over ssh."""
    from mmw.site import ssh
    kind, host, far_path = ssh.parse_location(str(path))
    root_kind, root_host, root_path = ssh.parse_location(str(root)) if root is not None else ("local", None, None)
    if kind == "ssh":
        if root is not None:
            if root_kind != "ssh" or root_host != host:
                raise ValueError(f"{path} is on {host}, but the root {root} isn't — adopting links the files "
                                 "into the root's store, so both must be on one machine")
            return host, far_path, root_path
        if repo is not None:
            r, _key = _set(None).root_for_repo(repo)
            if r.is_local or r.host != host:
                raise ValueError(f"{path} is on {host}, but {repo} is in {r.info.name} — adopting links the "
                                 "files into the root's store, so both must be on one machine")
            return host, far_path, r.path
        try:
            mine = [r for r in _set(None).roots if not r.is_local and r.host == host]
        except _ERRORS:
            mine = []                                   # no mirror opened here: the one on that host
        return host, far_path, mine[0].path if mine else None
    if root_kind == "ssh":
        return root_host, str(path), root_path
    if repo is not None:
        r, _key = _set(root).root_for_repo(repo)
        return None if r.is_local else (r.host, str(path), r.path)
    if root is None and not _exists(path):
        try:
            first = _set(None).roots[0]
        except (*_ERRORS, IndexError):
            return None
        if not first.is_local:
            return first.host, str(path), first.path
    return None


def _files(n: int) -> str:
    return f"{n} file{'s' if n != 1 else ''}"


_HASHED = re.compile(r"^\s+.+: [\d,]+ files read \(.+\)$")      # _hash_progress's lines


def _adopt_over_ssh(host: str, far_path: str, far_root: str | None, repo, as_base, key, unverified: bool,
                    dry_run: bool, yes: bool, break_lock: bool, say, err, said) -> int:
    """`mmw site adopt` on `host`, its lines streamed here. Its terminal
    isn't this one, so asking happens here: it looks (--dry-run), this side
    asks, then it adopts (--yes). A key file here goes over ssh's stdin."""
    import sys

    from mmw.site import ssh
    args = ["site", "adopt", far_path, *(["--root", far_root] if far_root else []),
            *(["--repo", repo] if repo else []), *(["--as", as_base] if as_base else []),
            *(["--key", "-"] if key is not None else []), *(["--unverified"] if key is None else []),
            *(["--break-lock"] if break_lock else [])]
    data = disk_io.ops.read_bytes(Path(key)) if key is not None else None

    def to_err(line: str) -> None:
        (said if said is not None and _HASHED.match(line) else err)(line.strip() if said else line)

    def run(*extra: str) -> int:
        return ssh.stream(host, ssh.mmw_argv(*args, *extra), out=say, err=to_err, input=data)
    def adopted_there() -> int:
        """Adopted, and the mirror it went to opened here too, as a local one is."""
        code = run("--yes")
        if code == 0:
            _open_adopted(host, far_root or far_path)
        return code
    try:
        ssh.check_remote_mmw(host)
        say(f"On {host}:")
        if dry_run or yes:
            return run("--dry-run") if dry_run else adopted_there()
        if not sys.stdin.isatty():
            err("pass --yes to adopt them (no terminal to ask on)")
            return 1
        code = run("--dry-run")
        if code != 0:
            return code
        if input("Adopt them? [y/N] ").strip().lower() not in ("y", "yes"):
            return 1
        return adopted_there()
    except _ERRORS as e:
        return (err(str(e).strip("'\"")) or 1)


def _open_adopted(host: str, there: str) -> None:
    """Remember the root on `host` that was adopted into: the folder itself,
    now a mirror, or else the mirror that machine has opened."""
    from mmw.site import recents
    from mmw.site.mset import root_at
    from mmw.site.sshroot import opened_on
    try:
        for path in (there, *opened_on(host)):
            if (found := root_at(f"{host}:{path}")) is not None:
                if found.info.location not in recents.known():
                    recents.remember(found.info.location)
                return
    except _ERRORS:                                 # adopted all the same: mmw site open HOST:/PATH opens it
        pass


def adopt(path: Path, root: Path | None = None, repo: str | None = None, as_base: str | None = None,
          key: Path | None = None, unverified: bool = False, dry_run: bool = False, yes: bool = False,
          break_lock: bool = False, say=print, err=eprint, hashing=_hash_progress, said=None) -> int:
    """`mmw site adopt` (`_adopt`), any failure said in words: a file that
    changes or goes while the tree is read, a folder that can't be."""
    try:
        return _adopt(path, root, repo, as_base, key, unverified, dry_run, yes, break_lock, say, err, hashing, said)
    except _ERRORS as e:
        from mmw.site.db import error_words
        gone = isinstance(e, FileNotFoundError) and str(getattr(e, "filename", "") or "").startswith(str(path))
        err(error_words(e) + (" — it went while the folder was being read: stop what writes there, then adopt again"
                              if gone else ""))
        return 5 if isinstance(e, _lock_held()) else 1


def _adopt(path: Path, root: Path | None, repo: str | None, as_base: str | None, key: Path | None, unverified: bool,
           dry_run: bool, yes: bool, break_lock: bool, say, err, hashing, said) -> int:
    """Take over the APT trees under `path` and the PyPI and VS Code trees
    other tools laid out there (bandersnatch, vscodeoffline): report them —
    APT trees by suite — check each, and adopt them; the trees themselves are
    never changed. `hashing(where)`:
    a `(rel, size)` callback per file read (default: a line on stderr now and then).

    Adopting links the files into a root's store, so it runs where the files
    and the root are: a `[user@]host:/path`, or a root over ssh, runs `mmw
    site adopt` on that host, its lines streamed back (`said(text)`: its
    how-far lines, when given; else they go to `err`)."""
    import sys
    import tempfile

    from mmw.site.adopt import check_tree, find_apply_tree, find_trees, keyring_from, new_repo_key, outside_links
    from mmw.site.db import error_words
    from mmw.site.space import full_at
    from mmw.site.provider_tree import (
        PROVIDER_LABELS,
        check_provider_tree,
        find_provider_trees,
        inside_root,
        serves_in_place,
    )
    from mmw.site.versionref import day
    try:
        far = _adopt_host(Path(path), root, repo)
    except _ERRORS as e:
        return (err(str(e).strip("'\"")) or 1)
    path = Path(path).expanduser()                  # from HOST:~/tree no shell did
    if far is not None:
        return _adopt_over_ssh(*far, repo, as_base, key, unverified, dry_run, yes, break_lock, say, err, said)
    if not _exists(Path(path)):
        err(f"{path} doesn't exist on this machine — for a folder on another, give it as HOST:/PATH")
        return 1
    if str(key) == "-":                       # sent over ssh by the side that asked (see _adopt_over_ssh)
        key_bytes = sys.stdin.buffer.read()
    elif key is not None:
        key_bytes = disk_io.ops.read_bytes(Path(key))
    else:
        key_bytes = None
    try:
        managed = find_apply_tree(Path(path))
    except ValueError as exc:                  # a damaged manifest never stops adopt: go by what is in the folder
        say(f"{exc} — the manifest can't be read; adopting the folder by what is in it instead")
        managed = None
    except _ERRORS as exc:
        return (err(str(exc)) or 1)
    if managed is not None:
        return _adopt_apply(managed, root, dry_run, yes, break_lock, say, err, hashing)
    providers, why_not = find_provider_trees(Path(path))
    trees = find_trees(Path(path), skip=[d for t in providers for d in t.data_dirs])
    if not providers:                          # a provider's own links are followed, and said with it
        for link, to in outside_links(Path(path), trees):
            say(f"{link} is a link to {to}, outside this folder: not followed — a mirror's root is one disk; "
                f"adopt it where it is: mmw site adopt {to.parent if to.name == link.name else to}")
    if not trees and not providers:
        for line in why_not:
            err(f"found, but not readable: {line}")
        err(_NOTHING_TO_ADOPT.format(path=path))
        return 1
    for line in why_not:
        err(f"found, but not readable: {line}")
    if as_base and not trees:
        say("--as applies to APT trees; PyPI and VS Code serve at their own hosts")
    try:
        new_at = _new_mirror_at(Path(path), root, repo)
        if new_at is not None:                 # no mirror yet: the folder becomes one, in place
            mset, target, repo_key, root_dir = None, None, None, new_at
        else:
            mset = _set(root, break_lock)
            if repo is not None:
                target, repo_key = mset.root_for_repo(repo)
            else:
                target, repo_key = mset.roots[0], None
            root_dir = target.info.path
    except _ERRORS as e:
        return (err(str(e).strip("'\"")) or 1)
    if target is not None and not target.is_local:
        err(f"{target.info.name} is over ssh — run mmw site adopt on that machine")
        return 1

    def in_place(t, base: str) -> bool:
        """The tree is where the root serves `base`: served as it lies."""
        return Path(t.path).resolve() == (Path(root_dir) / base).resolve()

    groups: dict[tuple, list] = {}
    for t in trees:
        groups.setdefault(t.identity(), []).append(t)
    dest: dict[tuple, tuple] = {}         # identity → (repo key, label, base, the root it goes to)
    candidates = [] if mset is None else [r for r in mset.roots if r.is_local] if repo is None else [target]
    for ident, members in groups.items():
        match, match_root = None, target
        for r in candidates:                        # a suite already here, in any root of the set
            match = r.adoption_match(members[0], repo_key)
            if match is not None:
                match_root = r
                break
        origin, _label, name = ident
        members = sorted(members, key=lambda t: min(x.date for x in t.tracks))
        say(f"Found {len(members)} tree{'s' if len(members) > 1 else ''} of {origin or '?'} {name or '?'}:")
        for t in members:
            suites = ", ".join(f"{x.dir.rsplit('/', 1)[-1] or name} {day(x.date)}" for x in t.tracks)
            say(f"  {t.path}  {suites}")
        base = _base_of(as_base) if as_base else _served_as(members[-1].path, root_dir)
        where = " — in place, served where it is" if base and in_place(members[-1], base) else ""
        if match is not None:
            dest[ident] = (*match, match_root)
            say(f"→ {match[1]} (already here, at {match[2]})")
        elif base:
            dest[ident] = (None, origin or base, base, target)
            say(f"→ a new repository served at https://{base}/ ({new_repo_key(base)}){where}")
        else:
            err(f"{origin} {name} is new here — say where it is served: --as HOST/PATH "
                   "(e.g. --as deb.debian.org/debian); a tree kept under its host "
                   "(…/deb.debian.org/debian) is served where it is")
            return 1

    with tempfile.TemporaryDirectory() as tmp:
        keys = [key_bytes] if key_bytes is not None else target.network_keys() if target is not None else []
        keyring = keyring_from(keys, Path(tmp) / "keys.gpg") if keys else None
        if keyring is None and trees:
            say("no key to check the signatures with — signatures not checked — "
                "mmw site check-signatures checks them later")
        checked = []
        for t in sorted(trees, key=lambda t: min(x.date for x in t.tracks)):
            check = check_tree(t, keyring, progress=hashing(t.path))
            checked.append((t, check))
            sig = sorted(set(check.signature.values()))
            notes = [", ".join(sig)]
            signers = sorted(set(check.signed_by.values()))
            if signers:                          # any key under keys/ can verify: say whose it was
                notes.append("by " + "; ".join(signers))
            if check.missing:
                notes.append(f"{len(check.missing)} file(s) missing")
            if check.refused:
                notes.append("refused: " + "; ".join(f"{d.rsplit('/', 1)[-1] or 'files'}: {why}"
                                                     for d, why in check.refused.items()))
            nd = sum(len(v) for v in check.differs.values())
            if nd:
                notes.append(f"{_files(nd)} {'differs' if nd == 1 else 'differ'} from their Release — "
                             "adopted as they are, marked")
            if check.release_differs:
                notes.append("Release and InRelease differ — adopted both; apt reads InRelease")
            say(f"  {t.path}: {' · '.join(notes)}")
            stray = check.strays
            if check.unhashed:
                n = sum(check.unhashed.values())
                say(f"    adopted as they are: {n} index entr{'y' if n == 1 else 'ies'} with no SHA256 (MD5 only) — "
                    "nothing to check those files by")
            if stray:
                parts = ([f"{len(stray['pool'])} pool file(s) no index names"] if stray.get("pool") else []) + \
                        ([f"{len(stray['other'])} other file(s)"] if stray.get("other") else []) + \
                        ([f"{len(stray['damaged'])} not what their name or SHA256SUMS says"]
                         if stray.get("damaged") else []) + \
                        ([f"{len(stray['unlisted'])} by-hash file(s) of earlier Releases"]
                         if stray.get("unlisted") else [])
                if parts:
                    say(f"    adopted as they are: {', '.join(parts)}")
                if stray.get("unreadable"):
                    say(f"    not adopted: {len(stray['unreadable'])} unreadable")
        provider_into = {}          # repo → the root holding it already (None: the target)
        unchecked = []              # trees whose check failed: said, left out, the others still adopted
        for t in providers:
            label = PROVIDER_LABELS[t.repo]
            say(f"Found {label} ({t.source}) at {t.where()}: {_files(len(t.files))}, as of {day(t.stamp)}")
            here = None if mset is None else next(
                (r for r in mset.roots if r.is_local and r.repo_key(t.repo)), None)
            provider_into[t.repo] = here
            say(f"→ {label} (already here, in {here.info.name}: this tree is a new point of it)" if here
                else f"→ a new repository, {label}")
            try:
                differs = check_provider_tree(t, progress=hashing(t.path))
            except _ERRORS as e:
                err(f"{t.path}: {e} — {label} not adopted; fix that and adopt again")
                unchecked.append(id(t))
                continue
            notes = []
            lacking = t.missing                                      # what adopting serves the point without
            if lacking:
                notes.append(f"{len(lacking)} file(s) its index names are missing — left out, the rest is served")
            if differs:
                notes.append(f"{_files(len(differs))} {'differs' if len(differs) == 1 else 'differ'} from its "
                             "index — adopted as they are, marked")
            if notes:
                say(f"  {t.path}: {' · '.join(notes)}")
            for w in t.warnings[:10]:
                say(f"    {w}")
            if len(t.warnings) > 10:
                say(f"    … and {len(t.warnings) - 10:,} more")
        if dry_run:
            return 0
        if not yes:
            if not sys.stdin.isatty():
                err("pass --yes to adopt them (no terminal to ask on)")
                return 1
            if input("Adopt them? [y/N] ").strip().lower() not in ("y", "yes"):
                return 1
        if new_at is not None:
            try:
                with full_at(new_at):
                    into_new = _make_mirror(new_at, break_lock)
            except _ERRORS as e:
                return (err(error_words(e)) or 1)
            say(f"{new_at} is now an mmw mirror (no network yet: the first bundle applied here claims it)")
            dest = {k: (*v[:3], into_new) for k, v in dest.items()}
            target = into_new
        adopted, failed, moved, kept_inside = 0, 0, False, []
        # The tree lying where its repository is served goes first: once its
        # files are in the store, serving another over it loses nothing.
        for t, check in sorted(checked, key=lambda tc: not in_place(tc[0], dest[tc[0].identity()][2])):
            key_here, label, base, into = dest[t.identity()]
            moved = moved or not in_place(t, base)
            try:
                with full_at(into.info.path):
                    r = into.adopt_tree(t, check, repo=key_here, label=label, base=base,
                                        progress=hashing(t.path))
            except _ERRORS as e:
                err(f"{t.path}: {error_words(e)}")
                failed = max(failed, 5 if isinstance(e, _lock_held()) else 1)
                continue
            if key_here is None:                       # the next tree of this group joins it
                dest[t.identity()] = (r.repo, r.label, base, into)
            adopted += 1
            how = f"{r.linked} linked" + (f", {r.copied} copied" if r.copied else "")
            say(f"adopted {t.path} ({how})")
            for line in r.lines:
                say(line)
            for suite, why in r.refused.items():
                say(f"  {r.label}  {suite} refused: {why}")
            for suite, n in r.incomplete.items():
                say(f"  {r.label}  {suite} stored incomplete: {n} file(s) missing")
            for suite, why in r.signature_bad.items():
                say(f"  {r.label}  {suite} signature bad: {why}")
            for suite, n in r.differs.items():
                say(f"  {r.label}  {suite} differs from its Release: {_files(n)}")
        for t in (t for t in providers if id(t) not in unchecked):
            label = PROVIDER_LABELS[t.repo]
            into = provider_into.get(t.repo) or target
            moved = moved or any(not serves_in_place(Path(into.info.path), p) for p in t.originals)
            try:
                with full_at(into.info.path):
                    r = into.adopt_provider_tree(t, progress=hashing(t.path))
            except _ERRORS as e:
                err(f"{t.path}: {error_words(e)}")
                failed = max(failed, 5 if isinstance(e, _lock_held()) else 1)
                continue
            adopted += 1
            how = f"{r.linked} linked" + (f", {r.copied} copied" if r.copied else "")
            say(f"adopted {label} from {t.where()} ({how})")
            kept_inside += [(p, into.info.path) for p in t.originals if inside_root(Path(into.info.path), p)]
            shown = {f"  {w}" for w in t.warnings}             # listed with what was found
            for line in r.lines:
                if line not in shown:
                    say(line)
            for _repo, why in r.refused.items():
                say(f"  {label} refused: {why}")
            for _repo, n in r.incomplete.items():
                say(f"  {label} stored incomplete: {n} file(s) missing")
            for _repo, n in r.left_out.items():
                say(f"  {label}: {n} file(s) its index names are missing — not offered; put them back and adopt "
                    "again to serve them")
            for _repo, n in r.differs.items():
                say(f"  {label} differs from its index: {_files(n)}")
    if moved:
        say(f"{path} was not changed — remove the adopted trees yourself once you're satisfied "
            "(not the ones served in place)")
    for tree_at, root_at_ in kept_inside:
        say(f"{tree_at} is inside the mirror at {root_at_}: kept as it is, not offered for removal — "
            "its files are in the store now; delete it yourself once you're satisfied")
    if not moved and not kept_inside and adopted:
        say(f"{path} is served where it is — nothing was moved or copied")
    return failed or (0 if adopted and not unchecked else 1)


_NOTHING_TO_ADOPT = (
    "nothing mmw can adopt under {path} — it looks for:\n"
    "  an APT archive: dists/*/Release (or a Release beside its Packages), at any depth\n"
    "  a mirror apply.py or a publish keeps: .mmw/manifest.jsonl at its top\n"
    "  a bandersnatch mirror: web/simple and web/packages (give its folder, or the one above it)\n"
    "  a vscodeoffline mirror: artifacts/ with extensions/ or installers/ (give its folder, or the one above it)\n"
    "Give the folder that holds them — or copy the mirror onto this machine whole first, then adopt that.")


def _new_mirror_at(path: Path, root: Path | None, repo: str | None) -> Path | None:
    """Where adopting makes a new mirror, or None: into the one there is.
    With no mirror opened on this machine, the folder adopted from becomes
    one (or --root, a folder that holds no mirror yet)."""
    from mmw.site.mset import MirrorGone, NoMirror, open_set, root_at
    if root is not None:
        if root_at(str(root)) is not None:
            return None
        if repo is not None:
            raise FileNotFoundError(f"no mirror at {root} — to make one there: "
                                    f"mmw site apply BUNDLE --root '*'={root}; "
                                    "to use a mirror elsewhere: mmw site open PATH")
        return Path(root).expanduser().resolve()
    if repo is not None:
        return None
    try:
        open_set()
    except NoMirror:
        return Path(path).expanduser().resolve()
    except MirrorGone as e:
        if e.far:                                 # up again later: never a second mirror unasked
            raise LookupError(f"{e}\nto make a new mirror instead: mmw site adopt {path} --root {path}") from None
        for loc, why in e.shut.items():
            eprint(f"! the mirror at {loc} isn't here ({why}) — this folder becomes a new one")
        return Path(path).expanduser().resolve()
    return None


def _served_as(tree: Path, root_dir: Path) -> str | None:
    """A tree kept under its host in the root (ROOT/deb.debian.org/debian,
    as apt-mirror lays them out): served there. None: say where (--as)."""
    try:
        rel = Path(tree).resolve().relative_to(Path(root_dir).resolve()).as_posix()
    except ValueError:
        return None
    host = rel.split("/", 1)[0]
    return rel if rel != "." and "." in host.strip(".") else None


def _base_of(as_base: str) -> str:
    """`--as HOST/PATH` as the folder it is served from: a port is `HOST_PORT`
    there, as for every mirrored URL."""
    host, sep, rest = as_base.strip("/").partition("/")
    return host.replace(":", "_") + sep + rest


def _make_mirror(at: Path, break_lock: bool = False):
    """A new mirror at `at`, of no network yet, opened here: its root."""
    from mmw.site import home as H
    from mmw.site import recents
    H.init_root(at, name="main", set_id=H.new_set_id(), network=None)
    recents.remember(str(at))
    return _set(at, break_lock).roots[0]


def recheck(roots, key: Path | None = None, *, told=lambda root: None) -> list[tuple[str, str, str]]:
    """Every root's points adopted unverified, checked now where their files
    are: (label, "suite date", verdict) each. `told(root)` before each. The
    one check the CLI and the TUI run. A root that can't be asked raises: what
    wasn't checked is never "nothing to check"."""
    data = disk_io.ops.read_bytes(Path(key).expanduser()) if key else None
    out = []
    for r in roots:
        told(r)
        found = r.check_signatures(data)
        if found is None:
            raise ValueError(f"{r.info.name}: no key to check with — pass --key FILE (upstream's public key)")
        out += found
    return out


def check_signatures(root: Path | None = None, key: Path | None = None, break_lock: bool = False) -> int:
    """Check the signatures of points adopted unverified, now that a key is here."""
    try:
        mset = _all_of(_set(root, break_lock))
    except _ERRORS as e:
        return _fail(e)
    roots = mset.roots
    checked, code = 0, int(bool(mset.missing))       # what wasn't asked is never "nothing to check"
    for r in roots:
        try:
            for label, what, verdict in recheck([r], key):
                checked += 1
                code = code if verdict == "verified" else 1
                print(f"  {label}  {what}  {verdict}")
        except _ERRORS as e:                             # said; the other roots are still checked
            code = max(code, _fail(e))
    if not checked and not code:
        print("nothing to check — every adopted point's signature was checked when it was adopted "
              "(a tree apply.py managed came from a bundle the connected side checked)")
    return code


def where_adopted(root, o) -> str:
    """An adopted tree's path as this machine names it."""
    return str(o.path) if root.is_local else f"{root.host}:{o.path}"


def roots_beside(root, roots) -> list[Path]:
    """The mirror's roots on `root`'s machine: removing a tree never takes one."""
    return [Path(r.info.path) for r in roots
            if r.is_local == root.is_local and (root.is_local or r.host == root.host)]


def adopted(root: Path | None = None, remove: Path | None = None, yes: bool = False) -> int:
    """The trees adopted from, with what removing each frees; `remove` one."""
    import sys

    from mmw.core.format import fmt_size
    try:
        roots = _all_of(_set(root)).roots
    except _ERRORS as e:
        return _fail(e)
    if remove is None:
        listed, code = 0, 0
        for r in roots:
            try:
                found = r.originals()
            except _ERRORS as e:
                code = max(code, _fail(e))
                continue
            for o in found:
                listed += 1
                state = (f"{o.files:,} files, removing it frees {fmt_size(o.frees)}" if o.present
                         else "gone already")
                print(f"  {where_adopted(r, o)}  adopted {o.stamp[:8]} — {state}")
        if not listed and not code:
            print("no adopted trees left")
        return code
    code = 0
    for r in roots:
        if r.is_local:
            at = Path(remove).resolve()
        else:                                            # HOST:/PATH as listed, or its path there
            host, sep, path = str(remove).partition(":")
            at = Path(path if sep and host == r.host else remove)
            if not at.is_absolute():
                continue
        try:
            found = r.original(at)                       # this tree only: never every recorded one
        except _ERRORS as e:
            code = max(code, _fail(e))
            continue
        if found is None:
            continue
        target = where_adopted(r, found)
        print(f"Remove {target}? It frees {fmt_size(found.frees)}; what was adopted from it stays served.")
        if found.refused:
            print(f"  ! not adopted from it (refused): {', '.join(found.refused)} — removing it loses those files")
        if not yes:
            if not sys.stdin.isatty():
                eprint("pass --yes to remove it (no terminal to ask on)")
                return 1
            if input("Remove it? [y/N] ").strip().lower() not in ("y", "yes"):
                return 1
        try:
            freed = r.remove_original(at, roots_beside(r, roots))
        except _ERRORS as e:
            return _fail(e)
        print(f"removed {target} — {fmt_size(freed)} freed")
        return 0
    if code:
        return code
    eprint(f"{remove} is not an adopted tree — `mmw site adopted` lists them")
    return 1


def check_points(mset):
    """One command door for local and SSH roots, shared with the site TUI."""
    return [p for root in mset.roots for p in root.verify_points()]


# ── local instances (`mmw site local …`; the TUI's Mirror → Local instances…) ──

NO_LOCAL = "No local instances."
NO_LOCAL_UPDATE = "No local instances — add one with: mmw site local add PATH -n NETWORK"
LOCAL_REMOVE_KEEPS = "what it brought stays served"


def _local_home(root: Path | None, mset=None) -> Path:
    """The home of the local root whose list of instances this is: `--root`'s,
    else the first root on this machine. `mset`: the mirror already open (the
    TUI's)."""
    from mmw.commands.signing_key import _the_local_root
    local = _the_local_root(mset if mset is not None else _set(root), root)
    if local is None:
        raise FileNotFoundError("no root of this mirror is on this machine — run it where one is")
    return local.home


def local_instances(root: Path | None = None, *, mset=None) -> list[tuple[str, str]]:
    """(network, instance directory) for each local instance, by network."""
    from mmw.site import local
    return sorted(local.entries(_local_home(root, mset)).items())


def local_list(root: Path | None = None, *, mset=None, say=print, err=eprint) -> int:
    try:
        found = local_instances(root, mset=mset)
    except (FileNotFoundError, ValueError, LookupError) as e:
        return err(str(e)) or 1
    if not found:
        say(NO_LOCAL)
    for network, path in found:
        say(f"{network}  {path}")
    return 0


def local_add(path: Path, network: str, root: Path | None = None, *, mset=None, say=print, err=eprint) -> int:
    from mmw.site import local
    try:
        local.add(_local_home(root, mset), path, network)
    except (FileNotFoundError, ValueError, LookupError) as e:
        return err(str(e)) or 1
    say(f"added {network} from {path} — bring it in with: mmw site local update")
    return 0


def local_remove(network: str, root: Path | None = None, *, mset=None, say=print, err=eprint) -> int:
    from mmw.site import local
    try:
        local.remove(_local_home(root, mset), network)
    except (FileNotFoundError, ValueError, LookupError) as e:
        return err(str(e)) or 1
    say(f"removed {network} — {LOCAL_REMOVE_KEEPS}")
    return 0


def local_update(root: Path | None = None, *, mset=None, say=print, err=eprint) -> int:
    """Bring every local instance in. 1 when any of them failed."""
    from mmw.site import local
    try:
        results = local.update(_local_home(root, mset))
    except (FileNotFoundError, ValueError, LookupError) as e:
        return err(str(e)) or 1
    if not results:
        say(NO_LOCAL_UPDATE)
    for r in results:
        if r.error:
            err(f"{r.network}: {r.error}")
        else:
            say(f"{r.network}: " + (f"{len(r.updated)} updated" if r.updated else "unchanged"))
            for line in r.lines:
                say(line)
    return 1 if any(r.error for r in results) else 0


# ── updating mmw itself (`mmw site update`; the TUI's Settings → Update mmw…) ──

def no_far_update(src: str) -> str:
    """Nothing newer to update from: said the same by the CLI and the TUI."""
    from mmw.core import update as U
    return (f"no newer mmw next to {src} — this is mmw {U.current_version()}, and a newer one travels as "
            "mmw-VERSION-ARCH.tar beside a bundle; nothing was changed")


def far_update_failed(e: Exception, current: str) -> str:
    """An update that didn't happen, said the same by the CLI and the TUI."""
    text = str(e)
    return f"the update failed: {text}" + ("" if "still on" in text or "nothing was updated" in text
                                           else f" — still on {current}")


def far_update_offer(src: str, mset):
    """The newer mmw next to `src` (a bundle .tar, a stage folder, or the
    installer itself) for every machine of the mirror, or None.
    FileNotFoundError when `src` isn't there."""
    from mmw.site.update import far_offer
    if not _exists(Path(src)):
        raise FileNotFoundError(f"{src} doesn't exist on this machine")
    try:
        far = far_offer(src, mset)
    except OSError:
        return None
    return far if far is not None and far.offer is not None else None


def far_update_left_behind(mset) -> str | None:
    """A warning naming the mirror's roots over ssh that can't be reached now,
    or None. Updating goes on without them only if you say so: such a root
    keeps its older mmw, which this one won't use until it's updated too. A
    root merely not opened here (an unmounted folder) runs no mmw of its own."""
    from mmw.site.mset import NOT_OPENED
    gone = [(n, (mset.missing_reason or {}).get(n, "")) for n in (mset.missing if mset is not None else [])]
    gone = [(n, why) for n, why in gone if why and why != NOT_OPENED]
    if not gone:
        return None
    names = ", ".join(n for n, _why in gone)
    return ("; ".join(f"root {n} can't be reached ({why})" for n, why in gone)
            + f" — updating now leaves {names} on its older mmw, which this mmw won't use until it's updated "
            "too (the same installer, once it's back: mmw site open HOST:/PATH --install INSTALLER, or the "
            "TUI's offer)")


def install_far_update(far, log) -> None:
    """Every ssh root of the mirror, then this machine — or none, said why."""
    from mmw.site.update import apply_far_update
    apply_far_update(far, log)


def update_mmw(src: str, root: Path | None = None, yes: bool = False, *, say=print, err=eprint) -> int:
    """Update mmw here and on every ssh root of the mirror, from the installer
    next to `src` — as `mmw site apply` offers to. Nothing newer there: said,
    and nothing changes."""
    from mmw.site.mset import MirrorGone
    try:
        mset = _set(root, convert=False)
    except MirrorGone as e:
        if root is not None:
            return _fail(e)
        mset = e.rootless()                         # its hosts are named below, before anything is updated
        if mset is None and e.far:
            return _fail(e)
    except LookupError as e:                        # NoMirror among them
        if root is not None:
            return _fail(e)
        mset = None                                 # no mirror yet: only this machine
    except _ERRORS as e:                            # never just this machine when a mirror is there
        return _fail(e)
    try:
        far = far_update_offer(src, mset)
    except FileNotFoundError as e:
        return err(str(e)) or 1
    if far is None:
        say(no_far_update(src))
        return 0
    offer = far.offer
    behind = far_update_left_behind(mset)
    if behind:
        err(f"! {behind}")
    if not yes:
        if not _interactive_far():
            err(f"mmw {offer.newest} is next to {src} (you have {offer.current}) — pass --yes to update "
                "(no terminal to ask on)")
            return 1
        from mmw.commands.update import ask
        if not ask(offer):
            return 0
    try:
        install_far_update(far, say)
    except (ValueError, OSError, _ssh_error()) as e:
        err(far_update_failed(e, offer.current))
        return 1
    say(f"mmw updated to {offer.newest}")
    return 0
