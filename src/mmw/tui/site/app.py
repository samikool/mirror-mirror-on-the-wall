"""`SiteApp` — mmw's TUI on the far side, for one mirror (a set of roots).

The same frame as `mmw manage` (`SectionedApp`): Repositories, Bundles,
Mirror, Serving, Activity and Settings in a sidebar. With no mirror yet,
Repositories offers the ways in."""

from textual.binding import Binding

from mmw.tui.navigation import SITE_SECTIONS
from mmw.tui.site.activity import ActivitySection
from mmw.tui.site.home import SiteHomePage
from mmw.tui.site.sections import BundlesSection, MirrorSection, ServingSection, SettingsSection
from mmw.tui.ui.sectioned import SectionedApp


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

    def __init__(self, mset, problem=""):
        self.open_problem = problem
        super().__init__()
        import threading
        self.mset = mset
        self._reads = threading.Lock()
        self._read_began = self._read_kept = 0     # reopen()s begun, and the newest whose set was kept
        self._titles()

    def _titles(self) -> None:
        m = self.mset
        from mmw.site.mset import network_name
        self.title = f"mmw · {network_name(m.network)} (far side)" if m else "mmw (far side)"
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
            self._read_kept, self.mset = mine, got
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
        found = MERGE_PENDING.search(message)
        if found is not None:
            message = (message[:found.start()] + f"finish the interrupted merge first: press M on "
                       f"{label(found.group(2))} to finish or abandon it" + message[found.end():])
        message = re.sub(r"\(mmw site merge \S+ (\S+) --abandon(: [^)]*)?\)",
                         lambda m: f"(M on {label(m.group(1))}, then Abandon{m.group(2) or ''})", message)
        return message.replace("(mmw site move)", "(Move, in Mirror)")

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

    async def resume_bundle(self, path: str) -> None:
        """Just updated mmw: carry on applying the same bundle — the first
        apply in Repositories' ways in, or in Bundles."""
        if self.mset is None:
            self.screen.resume_bundle(path)
            return
        await self.switch_mode("bundles")
        self.section("bundles").resume_bundle(path)
