"""`SiteApp` — mmw's TUI on the far side, for one mirror (a set of roots).

The same frame as `mmw manage` (`SectionedApp`): Repositories, Bundles,
Mirror, Serving, Activity and Settings in a sidebar. With no mirror yet,
Repositories offers the ways in."""
import re

from textual.binding import Binding

from mmw.tui.navigation import SITE_SECTIONS
from mmw.tui.site.activity import ActivitySection
from mmw.tui.site.home import SiteHomePage
from mmw.tui.site.sections import BundlesSection, MirrorSection, ServingSection, SettingsSection
from mmw.tui.ui.sectioned import SectionedApp


# Commands named in refusals and notes the CLI and the TUI share, as the TUI does them.
_HERE = [(re.compile(pattern), here) for pattern, here in (
    (r"mount it, then: mmw site open PATH", "mount it, then open it in Mirror (r)"),
    (r"\(mmw site move\)", "(Move, in Mirror)"),
    (r"--all sends (everything|it) again", r"Send: Everything again sends \1 again"),
    (r"re-signing needs a key — --resign KEY", "re-signing needs a key — choose it under Key"),
    (r"Choose --resign KEY \((.*?)\) or --unsigned \(", r"Choose re-sign under Signing (\1) or unsigned ("),
    (r"pass --key FILE", "give a key file"),
    (r"`?mmw site forward (?:'[^']*'|--all|\S+)`?", "Forward (f, in Repositories)"),
    (r"`?mmw site forward`?", "Forward (f, in Repositories)"),
    (r"`?mmw site combine '[^']*'(?: [^ ;,()]+)*? (serves both|keeps it too|starts it)",
     r"Combine… (Repositories › More…) \1"),
    (r"`?mmw site combine '[^']*'(?: --track \S+)? --again`?", "Combine… › Reapply (Repositories › More…)"),
    (r"`?mmw site merge '[^']*' '[^']*'`?", "Merge into… (Repositories › More…)"),
    (r"`?mmw site merge \S+ \S+`?(?! --abandon)(?=[ ,;.)]|$)", "Merge into… (Repositories › More…)"),
    (r"`?mmw site tidy`?", "Tidy (Mirror › More…)"),
    (r"`?mmw site verify --repair`?", "Verify… (in Mirror)"),
    (r"`?mmw site verify --points`?", "Verify… › Check points (in Mirror)"),
    (r"`?mmw site check-signatures`?", "Check signatures (Mirror › More…)"),
    (r"`?mmw site certs`?", "Sign certificates (in Serving)"),
    (r"`?mmw site signing-key import (?:NAME|\S+) (?:--file )?(?:FILE|KEY)`?", "Import… (Signing keys, in Serving)"),
    (r"`?mmw site signing-key generate (\S+?)`?(?=[)\s]|$)", r"Generate \1 (Signing keys, in Serving)"),
)]


