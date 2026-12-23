"""The far side's sections beside Repositories: Bundles, Mirror, Serving and
Settings. Each is a mode root of `SiteApp`, re-reads whenever it is switched
to (or the mirror changes), and works with no mirror, an adopted one (no
network, no bundle ever) and one a bundle made."""
from pathlib import Path

from rich.text import Text

from textual import work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from mmw.tui.ui.markup import escape
from textual.widgets import DataTable, Static

from mmw.core.format import fmt_size
from mmw.site import ops
from mmw.site.db import error_words
from mmw.site.home import keep_words, lag_words
from mmw.tui.site.home import (ActionRun, CaSetupPage, MoveRootPage, MoveRun, PassphrasePage, ServeBundlePage,
                               TidyRun, _bundle_when, _recheck, _rechecked, _verified, _verify, and_list, where)
from mmw.tui.site.section import SiteSection
from mmw.tui.site.start import WaysIn
from mmw.tui.ui.form import Form, TextField, ToggleField
from mmw.tui.ui.widgets import Button


def arrived_bundles(mset) -> list[tuple[str, str | None, int, str]]:
    """**Blocking.** The bundles applied here, newest first: (stamp, label,
    how many repositories it brought something new of, the network it is
    from). Only what the mirror recorded as an applied bundle — an adopted
    mirror's own points are none."""
    bundles: dict[tuple[str, str], tuple[str | None, set]] = {}
    logs: dict[str, list[dict]] = {}
    roots = {r.info.name: r for r in mset.roots}
    for r in mset.roots:
        try:
            logs[r.info.name] = ops.applied_bundles(r)
        except Exception:  # noqa: BLE001 — an older mmw over ssh: it just isn't counted
            continue
        for b in logs[r.info.name]:
            bundles.setdefault((b["created"], b["network"]), (None, set()))
    for name, st in ops.set_status(mset):
        log = logs.get(name, [])
        for _t, rows in roots[name].history(st.repo):
            for p, _total, _f, mark in rows:
                at = ops.brought_by(log, p) if mark != "stub" else None
                if at is not None:
                    key = log[at]["created"], log[at]["network"]
                    label, repos = bundles[key]
                    bundles[key] = (label or p.snap_label, repos | {st.repo})
    return sorted(((stamp, label, len(repos), network) for (stamp, network), (label, repos) in bundles.items()),
                  key=lambda b: (b[0], b[3]), reverse=True)


class BundlesSection(SiteSection):
    """The bundles that arrived; apply one, serve the mirror as of one, or
    send this mirror's history on to another network."""

    TITLE = "Bundles"
    SCROLLS = False
    HELP = ("Each bundle applied here: when it was made, the network it is from, its label, and how many\n"
            "repositories it brought something new of.\n"
            "Apply (a): pick the .tar (or stage folder), review, place new hostnames, then it runs in Activity.\n"
            "As of (b): serve every repository as it was after a bundle — each stays pinned there until\n"
            "you forward it (mmw site serve-bundle). Send history (x): a bundle of this mirror's points\n"
            "for another network (mmw site bundle).")
    BINDINGS = [
        Binding("a", "apply", "Apply"),
        Binding("b", "serve_bundle", "As of"),
        Binding("x", "export", "Send history"),
    ]

    def __init__(self):
        super().__init__()
        self._states = []
        self._bundles: list[tuple[str, str | None, int, str]] = []
        self._deploy: frozenset = frozenset()     # a foreign bundle's repositories to deploy here, as chosen

    def compose_body(self) -> ComposeResult:
        yield Static("", id="bundles-banner")
        yield Static("", id="bundles-none")
        yield DataTable(cursor_type="row", zebra_stripes=True, id="bundles-arrived")

    def compose_actions(self) -> ComposeResult:
        yield Button("Apply bundle…", id="btn-bundles-apply", variant="primary", compact=True)
        yield Button("As of…", id="btn-bundles-as-of", compact=True)
        yield Button("Send history…", id="btn-bundles-send", compact=True)

    _BUTTONS = {"btn-bundles-apply": "apply", "btn-bundles-as-of": "serve_bundle", "btn-bundles-send": "export"}

    def first_load(self) -> None:
        t = self.query_one("#bundles-arrived", DataTable)
        t.add_columns("Arrived", "Network", "Label", "Repositories changed")
        self.query_one("#bundles-banner").display = False
        self.reload()

    def reload(self) -> None:
        none = self.app.mset is None
        for b in ("#btn-bundles-as-of", "#btn-bundles-send"):
            self.query_one(b).display = not none
        self.query_one("#bundles-arrived").display = not none
        if none:
            self._no_read()
            self._states, self._bundles = [], []
            self.query_one("#bundles-none", Static).update(
                escape(self.no_mirror_text()) if self.app.gone else
                "No mirror yet — applying a bundle makes one (or adopt the mirror you have in Repositories).")
            return
        self._read(self._begin_read())

    @work(thread=True, group="bundles-read", exit_on_error=False)
    def _read(self, gen: int) -> None:
        self._reread_set()
        mset = self.app.mset
        try:
            states = [st for _name, st in ops.set_status(mset)]
            bundles = arrived_bundles(mset)
        except Exception as e:  # noqa: BLE001 — an ssh root down: said on the page
            self.app.call_from_thread(self._read_failed, gen, error_words(e))
            return
        self.app.call_from_thread(self._show, gen, states, bundles)

    def _read_failed(self, gen: int, message: str) -> None:
        if self._landed(gen) is not None:       # what waited on it needs what it didn't find: dropped
            self.set_status(message, "error")

    def _show(self, gen: int, states, bundles) -> None:
        then = self._landed(gen)
        if then is None or not self.is_attached:
            return              # an older read, landing after a newer one: never shown over it
        self._states, self._bundles = states, bundles
        t = self.query_one("#bundles-arrived", DataTable)
        t.clear()
        stamps = [b[0] for b in bundles]
        for stamp, label, changed, network in bundles:
            t.add_row(_bundle_when(stamp, stamps), Text(network), label or "", str(changed), key=f"{stamp} {network}")
        rootless = self.no_roots()
        for b in ("#btn-bundles-as-of", "#btn-bundles-send"):
            self.query_one(b).display = not rootless
        said = [self.no_root_text()] if rootless else ([] if bundles else ["No bundle has arrived yet."]) + \
            self.missing_lines()
        self.query_one("#bundles-none", Static).update(escape("\n".join(said)))
        then()

    async def _first_apply(self) -> None:
        await self.app.run_action("section('repositories')")
        self.app.section("repositories").query_one("#ways-in").pick_bundle()

    def resume_bundle(self, path: str) -> None:
        self._plan(path)                           # just updated: carry on with the same bundle

    def action_export(self) -> None:
        self._when_read(self._export)

    def _export(self) -> None:
        """Write a bundle of this mirror's history for another network."""
        if self._rootless():
            return
        if self.app.mset is None or not self._states:
            self.set_status("Nothing to send yet — this mirror serves no repository.", "error")
            return
        self._export_targets()

    @work(thread=True, exclusive=True, group="site-export", exit_on_error=False)
    def _export_targets(self) -> None:
        targets: list[str] = []
        try:                                     # over ssh, a round trip: never on the screen's thread
            for root in self.app.mset.roots:
                targets += [t for t in root.export_targets() if t not in targets]
        except Exception as e:  # noqa: BLE001
            self.app.call_from_thread(self.set_status, error_words(e), "error")
            return
        self.app.call_from_thread(self._export_page, targets)

    def _export_page(self, targets: list[str]) -> None:
        from mmw.tui.site.export_flow import ExportPage, ExportRun
        page = ExportPage(self.app.mset.network, targets, [(s.repo, s.label) for s in self._states])
        self.app.push_screen(page, lambda c: c and self.app.start_job(ExportRun(c), lambda _: self.reload()))

    def action_serve_bundle(self) -> None:
        self._when_read(self._serve_bundle)

    def _serve_bundle(self) -> None:
        if self._rootless():
            return
        if not self._bundles:
            self.set_status("No bundle has arrived yet — As of serves the mirror as it was after one.", "error")
            return
        self.app.push_screen(ServeBundlePage(self._bundles), lambda stamp: stamp and self._bundle_plan(stamp))

    @work(thread=True, exclusive=True, group="site-bundle-plan", exit_on_error=False)
    def _bundle_plan(self, stamp: str) -> None:
        self.app.call_from_thread(self.set_status, "reading every repository's points…")
        try:
            steps = ops.bundle_plan(self.app.mset, stamp)
        except Exception as e:  # noqa: BLE001 — an ssh root down: said on the page
            self.app.call_from_thread(self.set_status, error_words(e), "error")
            return
        self.app.call_from_thread(self._confirm_bundle, stamp, steps)

    def _confirm_bundle(self, stamp: str, steps) -> None:
        from mmw.tui.ui.dialog import ConfirmDialog
        when = _bundle_when(stamp.split(" ")[0], [b[0] for b in self._bundles])
        if not any(s.changes for s in steps):
            self.set_status(f"Every repository already serves what it had after the {when} bundle.", "ok")
            return
        self.set_status("")
        self.app.push_screen(
            ConfirmDialog(f"Serve the mirror as of the {when} bundle?",
                          "Each suite serves its newest point from then; repositories that came later stay "
                          "as they are. Each stays pinned there until you forward it.",
                          confirm_label="Serve", confirm_variant="primary", cancel_variant="default",
                          details=escape("\n".join(s.line() for s in steps))),
            lambda ok: ok and self._switch(steps, f"As of the {when} bundle"))

    def action_apply(self) -> None:
        from mmw.tui.path_pick import PathPickPage
        from mmw.tui.site.apply_flow import recent_paths
        if self.app.mset is None or self.no_roots():
            # The first apply makes the mirror: it names its roots, in Repositories' ways in. With
            # none of this mirror's roots reachable, that starts afresh, as `mmw site apply` does.
            self.run_worker(self._first_apply(), exit_on_error=False)
            return
        recent = recent_paths()
        self.app.push_screen(
            PathPickPage("Apply a bundle", "a bundle .tar, or a stage directory",
                         recent[0] if recent else "", dirs_only=False, suffixes=(".tar",)),
            lambda path: path and self.app.offer_far_update(path, lambda: self._plan(path)))

    @work(thread=True, exclusive=True, group="site-plan", exit_on_error=False)
    def _plan(self, path: str, deploy: frozenset | None = None) -> None:
        from dataclasses import replace

        from mmw.site.apply import plan_apply, plan_set_apply
        self.app.call_from_thread(self.set_status, f"reading {path}…")
        try:
            plan = plan_apply(self.app.mset, path)
            placing = plan_set_apply(self.app.mset, path, deploy=set(deploy or ()))
        except Exception as e:  # noqa: BLE001 — not a bundle, and the like
            self.app.call_from_thread(self.set_status, error_words(e), "error")
            return
        if placing.foreign:
            if deploy is None and placing.not_here:
                self.app.call_from_thread(self._ask_deploy, path, placing)
                return
            kept = {r for repos in placing.hosts.values() for r in repos}
            plan = replace(plan, rows=[r for r in plan.rows if r.repo in kept])
        self.app.call_from_thread(self._review, plan, path, placing, deploy or frozenset())

    def _ask_deploy(self, path: str, placing) -> None:
        from mmw.tui.site.apply_flow import DeployPage
        self.set_status("")
        self.app.push_screen(DeployPage(placing.network, placing.not_here, placing.full),
                             lambda chosen: chosen is not None and self._plan(path, chosen))

    def _review(self, plan, path: str, placing=None, deploy: frozenset = frozenset()) -> None:
        from mmw.tui.site.apply_flow import ApplyReviewPage, remember
        remember(path)
        self._deploy = deploy
        here = placing.locations if placing is not None else {}
        said = placing.lines if placing is not None else ()
        if placing is not None and any(o not in here for o in placing.owner.values()):
            # A new hostname needs a root, or a root is missing: place first.
            from mmw.tui.site.place import PlacePage
            back = {repo: owner for host, owner in placing.owner.items() if owner is not None and owner not in here
                    for repo in placing.hosts.get(host, ())}         # its root isn't here: held back, whatever is ticked
            self.set_status("")
            self.app.push_screen(PlacePage(placing, path, self.app.mset),
                                 lambda c: c and self.app.push_screen(
                                     ApplyReviewPage(plan, path, said, placing.foreign, picked=c.only, back=back,
                                                     older=placing.older),
                                     lambda r: self._chosen(r, c.place)))
            return
        banner = self.query_one("#bundles-banner", Static)
        banner.update(f"▶ {escape(Path(path).name)}: {plan.network} → {plan.created} · "
                      f"{sum(1 for r in plan.rows if not r.unchanged)} repositories change")
        banner.display = True
        self.set_status("")
        self.app.push_screen(ApplyReviewPage(plan, path, said, placing is not None and placing.foreign,
                                             older=placing is not None and placing.older), self._chosen)

    def _chosen(self, choice, place=None) -> None:
        self.query_one("#bundles-banner").display = False       # its review is over: applied, or not
        if choice is None:
            return
        from dataclasses import replace
        if place is not None:
            choice = replace(choice, place=place)
        if self._deploy:
            choice = replace(choice, deploy=self._deploy)
        from mmw.tui.site.apply_flow import ApplyRun
        self.app.start_job(ApplyRun(choice), lambda _r: self.reload())