class SiteApp(SectionedApp):
    SECTIONS = SITE_SECTIONS
    MODES = {
        "repositories": SiteHomePage,
        "bundles": BundlesSection,
        "mirror": MirrorSection,
        "serving": ServingSection,
        "activity": ActivitySection,
        "settings": SettingsSection,
    }
    BUSY_NOTE = "a far-side job is running — update once it's done"
    BINDINGS = [Binding("s", "section('settings')", "Settings", show=False)]   # as it always opened them

    def __init__(self, mset, problem="", *, gone: bool = False, choose: bool = False):
        """`gone`: the mirror opened here before isn't there now (`problem`: why).
        `choose`: this machine has opened several — start by asking which."""
        self._choose = choose
        self.open_problem, self.gone = problem, gone and mset is None
        super().__init__()
        import threading
        self.mset = mset
        self._reads = threading.Lock()
        self._read_began = self._read_kept = 0     # reopen()s begun, and the newest whose set was kept
        self._titles()

    def _titles(self) -> None:
        m = self.mset
        from mmw.site.mset import network_name
        # With no root reachable its network isn't known: not "no network yet".
        self.title = f"mmw · {network_name(m.network)} (far side)" if m and m.roots else "mmw (far side)"
        if m is None:
            self.sub_title = self.open_problem or "no mirror opened yet"
        else:
            here = ", ".join(r.info.name for r in m.roots)
            gone = [f"{n} ({m.missing_reason.get(n, 'missing')})" for n in m.missing]
            self.sub_title = (f"roots {here}" if here else "no root reachable") + \
                (f" · missing {', '.join(gone)}" if gone else "")

    def reopen(self) -> None:
        """Read the set again: an apply or a move can add roots and hostnames.
        With none open yet, the one this machine has now, if any (a first
        adopt or apply made it)."""
        from mmw.site.mset import open_set, reread
        # Sections re-read at once, on their own threads: one begun earlier
        # (before a root went away) may end later. Only the newest begun is kept.
        with self._reads:
            self._read_began += 1
            mine, before = self._read_began, self.mset
        if before is not None:
            got = reread(before)                    # every root gone: the same mirror, each root missing
            if not got.roots:
                try:
                    got = open_set()                # started afresh meanwhile: the mirror made since
                except (LookupError, ValueError):
                    pass
        else:
            try:
                got = open_set()
            except (LookupError, ValueError):
                return                              # still none (or more than one: open one by name)
        with self._reads:
            if mine < self._read_kept:
                return
            self._read_kept, self.mset, self.gone = mine, got, False
        self._titles()

    def mirror_changed(self) -> None:
        """A mirror was opened, adopted or made: every section shows it."""
        self.reopen()
        self._titles()
        for mode in self.MODES:
            root = self.section(mode)
            if root is not None and root.is_mounted:
                root.reload()

    def start_job(self, view, on_done=None) -> bool:
        """Run `view` (a `RunView`) in Activity, and switch there. One job at a
        time — the site lock allows one writer anyway: a second is refused,
        said, and the first goes on untouched. `on_done(view.close_value())`
        is called once, when it ends."""
        current = self.jobs.get("activity")
        if current is not None and not getattr(current, "finished", True):
            self.notify("A far-side job is running — see Activity.", severity="warning")
            return False
        self.register_job("activity", view)        # now, not once mounted: a second start is refused at once

        async def go() -> None:
            try:
                await self.switch_mode("activity")
                await self.section("activity").show(view, on_done)
            except Exception as e:  # noqa: BLE001 — it never started: nothing may stay running
                view.running = False                # its on_mount may have run: not running, said so at once
                self.unregister_job("activity", view)
                activity = self.section("activity")
                if activity is not None and activity.is_mounted:
                    await activity.start_failed(view, str(e))
                else:
                    self.notify(f"{view.heading()} didn't start: {e}", severity="error")
        self.run_worker(go(), group="start-job", exit_on_error=False)
        return True

    def section(self, mode: str):
        """The section's own page (its mode's root), once it has been built."""
        stack = self._screen_stacks.get(mode) or []
        return stack[0] if stack and hasattr(stack[0], "reload") else None

    async def action_section(self, mode: str) -> None:
        """Switching to a section shows it as it is now: it re-reads."""
        seen = self.section(mode) is not None
        await super().action_section(mode)
        root = self.section(mode)
        if seen and root is not None:
            root.reload()

    def status_words(self, message: str) -> str:
        """A refusal as the TUI says it: an unfinished merge is finished or
        abandoned with M on its repository's card, not a command."""
        import re

        from mmw.site.lock import MERGE_PENDING
        home = self.section("repositories")

        def label(ref):
            return next((s.label for s in getattr(home, "_states", []) if ref in (s.repo, s.label)), ref)
        message = message.replace("mmw site verify --break-lock", "Break lock… (Mirror › More…)")
        found = MERGE_PENDING.search(message)
        if found is not None:
            message = (message[:found.start()] + f"finish the interrupted merge first: press M on "
                       f"{label(found.group(2))} to finish or abandon it" + message[found.end():])
        message = re.sub(r"\(mmw site merge \S+ (\S+) --abandon(: [^)]*)?\)",
                         lambda m: f"(M on {label(m.group(1))}, then Abandon{m.group(2) or ''})", message)
        for pattern, here in _HERE:
            message = pattern.sub(here, message)
        return message

    # ── a lock a dead run left ──────────────────────────────────────────────

    def refused(self, message: str) -> None:
        """A page or a job said why something didn't go: when that is a lock
        whose run isn't known to be working, Break lock is offered there and then."""
        if "mmw site verify --break-lock" in message and self.mset is not None:
            self.run_worker(lambda: self._read_locks(False), thread=True, group="site-locks", exclusive=True,
                            exit_on_error=False)

    def break_lock(self) -> None:
        """Break lock…, asked for: what holds the mirror, and clear it (`mmw site verify --break-lock`)."""
        self.run_worker(lambda: self._read_locks(True), thread=True, group="site-locks", exclusive=True,
                        exit_on_error=False)

    def _read_locks(self, asked: bool) -> None:
        """**Blocking**: who holds each root's lock."""
        from mmw.site.db import error_words
        held, failed = [], []
        for r in self.mset.roots:
            try:
                found = r.lock_holder()
            except Exception as e:  # noqa: BLE001 — a host out of reach: said, the others still asked
                failed.append(f"{r.info.name}: {error_words(e)}")
                continue
            if found is not None:
                held.append((r.info.name, *found))
        self.call_from_thread(self._ask_break_lock, held, failed, asked)

    def _ask_break_lock(self, held, failed, asked: bool) -> None:
        from mmw.site.lock import ALIVE, ELSEWHERE, GONE
        from mmw.tui.ui.markup import escape
        from mmw.tui.ui.dialog import ConfirmDialog
        # A run still working is only ever broken by hand, never offered.
        loose = [h for h in held if h[2] != ALIVE] or (held if asked else [])
        if not loose:
            if asked:
                self.notify("; ".join(["No run holds this mirror's lock.", *failed]))
            return
        if isinstance(self.screen, ConfirmDialog):
            return                              # it is being asked, or something else is
        unsure = "whether it still runs can't be told"
        said = {ALIVE: "still running", GONE: "that run is gone",
                ELSEWHERE: "on another machine — can't be told from here"}
        lines = [f"{name}: {who} — {said.get(kind, unsure)}" for name, who, kind in loose]
        names = {name for name, _who, _kind in loose}
        self.push_screen(
            ConfirmDialog("Break the site lock?", escape("\n".join([*lines, *failed])) + "\n\nOnly if that run is gone — "
                          "one still working would be cut under. Then do what was refused again.",
                          confirm_label="Break lock", confirm_variant="error", cancel_variant="default"),
            lambda ok: ok and self.run_worker(lambda: self._break_locks(names), thread=True, group="site-locks",
                                              exit_on_error=False))

    def _break_locks(self, names: set[str]) -> None:
        from mmw.commands.site import break_locks
        from mmw.site.db import error_words
        try:
            done = break_locks(self.mset, names)
        except Exception as e:  # noqa: BLE001 — said
            self.call_from_thread(self.notify, error_words(e), severity="error")
            return
        self.call_from_thread(self.notify, "; ".join(done) or "the lock was gone already")
        self.call_from_thread(self._reload_shown)

    def _reload_shown(self) -> None:
        root = self.section(self.current_mode)
        if root is not None and root.is_mounted:
            root.reload()

    def root_of(self, repo: str):
        """The root holding `repo` (its interface: local now, ssh too)."""
        return self.mset.root_for_repo(repo)[0]

    async def on_mount(self) -> None:
        import os
        from mmw.tui.update_flow import RESUME_BUNDLE
        await self.switch_mode("repositories")
        self._start_update_offers(None)            # the far side never asks a network; the toast only
        resume = os.environ.pop(RESUME_BUNDLE, None)
        if resume:
            self.call_later(self.resume_bundle, resume)
        elif self._choose:
            self.pick_mirror()

    # ── which mirror ────────────────────────────────────────────────────────

    def pick_mirror(self) -> None:
        """Another mirror…: every mirror this machine has opened (what --root says on the command line)."""
        if self.running_jobs():
            self.notify("A far-side job is running — another mirror once it's done.", severity="warning")
            return
        self.run_worker(self._read_mirrors, thread=True, group="site-mirrors", exclusive=True, exit_on_error=False)

    def _read_mirrors(self) -> None:
        """**Blocking.**"""
        from mmw.site.db import error_words
        from mmw.site.mset import mirrors_here
        try:
            found = mirrors_here()
        except Exception as e:  # noqa: BLE001 — said
            self.call_from_thread(self.notify, error_words(e), severity="error")
            return
        self.call_from_thread(self._ask_mirror, found)

    def _ask_mirror(self, found) -> None:
        from mmw.site.mset import network_name
        from mmw.tui.path_pick import PathPickPage
        from mmw.tui.ui.dialog import MoreMenu
        now = self.mset.set_id if self.mset is not None else None
        entries = [(sid, f"{network_name(network)}{' (open)' if sid == now else ''}", ", ".join(where), sid != now)
                   for sid, network, where in found]

        def picked(which: "str | None") -> None:
            if which == "elsewhere":
                self.push_screen(PathPickPage("Open a mirror", "a root: a folder mmw serves from, "
                                              "or type host:/path for one over ssh", remote=True),
                                 lambda path: path and self.open_mirror(path))
            elif which:
                self.open_mirror(next(where for sid, _n, where in found if sid == which)[0])
        self.push_screen(MoreMenu("Mirrors", [*entries, ("elsewhere", "One not listed: pick its folder…", "", True)],
                                  heading="Which mirror?"), picked)

    def open_mirror(self, location: str) -> None:
        self.run_worker(lambda: self._open_mirror(location), thread=True, group="site-mirrors", exclusive=True,
                        exit_on_error=False)

    def _open_mirror(self, location: str) -> None:
        """**Blocking.** The mirror a root belongs to, as `mmw site … --root` opens it."""
        from mmw.site import recents
        from mmw.site.db import error_words
        from mmw.site.mset import open_set, root_at
        try:
            found = root_at(location)
            if found is None:
                raise LookupError(f"no mirror at {location}")
            recents.remember(location)
            mset = open_set(set_id=found.info.set_id)
        except Exception as e:  # noqa: BLE001 — a host out of reach, no mirror there: said, the one open stays
            self.call_from_thread(self.notify, error_words(e), severity="error", timeout=15)
            return
        self.call_from_thread(self._opened_mirror, mset)

    def _opened_mirror(self, mset) -> None:
        from mmw.site.mset import network_name
        with self._reads:                               # a read of the old one still in flight is never kept
            self._read_began += 1
            self._read_kept, self.mset, self.gone = self._read_began, mset, False
        self.mirror_changed()
        self.notify(f"Now showing the mirror of {network_name(mset.network)}.")

    async def resume_bundle(self, path: str) -> None:
        """Just updated mmw: carry on applying the same bundle — the first
        apply in Repositories' ways in, or in Bundles."""
        if self.mset is None:
            self.screen.resume_bundle(path)
            return
        await self.switch_mode("bundles")
        self.section("bundles").resume_bundle(path)