class MirrorSection(SiteSection):
    """The mirror itself: its roots (where each is, what it serves, its free
    space, or why it's missing), what each kept point takes, and the work
    on it — adopt, add a root, move, verify, tidy, check signatures."""

    TITLE = "Mirror"
    HELP = ("Each root: where it is, the hostnames it serves, its free space — or MISSING, and why.\n"
            "Under it, what the kept points take (mmw site space).\n"
            "A: adopt trees mmw didn't make (mmw site adopt); r: add a root (mmw site open);\n"
            "m: move a repository to another root (mmw site move); v: verify served files, and repair;\n"
            "o: trees adopted from; t: tidy moved repositories' old copies; g: check adopted signatures;\n"
            "i: local instances — other mmw instances this site serves (mmw site local);\n"
            "B: break lock — clear the lock a run that is gone left (mmw site verify --break-lock);\n"
            "O: another mirror this machine has opened (--root on the command line).")
    BINDINGS = [
        Binding("A", "adopt", "Adopt"),
        Binding("r", "add_root", "Add root"),
        Binding("m", "move", "Move"),
        Binding("v", "verify", "Verify"),
        Binding("o", "adopted", "Adopted trees", show=False),
        Binding("t", "tidy", "Tidy", show=False),
        Binding("g", "check_signatures", "Check signatures", show=False),
        Binding("i", "local_instances", "Local instances", show=False),
        Binding("B", "break_lock", "Break lock…", show=False),
        Binding("O", "another_mirror", "Another mirror…", show=False),
    ]
    MORE = ("adopted", "tidy", "check_signatures", "break_lock", "another_mirror")

    def __init__(self):
        super().__init__()
        self._states = []
        self._root_of: dict[str, str] = {}

    def compose_body(self) -> ComposeResult:
        yield WaysIn(apply=False)
        yield DataTable(cursor_type="row", zebra_stripes=True, id="mirror-roots")
        yield Static("", id="mirror-space", markup=False)

    def compose_actions(self) -> ComposeResult:
        yield Button("Adopt…", id="btn-mirror-adopt", variant="primary", compact=True)
        yield Button("Add root…", id="btn-mirror-add-root", compact=True)
        yield Button("Move…", id="btn-mirror-move", compact=True)
        yield Button("Verify…", id="btn-mirror-verify", compact=True)
        yield Button("Local instances…", id="btn-mirror-local", compact=True)

    _BUTTONS = {"btn-mirror-adopt": "adopt", "btn-mirror-add-root": "add_root", "btn-mirror-move": "move",
                "btn-mirror-verify": "verify", "btn-mirror-local": "local_instances"}

    def first_load(self) -> None:
        self.query_one("#mirror-roots", DataTable).add_columns("Root", "State", "Location", "Hostnames", "Free")
        self.reload()

    def reload(self) -> None:
        none = self.app.mset is None
        self.query_one(WaysIn).display = none or self.no_roots()
        self.query_one("#mirror-roots").display = not none
        self.query_one("#mirror-space").display = not none
        for b in ("#btn-mirror-add-root", "#btn-mirror-move", "#btn-mirror-verify", "#btn-mirror-local"):
            self.query_one(b).display = not none
        if none:
            self._no_read()
            return
        self._read(self._begin_read())

    @work(thread=True, group="mirror-read", exit_on_error=False)
    def _read(self, gen: int) -> None:
        """Each root on its own: one out of reach says why, the rest still show."""
        self._reread_set()
        mset = self.app.mset
        rows, space, notes = [], [], []
        for r in mset.roots:
            try:
                hosts = ", ".join(sorted(r.hostnames())) or "none yet"
            except Exception as e:  # noqa: BLE001 — an ssh root gone quiet: said in its row
                rows.append((r.info.name, f"unreachable — {error_words(e)}", r.info.location, "", ""))
                continue
            try:
                rep = r.space()
                used, free = rep.roots.get(r.info.name, (rep.used, rep.free))
                space.append(f"root {r.info.name}: {fmt_size(used)} used, {fmt_size(free)} free · "
                             f"older points hold {fmt_size(rep.history_bytes)}")
                free_text = fmt_size(free)
            except Exception as e:  # noqa: BLE001 — an older mmw over ssh: the rest still shows
                free_text = ""
                notes.append(f"{r.info.name}: space not known — {e}")
            rows.append((r.info.name, "here", r.info.location, hosts, free_text))
        for name in mset.missing:
            rows.append((name, f"MISSING — {mset.missing_hint(name, self.OPEN_HOW)}", "", "", ""))
        try:
            states = ops.set_status(mset)
        except Exception as e:  # noqa: BLE001 — said on the page
            states = []
            notes.append(str(e))
        self.app.call_from_thread(self._show, gen, rows, "\n".join(space + notes), states)

    def _show(self, gen: int, rows, space: str, states) -> None:
        then = self._landed(gen)
        if then is None or not self.is_attached:
            return
        self._states = [st for _name, st in states]
        self._root_of = {st.repo: name for name, st in states}
        t = self.query_one("#mirror-roots", DataTable)
        t.clear()
        for row in rows:
            t.add_row(*map(Text, row), key=row[0])
        self.query_one("#mirror-space", Static).update(space)
        self.query_one(WaysIn).display = self.no_roots()       # none left: open one, or adopt afresh
        then()

    def action_add_root(self) -> None:
        if self.app.mset is None:
            self.set_status("No mirror opened yet — the first apply makes its roots.", "error")
            return
        from mmw.site.ssh import parse_location
        from mmw.tui.path_pick import PathPickPage
        local = [r.info.location for r in self.app.mset.roots if parse_location(r.info.location)[0] == "local"]
        start = str(Path(local[0]).parent) if local else ""          # beside the roots, not wherever mmw ran
        self.app.push_screen(PathPickPage("Add a root", "a folder (an empty or new one becomes a new root), "
                                          "or type host:/path for one over ssh", start, remote=True, new=True),
                             lambda path: path and self.add_root_path(path))

    def add_root_path(self, path: str) -> None:
        self.set_status(f"Adding root {path}…")
        self._act_root(path)

    @work(thread=True, exclusive=True, group="site-act", exit_on_error=False)
    def _act_root(self, path: str) -> None:
        from mmw.site.ssh import RemoteMmw
        try:
            msg = ops.add_root(self.app.mset, path)
        except RemoteMmw as e:
            if e.installable:              # no mmw there, or an older one: offer to install it, then add again
                from mmw.tui.site.install_flow import offer_install
                self.app.call_from_thread(offer_install, self, path, e, lambda: self.add_root_path(path),
                                          self.set_status)
            else:
                self.app.call_from_thread(self.set_status, error_words(e), "error")
            return
        except Exception as e:  # noqa: BLE001 — another mirror's root, ssh refused: said on the page
            self.app.call_from_thread(self.set_status, error_words(e), "error")
            return
        self.app.call_from_thread(self.after, msg)

    def action_adopt(self) -> None:
        """Take over APT trees mmw didn't make (or a tree apply.py manages)."""
        if self.app.mset is None:
            self.query_one(WaysIn).adopt()                     # no mirror yet: the folder you have becomes it
            return
        self._when_read(self._adopt)                           # it offers the repositories there are

    def _adopt(self) -> None:
        from mmw.tui.site.adopt_flow import AdoptPage, AdoptRun
        every = list(self.app.mset.roots)
        roots = sorted(every, key=lambda r: not r.is_local)     # one over ssh adopts there, over ssh
        if not roots:
            self.set_status("Adopt into a mirror — open or apply one first "
                            "(or convert an apply.py tree in place: mmw site adopt PATH).", "error")
            return
        root = str(roots[0].info.location)
        # Into which repository: an APT one; PyPI and VS Code trees know theirs.
        repos = [(s.label, s.repo) for s in self._states if s.repo not in ("pypi", "vscode")]
        self.app.push_screen(AdoptPage(root, [(r.info.name, str(r.info.location)) for r in roots], repos),
                             lambda c: c and self.app.start_job(AdoptRun(c.root or root, c), lambda _: self.reload()))

    def action_adopted(self) -> None:
        if self.app.mset is None:
            self.set_status(self.no_mirror_text(), "error")
            return
        self._adopted_read(list(self.app.mset.roots))

    @work(thread=True, exclusive=True, group="site-adopted", exit_on_error=False)
    def _adopted_read(self, roots) -> None:
        try:
            rows = [(r, o) for r in roots for o in r.originals()]
        except Exception as e:  # noqa: BLE001
            self.app.call_from_thread(self.set_status, error_words(e), "error")
            return
        from mmw.tui.site.settings_flow import AdoptedPage
        self.app.call_from_thread(self.app.push_screen, AdoptedPage(rows), self._adopted_remove)

    def _adopted_remove(self, picked) -> None:
        if not picked:
            return
        from mmw.tui.ui.dialog import ConfirmDialog
        root, o = picked
        from mmw.commands.site import roots_beside, where_adopted
        every, where = roots_beside(root, self.app.mset.roots), where_adopted(root, o)
        refused = escape(f"\nNot adopted from it (refused): {', '.join(o.refused)} — removing it loses those files."
                   if o.refused else "")
        self.app.push_screen(
            ConfirmDialog(f"Remove {where}?", f"It frees {fmt_size(o.frees)}; what was adopted from it stays "
                                               f"served.{refused}", confirm_label="Remove", confirm_variant="error"),
            lambda ok: ok and self._run_action(
                f"Removing {where}", [(where, where)],
                lambda progress: (progress("phase", text=f"removing {where}"),
                                  root.remove_original(o.path, every))[1],
                lambda freed: f"removed {where} — {fmt_size(freed)} freed"))

    def action_move(self) -> None:
        """Move a repository to another root: which one, then where — once
        the list of repositories is read."""
        if self.app.mset is None:
            self.set_status(self.no_mirror_text(), "error")
            return
        self._when_read(self._move_pick)

    def _move_pick(self) -> None:
        from mmw.tui.pick import PickPage
        if self._rootless():
            return
        if len(self.app.mset.roots) < 2:
            self.set_status("This mirror has one root here — add another (r), or place a bundle's new hostnames in "
                            "another as it is applied (Bundles).", "error")
            return
        if not self._states:
            self.set_status("No repository to move yet.", "error")
            return
        # The pick is the repository as listed now: a reload while the
        # picker is open can't shift it to another.
        states, root_of = list(self._states), dict(self._root_of)
        options = [f"{s.label} ({root_of.get(s.repo, '?')})" for s in states]

        def picked(choice) -> None:
            if not choice:
                return
            if len(choice) != 1:
                self.set_status("Pick one repository to move.", "error")
                return
            # Once the picker has gone: a page pushed while it is popping can
            # mount its Select before the Select's own parts, and fail.
            self.app.call_later(self._move, states[options.index(choice[0])].repo, states, root_of)
        self.app.push_screen(PickPage("Move…", "the repository to move to another root (its root in brackets)",
                                      options), picked)

    def _move(self, repo: str, states=None, root_of=None) -> None:
        """`states`/`root_of`: the list as the picker showed it (else as read now)."""
        states = self._states if states is None else states
        root_of = self._root_of if root_of is None else root_of
        names = [r.info.name for r in self.app.mset.roots]
        place = {r.info.name: where(r.info.location) for r in self.app.mset.roots}
        state = next(s for s in states if s.repo == repo)
        current = root_of.get(repo, names[0])

        def chosen(root):
            if not root or root == current:
                return
            self.set_status(f"working out what moving {state.label} to {root} takes…")
            self._move_preview(repo, root, lambda p: confirm(root, p))

        def confirm(root, p):
            from mmw.tui.ui.dialog import ConfirmDialog
            self.set_status("")
            size, hosts = fmt_size(p.copies), and_list(p.hosts)
            if p.whole_host:
                # A hostname is served from one root: moving one of its
                # repositories means moving the host, and everything on it.
                title = f"Move the whole host {hosts} to {root} ({place[root]})?"
                message = (f"{hosts} is served from one root, so {state.label} can't move on its own: "
                           f"{and_list(p.labels)} move together. Copies {size} (every kept version of each) into "
                           f"{root}'s store first; they switch together once it's all there. {current} keeps "
                           f"serving them until nginx is recreated in both roots, then tidy (t) clears the old copy.")
            else:
                title = f"Move {state.label} to {root} ({place[root]})?"
                message = (f"Copies {size} (every kept version) into {root}'s store first. {current} keeps "
                           "serving it until nginx is recreated in both roots, then tidy (t) clears the old copy.")
            self.app.push_screen(
                ConfirmDialog(title, escape(message), confirm_label="Move", confirm_variant="primary",
                              cancel_variant="default"),
                lambda ok: ok and self.app.start_job(MoveRun(repo, current, root, p), lambda _: self.reload()))
        self.app.push_screen(MoveRootPage(state.label, current,
                                          [(r.info.name, r.info.location) for r in self.app.mset.roots]), chosen)

    @work(thread=True, exclusive=True, group="site-preview", exit_on_error=False)
    def _move_preview(self, repo: str, root: str, then) -> None:
        try:                                     # lists every kept file: never on the screen's thread
            p = ops.move_preview(self.app.mset, repo, root)
        except Exception as e:  # noqa: BLE001
            self.app.call_from_thread(self.set_status, error_words(e), "error")
            return
        self.app.call_from_thread(then, p)

    def action_local_instances(self) -> None:
        """Other mmw instances this site serves: list, add, remove, update."""
        if self.app.mset is None:
            self.set_status(self.no_mirror_text(), "error")
            return
        if self._rootless():
            return
        from mmw.tui.site.local_flow import LocalInstancesPage, pick_local_root
        pick_local_root(self, lambda root: self.app.push_screen(LocalInstancesPage(root)))

    def action_another_mirror(self) -> None:
        self.app.pick_mirror()

    def action_break_lock(self) -> None:
        if self.app.mset is None:
            self.set_status(self.no_mirror_text(), "error")
            return
        if not self._rootless():
            self.app.break_lock()

    def action_tidy(self) -> None:
        if self.app.mset is None:
            self.set_status(self.no_mirror_text(), "error")
            return
        if self._rootless():
            return
        from mmw.commands.site import TIDY_ASKS
        from mmw.tui.ui.dialog import ConfirmDialog
        self.app.push_screen(ConfirmDialog("Clear moved repositories' old copies?", TIDY_ASKS, confirm_label="Tidy",
                                           confirm_variant="warning", cancel_variant="default"),
                             lambda ok: ok and self._tidy())

    def _tidy(self) -> None:
        self.app.start_job(TidyRun([r.info.name for r in self.app.mset.roots]), lambda _: self.reload())

    def action_verify(self) -> None:
        if self.app.mset is None:
            self.set_status(self.no_mirror_text(), "error")
            return
        if self._rootless():
            return
        from mmw.tui.check_points import VerifyPickPage
        self.app.push_screen(VerifyPickPage(), self._verify_picked)

    def _verify_picked(self, choice):
        if choice == 'points':
            from mmw.commands.site import check_points
            from mmw.tui.check_points import CheckPointsPage
            self.app.push_screen(CheckPointsPage(lambda: check_points(self.app.mset)))
        elif choice == 'served':
            self._verify_served()

    def _verify_served(self) -> None:
        """Every served file present and what the site says it serves."""
        if self.app.mset is None:
            return
        roots = list(self.app.mset.roots)
        found: list[str] = []                    # filled root by root: a later root's failure keeps these

        def job(progress):
            _verify(roots, progress, found)
            return found
        self.app.start_job(
            ActionRun("Verifying", [(r.info.name, r.info.name) for r in roots], job,
                      lambda problems: _verified(problems, self.app.mset.left_out()),
                      wrong=lambda problems: bool(problems or self.app.mset.missing)),
            lambda _: self._offer_repair(roots, len(found)))

    def _offer_repair(self, roots, problems: int) -> None:
        if not problems:
            self.reload()
            return
        from mmw.tui.ui.dialog import ConfirmDialog
        self.app.push_screen(
            ConfirmDialog(f"Repair {problems} served file(s)?",
                          "Each is put back from the store, as the site says it serves it.",
                          confirm_label="Repair"),
            lambda ok: ok and self._run_action(
                "Repairing", [(r.info.name, r.info.name) for r in roots],
                lambda progress: sum(r.verify(repair=True) for r in roots),
                lambda fixed: f"repaired {fixed} file(s)"))

    def action_check_signatures(self) -> None:
        if self.app.mset is None:
            self.set_status(self.no_mirror_text(), "error")
            return
        roots = list(self.app.mset.roots)
        from mmw.tui.site.settings_flow import CheckSignaturesPage
        self.app.push_screen(CheckSignaturesPage(), lambda key: key is not None and self._run_action(
            "Checking signatures", [(r.info.name, r.info.name) for r in roots],
            lambda progress: _recheck(roots, key, progress), _rechecked,
            wrong=lambda results: any(verdict != "verified" for _l, _w, verdict in results)))


class ServingSection(SiteSection):
    """How each root serves — its hostnames, when its nginx setup last
    changed, HTTPS — and the CA, certificates, signing keys and the local
    mmw instances this site serves. The same facts as `mmw site roots`."""

    TITLE = "Serving"
    HELP = ("Each root: the hostnames it serves, when its nginx/ setup last changed (mmw can't see the\n"
            "container — recreate nginx if it hasn't been since), and its HTTPS: signed by which CA and until\n"
            "when, expiring (within 30 days) or expired — re-sign with c — or off (mmw site roots).\n"
            "c: sign certificates for every root (sets up a CA first if there is none; mmw site certs);\n"
            "w: the same, for another time than two years, also ones that are fine, or collected in a folder;\n"
            "a: load or make another CA (mmw site ca load, ca make);\n"
            "K: a root's signing keys; u: bring in the local mmw instances it serves (mmw site local update).")
    BINDINGS = [
        Binding("c", "certs", "Certificates"),
        Binding("K", "signing_keys", "Signing keys"),
        Binding("w", "certs_with", "Sign certificates with…", show=False),
        Binding("a", "another_ca", "Another CA…", show=False),
        Binding("u", "local_update", "Update local", show=False),
    ]
    MORE = ("certs_with", "another_ca", "local_update")
    _BUTTONS = {"btn-serving-certs": "certs", "btn-serving-keys": "signing_keys"}

    def compose_body(self) -> ComposeResult:
        yield Static("", id="serving-roots", markup=False)
        yield Static("", id="serving-ca", markup=False)

    def compose_actions(self) -> ComposeResult:
        yield Button("Sign certificates", id="btn-serving-certs", variant="primary", compact=True)
        yield Button("Signing keys…", id="btn-serving-keys", compact=True)

    def reload(self) -> None:
        none = self.app.mset is None
        for b in self._BUTTONS:
            self.query_one(f"#{b}").display = not none
        if none:
            self._no_read()
            self.query_one("#serving-roots", Static).update(self.no_mirror_text())
            self.query_one("#serving-ca", Static).update("")
            return
        self._read(self._begin_read())

    @work(thread=True, group="serving-read", exit_on_error=False)
    def _read(self, gen: int) -> None:
        from mmw.site.certs import show_ca
        self._reread_set()
        facts = ops.serving_facts(self.app.mset)
        try:
            ca = show_ca()
            ca_text = (f"CA: {ca[0]} · expires {ca[1]:%Y-%m-%d} · {ca[2]}" if ca else
                       "No CA yet — Sign certificates sets one up (make one, or load yours).")
        except Exception as e:  # noqa: BLE001 — a CA file gone or unreadable: said
            ca_text = f"CA: can't be read — {error_words(e)}"
        self.app.call_from_thread(self._show, gen, facts, ca_text)

    def _show(self, gen: int, facts, ca_text: str) -> None:
        if self._landed(gen) is None or not self.is_attached:
            return
        rootless = self.no_roots()
        for b in self._BUTTONS:
            self.query_one(f"#{b}").display = not rootless
        blocks = [self.NO_ROOT] if rootless else []
        for f in facts:
            lines = [f"{f.root} · {where(f.location)}"]
            if f.https:
                lines.append("  hostnames: " + (", ".join(f.hostnames) or "none yet"))
                lines.append(f"  nginx: changed {f.nginx_changed} UTC — recreate nginx if it hasn't been since"
                             if f.nginx_changed else "  nginx: none")
                lines.append(f"  https: {f.https}")
            lines += [f"  {self.app.status_words(n)}" for n in f.notes]
            blocks.append("\n".join(lines))
        blocks += self.missing_lines()
        self.query_one("#serving-roots", Static).update("\n\n".join(blocks))
        self.query_one("#serving-ca", Static).update(ca_text)

    def action_certs(self, password: bytes | None = None) -> None:
        from mmw.site.certs import show_ca
        if self.app.mset is None:
            self.set_status(self.no_mirror_text(), "error")
            return
        if self._rootless():
            return
        try:
            none = password is None and show_ca() is None
        except Exception as e:  # noqa: BLE001 — its files gone (a drive unplugged), unreadable: said, and another offered
            self.app.push_screen(CaSetupPage(f"The CA can't be read: {error_words(e)}\n\nMount or put back what is "
                                             "missing and try again — or load the CA from where it is now."),
                                 self._ca_chosen)
            return
        if none:
            # No CA yet: set one up here, rather than send the person to the CLI.
            self.app.push_screen(CaSetupPage(), self._ca_chosen)
            return
        self._sign(password)

    _how: dict = {"days": 730, "force": False, "out": ""}      # Sign certificates with…: for one signing

    def action_certs_with(self) -> None:
        """`mmw site certs --days N --force --out DIR`."""
        if self.app.mset is None:
            self.set_status(self.no_mirror_text(), "error")
            return
        if self._rootless():
            return
        from mmw.tui.ui.form import PathField
        from mmw.tui.ui.form_page import FormPage

        def chosen(v) -> None:
            if v is not None:
                self._how = {"days": v["certs-days"], "force": v["certs-force"], "out": v["certs-out"]}
                self.action_certs()
        self.app.push_screen(FormPage(
            "Sign certificates",
            [TextField("Valid for (days)", "730", id="certs-days", integer_min=1, integer_max=36500,
                       hint="How long each certificate is good for."),
             ToggleField("Re-sign good ones", False, id="certs-force",
                         hint="Off: a certificate that fits and isn't about to expire is kept."),
             PathField("Collect them in", "", id="certs-out", new=True, browse_title="Collect the certificates in",
                       hint="Optional: each root's certificate and key, and ca.crt, for a proxy such as Nginx Proxy Manager.")],
            "Sign"), chosen)

    def action_another_ca(self) -> None:
        """Load or make another CA than the one there is (`mmw site ca load`, `ca make`)."""
        from mmw.site.certs import show_ca
        if self.app.mset is None:
            self.set_status(self.no_mirror_text(), "error")
            return
        try:
            ca = show_ca()
            now = "" if ca is None else f"Now: {ca[0]}, {ca[2]}."
        except Exception as e:  # noqa: BLE001 — gone, unreadable: why another is wanted
            now = f"The CA can't be read: {error_words(e)}"
        self.app.push_screen(CaSetupPage(now and f"{now}\n\nAnother CA signs every root's certificate anew. Clients "
                                         "then have to trust its ca.crt: with a new one, all of them."), self._ca_chosen)

    def _ca_chosen(self, how: str | None) -> None:
        from mmw.tui.path_pick import PathPickPage
        if how == "make":
            self.app.push_screen(
                PathPickPage("Where the new CA goes", "a folder for ca.crt and ca.key (a new one is made) — "
                             "keep it off the mirror", new=True),
                lambda path: path and self.app.push_screen(
                    PassphrasePage("Make the new CA", "Make CA", optional=True,
                                   name=f"{self.app.mset.network} mmw CA" if self.app.mset.network else "mmw mirror CA"),
                    lambda made: made is not None and self.make_ca(path, made[0], made[1].encode() or None)))
        elif how == "load":
            self.app.push_screen(
                PathPickPage("The CA's certificate", "its .crt (or .pem)", dirs_only=False, suffixes=(".crt", ".pem")),
                lambda crt: crt and self.app.push_screen(
                    PathPickPage("The CA's key", "its .key (or .pem)", str(Path(crt).parent),
                                 dirs_only=False, suffixes=(".key", ".pem")),
                    lambda key: key and self.load_ca(crt, key, None)))

    @work(thread=True, exclusive=True, group="site-act", exit_on_error=False)
    def make_ca(self, where: str, name: str, password: bytes | None) -> None:
        from mmw.site import certs as C
        self.app.call_from_thread(self.set_status, "making the CA…")
        try:
            crt, key = C.make_ca(Path(where), name, password)
            C.load_ca(crt, key, password)
        except Exception as e:  # noqa: BLE001 — a CA already there, a folder it can't write
            self.app.call_from_thread(self.set_status, error_words(e), "error")
            return
        self.app.call_from_thread(self.set_status, f"made the CA at {where} — now signing…")
        self._sign_now(password)

    @work(thread=True, exclusive=True, group="site-act", exit_on_error=False)
    def load_ca(self, crt: str, key: str, password: bytes | None) -> None:
        from mmw.core.certs import CAKeyEncrypted
        from mmw.site import certs as C
        try:
            C.load_ca(Path(crt), Path(key), password)
        except CAKeyEncrypted:
            self.app.call_from_thread(lambda: self.app.push_screen(
                PassphrasePage("The CA key's passphrase", "Load"),
                lambda pw: self.load_ca(crt, key, pw.encode()) if pw else
                self.set_status("Not loaded — the CA's key needs its passphrase.")))
            return
        except Exception as e:  # noqa: BLE001 — not a CA, not its key
            self.app.call_from_thread(self.set_status, error_words(e), "error")
            return
        self._sign_now(password)

    def _sign_now(self, password: bytes | None) -> None:
        """From a worker that just set up the CA: sign with it."""
        self.app.call_from_thread(self._sign, password)

    @work(thread=True, exclusive=True, group="site-act", exit_on_error=False)
    def _sign(self, password: bytes | None) -> None:
        from mmw.core.certs import CAKeyEncrypted
        from mmw.site.certs import sign_set
        self.app.call_from_thread(self.set_status, "signing…")
        try:
            how, self._how = self._how, ServingSection._how
            results = sign_set(self.app.mset, password=password, days=how["days"], force=how["force"])
        except CAKeyEncrypted:
            self._how = how                             # asked for, then signed as chosen
            self.app.call_from_thread(self._ask_passphrase)
            return
        except Exception as e:  # noqa: BLE001 — no CA yet, a wrong passphrase: said on the page
            self.app.call_from_thread(self.set_status, error_words(e), "error")
            return
        signed = [r.root for r in results if r.action == "signed"]
        text = "; ".join(f"{r.root} {r.action}" for r in results)
        notes = [f"{r.root}: {n}" for r in results for n in r.notes]
        if notes:
            text += "; " + "; ".join(notes)
        if signed:
            text += f" — recreate nginx in {', '.join(signed)}"
        text = "; ".join([text, *self.app.mset.left_out()])
        kind = "ok"
        if how["out"]:
            from mmw.commands.site import collect
            try:
                text += "; " + " ".join(collect(self.app.mset, Path(how["out"])))
            except (ValueError, OSError) as e:
                text, kind = f"{text}; not collected: {error_words(e)}", "error"
        self.app.call_from_thread(self.after, text, kind)

    def _ask_passphrase(self) -> None:
        self.app.push_screen(PassphrasePage(), lambda pw: self.action_certs(pw.encode()) if pw else
                             self.set_status("Not signed — the CA's key needs its passphrase."))

    def action_signing_keys(self) -> None:
        """A root's signing keys: a site layer signs with its own root's keyring —
        which root, when there are several here."""
        if self.app.mset is None:
            self.set_status(self.no_mirror_text(), "error")
            return
        if self._rootless():
            return
        local = [r for r in self.app.mset.roots if hasattr(r, "keyring_root")]
        if len(local) < 2:
            root = self._local_root()
            if root is not None:
                self._keys_of(root)
            return
        from mmw.tui.pick import PickPage
        names = [r.info.name for r in local]

        def picked(choice) -> None:
            if choice and len(choice) == 1:
                self._keys_of(local[names.index(choice[0])])
        self.app.push_screen(PickPage("Signing keys", "whose keys: each root signs with its own", names), picked)

    def _keys_of(self, root) -> None:
        from mmw.tui.signing_keys import SigningKeysPage
        self.app.push_screen(SigningKeysPage(root.keyring_root(), root.key_users))

    def action_local_update(self) -> None:
        if self.app.mset is None:
            self.set_status(self.no_mirror_text(), "error")
            return
        if self._rootless():
            return
        from mmw.tui.site.local_flow import pick_local_root, start_local_update
        pick_local_root(self, lambda root: start_local_update(self, root))


class SettingsSection(SiteSection):
    """What the mirror keeps (and what each choice would free), how far
    behind it serves, Clean up after each apply, dated URLs — `mmw site
    settings` — and which mmw this is."""

    TITLE = "Settings"
    HELP = ("History per suite: a number of points, all, or an age like 90d. Clean up (C, in Repositories)\n"
            "applies it; with Clean after each apply on, every apply does. What each would free reads every\n"
            "kept point's files — it can take a moment on a big mirror. Lag: each suite serves its\n"
            "newest point at least that old — a test network none, production 7d. A suite's own keep and\n"
            "lag: Suite settings (e) in Repositories.\n"
            "Update mmw…: from the installer next to a bundle (mmw-VERSION-ARCH.tar) — here and on every\n"
            "ssh root, or none (mmw site update); it runs in Activity, then mmw starts again.")
    _BUTTONS = {"btn-set-save": "save", "btn-set-costs": "costs"}

    def __init__(self):
        super().__init__()
        self._roots = []
        self._keep = self._auto = self._dated = self._lag = None
        self._shown: dict | None = None             # the form's values as they were read: what differs was typed

    def compose_body(self) -> ComposeResult:
        yield Static("", id="settings-none")
        yield Vertical(id="settings-form")
        yield Static("", id="set-costs")
        yield Static("", id="settings-mmw", markup=False)

    def compose_actions(self) -> ComposeResult:
        yield Button("What each would free", id="btn-set-costs", compact=True)
        yield Button("Save", id="btn-set-save", variant="primary", compact=True)
        yield Button("Update mmw…", id="btn-set-update", compact=True)

    def on_button_pressed(self, event) -> None:
        if event.button.id == "btn-set-update":     # with no mirror too: not one of _BUTTONS
            event.stop()
            self.action_update_mmw()
            return
        super().on_button_pressed(event)

    def action_update_mmw(self) -> None:
        """`mmw site update`: pick the bundle the new mmw came with (or its installer)."""
        from mmw.tui.path_pick import PathPickPage
        from mmw.tui.site.apply_flow import recent_paths
        recent = recent_paths()
        self.app.push_screen(
            PathPickPage("Update mmw", "a bundle the new mmw came with, or its installer (mmw-VERSION-ARCH.tar)",
                         recent[0] if recent else "", dirs_only=False, suffixes=(".tar",)),
            lambda path: path and self.update_from(path))

    @work(thread=True, exclusive=True, group="site-update", exit_on_error=False)
    def update_from(self, src: str) -> None:
        from mmw.commands.site import far_update_offer
        try:
            far = far_update_offer(src, self.app.mset)
        except FileNotFoundError as e:                # the CLI's words, too
            self.app.call_from_thread(self.set_status, error_words(e), "error")
            return
        self.app.call_from_thread(self._update_offered, src, far)

    def _update_offered(self, src: str, far) -> None:
        from mmw.commands.site import no_far_update
        from mmw.tui.site.update_run import UpdateRun
        from mmw.tui.update_flow import UpdateDialog
        if far is None:
            self.set_status(no_far_update(src), "warning")
            return

        def offer() -> None:
            self.app.push_screen(UpdateDialog(far.offer), lambda yes: yes and self.app.start_job(UpdateRun(far)))
        from mmw.tui.site.update_run import warn_left_behind
        warn_left_behind(self.app, offer)

    def reload(self) -> None:
        from mmw.core.runtime import mmw_version
        self.query_one("#settings-mmw", Static).update(f"mmw {mmw_version()}")
        none = self.app.mset is None
        if none:
            self._no_read()
            self._no_form(self.no_mirror_text())
            return
        self._settings_read(self._begin_read())

    def _no_form(self, why: str, gen: int | None = None) -> None:
        """Nothing to set here: `why` in place of the form."""
        if gen is not None and (self._landed(gen) is None or not self.is_attached):
            return
        self._roots, self._shown = [], None
        for b in self._BUTTONS:
            self.query_one(f"#{b}").display = False
        self.query_one("#settings-none", Static).update(escape(why))
        self.run_worker(self.query_one("#settings-form").remove_children(), exit_on_error=False)
        self.query_one("#set-costs", Static).update("")

    @work(thread=True, group="site-settings-read", exit_on_error=False)
    def _settings_read(self, gen: int) -> None:
        self._reread_set()
        roots = list(self.app.mset.roots)
        if not roots:                                   # every root gone: nothing to read, or to save to
            self.app.call_from_thread(self._no_form, self.no_root_text(), gen)
            return
        try:
            keep, lag = roots[0].keep_setting(), roots[0].lag_setting()
            s = next((s for r in roots if (s := r.site_settings()) is not None), None)     # the first that can say
        except Exception as e:  # noqa: BLE001 — said on the page
            self.app.call_from_thread(self.set_status, error_words(e), "error")
            return
        auto, dated = (s.auto_clean, s.dated) if s is not None else (None, None)   # over ssh, an older mmw: it can't say
        self.app.call_from_thread(self._show, gen, roots, keep, auto, dated, lag)

    async def _show(self, gen: int, roots, keep, auto: bool | None, dated: bool | None, lag: str | None) -> None:
        """`auto`/`dated` None: not known here (a root over ssh whose mmw is
        older) — those stay as each root has them."""
        if self._landed(gen) is None or not self.is_attached:
            return
        self._roots, self._keep, self._auto, self._dated, self._lag = roots, keep, auto, dated, lag
        for b in self._BUTTONS:
            self.query_one(f"#{b}").display = True
        gone = self.missing_lines()
        typed = self._typed()
        said = ([*gone, "Save changes the roots here; a missing one keeps its own."] if gone else []) + \
               (["Not saved yet: what you changed here before is kept — Save it, or type the old values back."]
                if typed else [])
        self.query_one("#settings-none", Static).update(escape("\n".join(said)))
        if typed:
            return                                  # never typed over by a look at another section
        fields = [TextField("Keep", str(keep), id="set-keep",
                            hint=f"now: {keep_words(keep)} per suite — N, all, or an age like 90d"),
                  TextField("Lag", lag or "none", id="set-lag",
                            hint=f"now: {lag_words(lag)} — each suite serves its newest point at "
                                 "least this old (7d), or none")]
        if auto is not None:
            fields += [ToggleField("Clean after each apply", auto, id="set-auto",
                                   hint="Off: nothing is deleted until you Clean up (C)"),
                       ToggleField("Dated URLs", dated, id="set-dated",
                                   hint="Every kept point at HOST/PATH/@YYYY-MM-DD/")]
        box = self.query_one("#settings-form")
        await box.remove_children()
        await box.mount(Form(*fields))
        self._shown = {"set-keep": str(keep), "set-lag": lag or "none",
                       **({"set-auto": auto, "set-dated": dated} if auto is not None else {})}
        self.query_one("#set-costs", Static).update(
            "" if auto is not None else
            f"Clean up after each apply and dated URLs: the mmw on {roots[0].info.name}'s host is older and can't "
            "say — update it, or set them there (mmw site settings).")

    def _typed(self) -> bool:
        """Whether the form holds changes nobody saved."""
        forms = self.query(Form)
        return bool(forms) and self._shown is not None and forms.first().values() != self._shown

    def action_costs(self) -> None:
        if not self._roots:
            return
        self.query_one("#set-costs", Static).update("working out what each choice would free…")
        self._costs()

    @work(thread=True, exclusive=True, group="site-costs", exit_on_error=False)
    def _costs(self) -> None:
        lines = []
        for r in self._roots:
            try:
                costs = r.keep_costs()
            except Exception as e:  # noqa: BLE001 — said on the page
                lines.append(f"{r.info.name}: {e}")
                continue
            lines.append(f"{r.info.name}: Clean up would free, keeping — " + ", ".join(
                f"{keep_words(k)}: {fmt_size(v)}" for k, v in costs.items()))
        self.app.call_from_thread(self._show_costs, "\n".join(lines))

    def _show_costs(self, text: str) -> None:
        if self.is_attached:
            self.query_one("#set-costs", Static).update(escape(text))

    def action_save(self) -> None:
        from mmw.site.home import parse_lag
        from mmw.tui.site.settings_flow import parse_keep_text
        forms = self.query(Form)
        if not self._roots or not forms:
            return
        values = forms.first().values()
        try:
            keep = parse_keep_text(values["set-keep"])
            lag = parse_lag(values["set-lag"])
        except ValueError as e:
            self.set_status(str(e), "error")
            return
        # Only what changed goes to the roots: one left alone keeps its own.
        changed = {}
        if keep != self._keep:
            changed["keep"] = keep
        if lag != self._lag:
            changed["lag"] = lag or "none"
        if self._auto is not None and bool(values["set-auto"]) != self._auto:
            changed["auto_clean"] = bool(values["set-auto"])
        if self._dated is not None and bool(values["set-dated"]) != self._dated:
            changed["dated"] = bool(values["set-dated"])
        if not changed:
            self.set_status("Nothing changed.")
            return
        self._settings_save(self._roots, changed)

    @work(thread=True, exclusive=True, group="site-settings", exit_on_error=False)
    def _settings_save(self, roots, c: dict) -> None:
        try:
            for r in roots:
                r.set_options(keep=c.get("keep"), auto_clean=c.get("auto_clean"), dated=c.get("dated"),
                              lag=c.get("lag"))
            self._shown = None                      # saved: the form is read anew
        except Exception as e:  # noqa: BLE001
            self.app.call_from_thread(self.after, error_words(e), "error")
            return
        from mmw.site.home import parse_lag
        said = ([f"keeps {keep_words(c['keep'])} per suite"] if "keep" in c else []) + \
               ([f"serves {lag_words(parse_lag(c['lag']))}"] if "lag" in c else []) + \
               ([f"cleans {'after each apply' if c['auto_clean'] else 'only when asked'}"]
                if "auto_clean" in c else []) + \
               ([f"dated URLs {'on' if c['dated'] else 'off'}"] if "dated" in c else [])
        self.app.call_from_thread(self.after, " · ".join(said))
