"""Repositories: every repository the site serves, and the selected one's
history beside it (approved layouts A and B)."""
import asyncio
from pathlib import Path
import time

from rich.text import Text
from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal
from textual.widgets import DataTable, Input, Static

from mmw.core.format import fmt_size
from mmw.site import ops
from mmw.tui.ui.list_detail import ListDetail
from mmw.tui.site.run_view import RunView, as_here
from mmw.tui.ui.markup import escape as _esc
from mmw.tui.site.section import SiteSection
from mmw.tui.ui.page import Page
from mmw.tui.ui.widgets import Button


def and_list(items: list[str]) -> str:
    """a · a and b · a, b and c (none: "")"""
    items = list(items)
    if not items:
        return ""
    return items[0] if len(items) == 1 else f"{', '.join(items[:-1])} and {items[-1]}"


def where(location: str) -> str:
    """Where a root is, as a person needs it: a root over ssh says which
    machine it's on; a local one, its path."""
    from mmw.site.ssh import parse_location
    kind, host, path = parse_location(location)
    return f"on {host} · {path}" if kind == "ssh" else location


def _bundle_when(stamp: str, stamps: list[str]) -> str:
    """A bundle as a person tells it apart: its day, the year when not this
    one, and the time when another bundle shares the day."""
    try:
        t = time.strptime(stamp, "%Y%m%dT%H%M%SZ")
    except ValueError:
        return stamp
    fmt = "%d %b" + ("" if t.tm_year == time.gmtime().tm_year else " %Y")
    if sum(s[:8] == stamp[:8] for s in stamps) > 1:
        fmt += " %H:%M"
    return time.strftime(fmt, t)


def _date(stamp: str) -> str:
    """20261024T101500Z → 24 Oct (with its year when not this one: an
    upstream Release can be years old)"""
    from mmw.site.versionref import short_day
    return short_day(stamp)


class SiteHomePage(SiteSection):
    TITLE = "Repositories"
    SCROLLS = False
    HELP = ("Every repository this site serves. Its history is on the right, by suite: every\n"
            "point kept here (one upstream Release, by its date), the one served marked ▶,\n"
            "and what it changed since the one before (+new ~upgraded −removed). Under it,\n"
            "the selected point's sources.list line for its dated URL.\n"
            "Serving a point pins its suite there — bundles then store newer ones without\n"
            "serving them, until you forward it.\n"
            "k: local .debs this site adds to the repository, and how it is then signed —\n"
            "for PyPI, its wheels and sdists; P: a PyPI mirror made from a folder of wheels\n"
            "and sdists, when there is none (mmw site packages add);\n"
            "s: Settings — what the mirror keeps (and what each choice frees) and its lag;\n"
            "e: a suite's own keep and lag. Signing keys and local instances are in Serving;\n"
            "adopted trees, their signatures and verify (and repair) are in Mirror.\n"
            "w (Changes): the packages a point changed since the one before it (mmw site diff).\n"
            "W (Compare with…): the same, between any two points of a suite.\n"
            "D: serve the whole repository, every suite, as it was on a date (mmw site serve REPO DATE);\n"
            "F: every held or pinned repository to its newest (mmw site forward --all).\n"
            "j (Combine…): what several networks send of a suite, of PyPI or of VS Code, served together\n"
            "and kept so with every bundle; B: keep one package out of it (mmw site combine).\n"
            "l (Label…): name a point — Clean up keeps it, and serve can name it (mmw site label);\n"
            "names given on the connected side arrive with bundles and win.\n"
            "/ (Find package): the points where a package's version changed, each with the\n"
            "version it arrived at (mmw site history REPO --package NAME); esc clears it.")
    BINDINGS = [
        # Short, so the footer fits 80 columns; the buttons say the rest.
        Binding("enter", "serve", "Serve", show=False),
        Binding("f", "forward", "Forward"),
        Binding("h", "hold", "Hold"),
        Binding("d", "delete", "Delete"),
        Binding("C", "clean_up", "Clean up", show=False),
        Binding("k", "packages", "Packages", show=False),
        Binding("j", "combine", "Combine…", show=False),
        Binding("B", "block", "Block a package…", show=False),
        Binding("M", "merge_into", "Merge into…", show=False),
        Binding("e", "suite_settings", "Suite settings", show=False),
        Binding("w", "changes", "Changes", show=False),      # the pane's Changes button
        Binding("slash", "find", "Find package", show=False),
        Binding("l", "label", "Label…", show=False),
        Binding("ctrl+r", "refresh", "Refresh", show=False),
        Binding("P", "pypi_from_folder", "New PyPI mirror from a folder…", show=False),
        Binding("D", "serve_date", "Serve as of a date…", show=False),
        Binding("F", "forward_all", "Forward every held one", show=False),
        Binding("W", "compare", "Compare with…", show=False),
    ]
    MORE = ("serve_date", "forward_all", "clean_up", "combine", "block", "merge_into", "packages", "suite_settings",
            "label", "compare", "find", "refresh", "pypi_from_folder")

    def __init__(self):
        super().__init__()
        self._states = []
        self._locks: dict[str, str] = {}                           # root → the lock line shown with Break lock
        self._root_of: dict[str, str] = {}
        self._kept: dict[str, tuple[int, int]] = {}
        self._several = False
        self._last_apply: tuple[str, str] | None = None           # the mirror's: (stamp, kind), any root
        self._said = 0                                             # messages shown so far (see _loaded)
        self._history = []
        self._history_repo = None
        self._point_rows: dict[int, dict] = {}      # point id → root.point_rows: changes, covers, dated
        self._visible: list[int] = []               # per history table row: its index in self._history
        self._found: dict[int, str | None] | None = None    # a find's points → the version each arrived at
        self._found_name = ""

    # A point's verbs sit under its table (the pane); the mirror's own are
    # in their sections (Bundles, Mirror, Serving, Settings).
    _BUTTONS = {"btn-site-serve": "serve", "btn-site-forward": "forward", "btn-site-hold": "hold",
                "btn-site-delete": "delete"}

    def check_action(self, action: str, parameters) -> bool | None:
        if action == "back" and self.is_mounted:
            box = self.query_one("#site-find", Input)
            if box.value or self.focused is box:
                return True      # Esc clears the find box (q still quits)
        return super().check_action(action, parameters)

    def action_back(self) -> None:
        box = self.query_one("#site-find", Input)
        if box.value or self.focused is box:
            box.value = ""
            self.query_one("#site-history", DataTable).focus()
            if self._found is not None:
                self._found, self._found_name = None, ""
                self.set_status("")
                self._render_history()
            return
        super().action_back()

    # ── find a package ───────────────────────────────────────────────────────

    def action_find(self) -> None:
        self.query_one("#site-find", Input).focus()

    @on(Input.Submitted, "#site-find")
    def _find_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        self.query_one("#site-history", DataTable).focus()
        self._find(event.value.strip())

    def _find(self, name: str) -> None:
        repo = self.selected_repo()
        if not name or repo is None:
            self._found, self._found_name = None, ""
            self._render_history()
            return
        self.set_status(f"Finding {name}…")
        self._find_package(repo, name)

    @work(thread=True, exclusive=True, group="site-find", exit_on_error=False)
    def _find_package(self, repo: str, name: str) -> None:
        try:                                     # over ssh, a round trip: never on the screen's thread
            events = self.app.root_of(repo).package_history(repo, name)
        except Exception as e:  # noqa: BLE001 — not there, or an older mmw: said on the page
            self.app.call_from_thread(self._found_loaded, repo, name, None, str(e))
            return
        self.app.call_from_thread(self._found_loaded, repo, name, events, None)

    def _found_loaded(self, repo: str, name: str, events, error: str | None) -> None:
        if not self.is_attached or repo != self.selected_repo():
            return
        if error is not None:
            self._found, self._found_name = None, ""
            self.set_status(error, "error")
        else:
            self._found, self._found_name = {e.point: e.version for e in events}, name
            self.set_status(f"{name}: {len(events)} point(s) where it changed — esc shows every point.")
        self._render_history()

    def compose_body(self) -> ComposeResult:
        from mmw.tui.site.start import WaysIn
        yield WaysIn()
        with Horizontal(id="site-lock-row"):
            yield Static("", id="site-lock")
            yield Button("Break lock", id="btn-site-break-lock", variant="warning", compact=True)
        yield ListDetail(
            DataTable(cursor_type="row", zebra_stripes=True, id="site-repos"),
            _HistoryPane(), id="site-split")

    def set_status(self, message: str, kind: str = "info") -> None:
        self._said += 1
        super().set_status(message, kind)

    def after(self, done: str, kind: str = "ok") -> None:
        self._load(done, kind)                   # said once the list is back

    def first_load(self) -> None:
        self.query_one("#site-lock-row").display = False
        t = self.query_one("#site-repos", DataTable)
        t.show_header = False
        t.add_column("Repository")
        self._history_columns(covers=False)
        self._show_ways_in()
        self.action_refresh()

    def _show_ways_in(self) -> None:
        """No mirror yet: the ways in, in place of the list."""
        # With no mirror, or none of its roots reachable (start afresh, as the CLI would).
        none = self.app.mset is None or self.no_roots()
        self.query_one("#ways-in").display = none
        self.query_one("#site-split").display = not none
        if not none:
            self.query_one("#site-repos", DataTable).focus()

    def reload(self) -> None:
        """Shown again, or the mirror changed."""
        self._show_ways_in()
        self.action_refresh()

    def resume_bundle(self, path: str) -> None:
        """Just updated mmw: carry on with the same bundle — the first apply
        here (no mirror yet), else in Bundles."""
        if self.app.mset is None:
            self.query_one("#ways-in").resume_bundle(path)
        else:
            self.run_worker(self.app.resume_bundle(path), exit_on_error=False)

    # ── loading ──────────────────────────────────────────────────────────────

    def action_refresh(self) -> None:
        self._load()

    def _load(self, done: str | None = None, kind: str = "ok") -> None:
        """Reload; `done` is an action's message, said once the list is back
        (a reload landing after it would otherwise talk over it)."""
        self._read(self._begin_read(), done, kind)

    @work(thread=True, exclusive=True, group="site-load", exit_on_error=False)
    def _read(self, gen: int, done: str | None, kind: str) -> None:
        """**Blocking.** Several can be in flight (a job's end and a switch
        back each start one); only the newest begun is shown (`_landed`)."""
        said = self._said                        # a message after this one outranks the load's summary
        if self.app.mset is None:
            self.app.reopen()                    # one another terminal made since
            if self.app.mset is not None:
                self.app.call_from_thread(self.app.mirror_changed)
                return
            self.app.call_from_thread(self._loaded, gen, [], {}, self.app.open_problem or "no mirror opened yet")
            return
        try:
            self.app.reopen()
            roots_by = {r.info.name: r for r in self.app.mset.roots}
            rows = ops.set_status(self.app.mset)
            # Built here, kept on the page only by _loaded: a load that fails
            # part-way leaves the last good one in place.
            states, newest, root_of, kept = [], {}, {}, {}
            last = None                          # the mirror's last apply, whichever root it landed in
            for r in self.app.mset.roots:
                try:
                    d = r.details()
                except Exception:  # noqa: BLE001 — an older mmw over ssh: it just isn't counted
                    continue
                if d.get("last_apply") and (last is None or d["last_apply"] > last[0]):
                    last = (d["last_apply"], d.get("last_apply_kind") or "")
            for name, st in rows:
                states.append(st)
                root_of[st.repo] = name
                history = roots_by[name].history(st.repo)
                newest[st.repo] = _summary(history)
                points = [(p, total) for _t, rows in history for p, total, _f, mark in rows if mark != "stub"]
                # For the card: how many points are kept here, and the biggest.
                kept[st.repo] = (len(points), max((total for _p, total in points), default=0))
            from mmw.commands.site import conversion_notices, merge_notes
            # What became of a merge nobody finished: said here as status says it, so forgotten — first, so
            # the one-time notices don't say it twice.
            locks: dict[str, str] = {}
            notices = [f"{name}: {text}" for name, found in merge_notes(self.app.mset, locks).items()
                       for _repo, text in found]
            notices += conversion_notices(self.app.mset)
            for r in self.app.mset.roots:         # one over ssh is asked once something is refused
                held = r.lock_holder() if r.is_local and r.info.name not in locks else None
                if held is not None and held[1] == "gone":
                    locks[r.info.name] = f"locked by a run that is gone ({held[0]}) — nothing can change until it is cleared"
        except Exception as e:  # noqa: BLE001 — shown on the page
            from mmw.site.db import error_words
            self.app.call_from_thread(self._failed, gen, error_words(e))
            return
        self.app.call_from_thread(self._loaded, gen, states, newest, done, root_of, kept, kind, said, last)
        self.app.call_from_thread(self._show_locks, locks)
        if notices:
            self.app.call_from_thread(self._converted, notices)

    def _show_locks(self, locks: dict[str, str]) -> None:
        """A lock whose run is gone, or (over an unfinished merge) can't be
        told: its line beside Break lock — on the page, not a dialog every
        load."""
        if not self.is_attached:
            return
        self._locks = locks
        row = self.query_one("#site-lock-row")
        row.display = bool(locks)
        self.query_one("#site-lock", Static).update(_esc("\n".join(f"{n}: {t}" for n, t in locks.items())))

    @on(Button.Pressed, "#btn-site-break-lock")
    def _break_lock_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self.action_break_lock()

    def action_break_lock(self) -> None:
        """Remove the lock (`mmw site verify --break-lock`) — asked first: a
        run that is still working would be cut under."""
        if not self._locks:
            return
        from mmw.tui.ui.dialog import ConfirmDialog
        names = set(self._locks)
        self.app.push_screen(
            ConfirmDialog("Break the site lock?", "Only if the run that holds it is gone — one still working "
                          f"would be cut under.\n\n{_esc(chr(10).join(self._locks.values()))}",
                          confirm_label="Break lock", confirm_variant="error", cancel_variant="default"),
            lambda ok: ok and self._act("lock removed — do what it stopped again"
                                        + (", an unfinished merge with M" if any(s.merge_from for s in self._states) else ""),
                                        self._break_locks, names))

    def _break_locks(self, names: set[str]) -> None:
        from mmw.commands.site import break_locks
        break_locks(self.app.mset, names)

    def _converted(self, notices) -> None:
        if not self.is_attached:
            return
        from mmw.tui.ui.dialog import ConfirmDialog
        converted = all("converted to timelines" in n for n in notices)
        self.app.push_screen(ConfirmDialog(
            "Converted to timelines" if converted else "Notices", _esc("\n".join(notices)),
            confirm_label="OK", cancel_label="Close", confirm_variant="primary"))

    def _failed(self, gen: int, message: str) -> None:
        then = self._landed(gen)
        if then is None or not self.is_attached:
            return
        self.set_status(message, "error")
        then()

    def _loaded(self, gen: int, states, newest, done: str | None = None, root_of=None, kept=None,
                kind: str = "ok", said: int | None = None, last=(None,)) -> None:
        then = self._landed(gen)
        if then is None or not self.is_attached:
            return
        if last != (None,):                      # read with the list (not when there's no mirror)
            self._last_apply = last
        self._states = states
        self._root_of, self._kept = root_of or {}, kept or {}
        t = self.query_one("#site-repos", DataTable)
        keep = self.selected_repo()
        t.clear()
        colour = self.app.get_css_variables()   # a table cell is Rich: the theme's colours, resolved
        for s in states:
            # A card, short enough for a 35-column list: what it serves and
            # whether that's its newest; then where it lives and what's kept.
            # (Its hostnames are in the detail beside it.)
            info = newest.get(s.repo) or {}
            served = info.get("served") or []
            serving = f"▶ {_date(max(served))}" if served else "nothing served"
            kept, size = self._kept.get(s.repo, (0, 0))
            card = Text(s.label, style="bold")
            if s.merge_from:
                card.append(" · unfinished merge (M)", style="bold")
            card.append(f"\n{serving} · ")
            state = "held" if s.held else "pinned" if info.get("pinned") else "current"
            card.append(state, style=colour["mmw-ok" if state == "current" else "mmw-warn"])
            if info.get("newer"):
                card.append(" · newer stored")
            if info.get("incomplete"):
                card.append(" · incomplete")
            card.append(f"\n{self._root_of.get(s.repo, '')} · {kept} point{'s' if kept != 1 else ''} · "
                        f"{fmt_size(size)}", style="dim")
            t.add_row(card, key=s.repo, height=3)
        if keep is not None and keep in {s.repo for s in states}:
            t.move_cursor(row=t.get_row_index(keep))
        rootless = self.app.mset is None or self.no_roots()     # a root gone, or back: ways in, or list
        self.query_one("#ways-in").display = rootless
        self.query_one("#site-split").display = not rootless
        if not states:
            if self.no_roots():
                self.set_status(self.ROOTLESS, "error")
            else:
                self.set_status("nothing applied yet — apply a bundle in Bundles (2)")
            self._show_history(None)
        else:
            if done:
                self.set_status(done, kind)
            elif said is None or said == self._said:   # nothing said since the load began
                self.set_status(f"{len(states)} repositor{'y' if len(states) == 1 else 'ies'}")
            self._show_history(self.selected_repo())
        then()

    def selected_repo(self) -> str | None:
        t = self.query_one("#site-repos", DataTable)
        if not self._states or t.row_count == 0:
            return None
        return self._states[min(t.cursor_row, len(self._states) - 1)].repo

    @on(DataTable.RowHighlighted, "#site-repos")
    def _highlighted(self, event: DataTable.RowHighlighted) -> None:
        self._show_history(event.row_key.value if event.row_key else None)

    def _show_history(self, repo: str | None) -> None:
        self._load_history(repo)

    @work(thread=True, exclusive=True, group="site-history", exit_on_error=False)
    def _load_history(self, repo: str | None) -> None:
        rows, details = [], {}
        if repo is not None:
            try:
                root = self.app.root_of(repo)
                rows = root.history(repo)
            except Exception as e:  # noqa: BLE001
                self.app.call_from_thread(self._history_failed, repo, str(e))
                return
            details = {"root": root.info.name, "location": root.info.location,
                       "networks": ops.networks_of([t for t, _p in rows], self.app.mset.network)}
            try:
                details.update(root.details())
            except Exception:  # noqa: BLE001 — an older mmw over ssh has no `details`: the rest still shows
                pass
            try:
                details["narrowing"] = root.narrowing(repo)
            except Exception:  # noqa: BLE001 — what it serves still shows
                pass
            try:
                details["marks"] = root.marks(repo)
            except Exception:  # noqa: BLE001 — what it serves still shows
                pass
            try:
                details.update(root.layer_details(repo))
            except Exception:  # noqa: BLE001 — what it serves still shows
                pass
        self.app.call_from_thread(self._history_loaded, repo, rows, details)
        if repo is not None:
            self._load_point_rows(repo)

    def _history_failed(self, repo: str, message: str) -> None:
        """Said only while `repo` is still the one shown: a read begun before
        a reload (a drive unplugged, the list gone) must not talk over what
        that reload said."""
        if self.is_attached and repo == self.selected_repo():
            self.set_status(message, "error")

    @work(thread=True, exclusive=True, group="site-point-rows", exit_on_error=False)
    def _load_point_rows(self, repo: str) -> None:
        """What each point changed, covers and is dated as: reading indexes
        (over ssh, a round trip) — after the table, never holding it up."""
        try:
            got = self.app.root_of(repo).point_rows(repo)
        except Exception:  # noqa: BLE001 — extra: the history shows without them
            return
        self.app.call_from_thread(self._point_rows_loaded, repo, got)

    def _point_rows_loaded(self, repo: str, got: dict) -> None:
        if not self.is_attached or repo != self._history_repo:
            return
        self._point_rows = got
        self._render_history()

    def _detail_text(self, repo: str | None, rows, details: dict) -> str:
        """The selected repository, in full: where, what it serves, what's kept."""
        state = next((s for s in self._states if s.repo == repo), None)
        if state is None:
            return ""
        info = _summary(rows)
        served = []
        for t, points in rows:
            for p, _total, _frees, mark in points:
                if mark == "serving":
                    served.append(f"{ops.suite_of(t)} {_date(p.date)}" + (" (pinned)" if t.pinned is not None else ""))
        serving = ", ".join(served) or "nothing"
        flags = []
        if state.held:
            flags.append("[$mmw-warn]held — bundles are stored, not served; Forward moves it on[/]")
        elif info["pinned"]:
            flags.append("[$mmw-warn]pinned — Forward serves each suite's newest[/]")
        elif info["newer"]:
            flags.append("[$mmw-warn]a newer point is stored but not served[/]")
        else:
            flags.append("[$mmw-ok]current[/]")
        if info["incomplete"]:
            flags.append("[$mmw-warn]a point is incomplete: bring its files with a full bundle[/]")
        held = " · ".join(flags)
        kept = [(p, t_, f) for _t, points in rows for p, t_, f, mark in points if mark != "stub"]
        total = max((t_ for _p, t_, _f in kept), default=0)
        frees = sum(f for _t, points in rows for _p, _t2, f, mark in points if mark not in ("serving", "stub"))
        hosts = ", ".join(sorted({b.split("/", 1)[0] for b in state.bases}))
        sent = details.get("networks", [])
        lines = [
            f"[b]{_esc(state.label)}[/]",
            f"[dim]root[/]       {_esc(details.get('root', ''))}  [dim]({_esc(where(details.get('location', '')))})[/]",
            f"[dim]hostname[/]   {_esc(hosts)}",
            *([f"[dim]networks[/]   {_esc(', '.join(sent))}"] if sent else []),
            f"[dim]serving[/]    {_esc(serving)}"
            + (f"  [$mmw-ok]+ local packages ({_esc(details['local'])})[/]" if details.get("local") else ""),
            *([f"[$mmw-warn]held by its local packages: {_esc(details['layer_hold'])}[/]"]
              if details.get("layer_hold") else []),
            "[dim]state[/]      " + held,
            *(f"[dim]combined[/]   {_esc(line.replace('combined: ', '', 1))}" if ", but not up to date" not in line
              and (line.startswith("combined: ") or ": combined: " in line) else
              f"[$mmw-warn]{_esc(as_here(self.app, line))}[/]"
              for line in [*details.get("narrowing", []), *details.get("marks", [])]),
            f"[dim]kept[/]       {len(kept)} point{'s' if len(kept) != 1 else ''} · {fmt_size(total)}"
            + (f" · old ones free {fmt_size(frees)}" if frees else ""),
            f"[dim]https[/]      {_esc(details.get('https', '—'))}",
            # The mirror's, not this root's: a root a repository moved into
            # may never have had a bundle applied to it.
            "[dim]last apply[/] " + (f"{_date(self._last_apply[0])} · {_esc(self._last_apply[1])}"
                                     if self._last_apply else "none yet"),
        ]
        return "\n".join(lines)

    def _history_loaded(self, repo: str | None, rows, details: dict | None = None) -> None:
        if not self.is_attached or repo != self.selected_repo():
            return
        self._several = bool((details or {}).get("networks"))      # another network than the mirror's own sends it
        self.query_one("#site-detail", Static).update(self._detail_text(repo, rows, details or {}))
        # One row per suite heading, then its points: (track, point or None, total, frees, mark).
        flat = []
        for t, points in rows:
            flat.append((t, None, 0, 0, ""))
            flat += [(t, p, total, frees, mark) for p, total, frees, mark in points]
        self._history = flat
        if repo != self._history_repo:
            self._point_rows = {}               # another repository's: its own come after the table
            if self._found is not None:         # and its own points where the package changed
                self._found = None
                self._find(self._found_name)
        self._render_history()

    def _history_columns(self, covers: bool) -> None:
        t = self.query_one("#site-history", DataTable)
        t.clear(columns=True)
        t.add_column("Released", key="date")
        t.add_column("Changes", key="changes")
        t.add_column("Size", key="size")
        t.add_column("", key="mark")
        if covers:
            t.add_column("Covers", key="covers")
        self._covers_shown = covers

    def _render_history(self) -> None:
        """The history table from self._history and self._point_rows: a
        heading per suite, then its points — date (▶ served), what it
        changed since the point before it, size, mark; what each covers only
        when a suite's points differ."""
        from mmw.core.point_diff import summary_counts
        t = self.query_one("#site-history", DataTable)
        repo = self.selected_repo()
        # The same repository again (a reload): keep the row the user is on.
        same = repo == self._history_repo
        keep = t.cursor_row if same and t.row_count else None
        self._history_repo = repo
        extra = self._point_rows
        covers = any("covers" in r for r in extra.values())
        if covers != getattr(self, "_covers_shown", None):
            self._history_columns(covers)
        else:
            t.clear()
        found = self._found
        self._visible = []
        for at, (track, p, total, frees, mark) in enumerate(self._history):
            if p is None:
                if found is not None and not any(q is not None and q.id in found and u.id == track.id
                                                 for u, q, *_ in self._history):
                    continue
                t.add_row(Text(ops.heading_of(track), style="bold"), "", "", "", *([""] if covers else []),
                          key=f"t{track.id}")
                self._visible.append(at)
                continue
            if found is not None and p.id not in found:
                continue
            self._visible.append(at)
            row = extra.get(p.id, {})
            date = f"{'▶ ' if mark == 'serving' else '  '}{_date(p.date)}" + (f" {p.snap_label}" if p.snap_label else "")
            changes = summary_counts(row["changes"]) if row.get("changes") is not None else ""
            if found is not None:
                changes = f"{self._found_name} {found[p.id] or 'removed'}"
            tail = mark or f"frees {fmt_size(frees)}"
            if p.ident.startswith("combined:"):
                tail = f"combined · {tail}"
            t.add_row(Text(date), changes, fmt_size(total) if mark != "stub" else "—", tail,
                      *([row.get("covers", "")] if covers else []), key=f"p{p.id}")
            if mark == "serving" and keep is None:
                t.move_cursor(row=t.row_count - 1)
        if keep is not None and t.row_count:
            t.move_cursor(row=min(keep, t.row_count - 1))
        self._show_point()

    @on(DataTable.RowHighlighted, "#site-history")
    def _point_highlighted(self, _event) -> None:
        self._show_point()

    def _show_point(self) -> None:
        """The point at the history's cursor, in full: its date and time,
        digest and slice, and the sources.list line of its dated URL."""
        from mmw.site.dated import sources_line
        from mmw.site.versionref import day_time, short
        out = self.query_one("#site-point", Static)
        picked = self.selected_point()
        if picked is None:
            out.update("")
            return
        track, p, _mark = picked
        row = self._point_rows.get(p.id, {})
        head = f"[dim]point[/]  {day_time(p.date)} · {short(p.ident)}"
        if row.get("covers"):
            head += f" · {_esc(row['covers'])}"
        lines = [head]
        if row.get("combined"):
            lines.append(f"[dim]made[/]   {_esc(row['combined'])}")
        if p.bundle and self._several and not p.ident.startswith("combined:"):
            created, _, network = p.bundle.partition(" ")
            lines.append(f"[dim]from[/]   {_esc(network)}'s bundle of {day_time(created)}")
        if row.get("dated"):                     # a suite: the line that pins a client; else the URL
            pin = (sources_line(row["dated"], ops.suite_of(track), row.get("components") or []) if track.name
                   else row["dated"] + "/")
            lines.append("[dim]pin[/]    " + _esc(pin))
        out.update("\n".join(lines))

    def selected_point(self):
        """(track, point, mark) at the history's cursor; None on a suite heading."""
        t = self.query_one("#site-history", DataTable)
        if not self._visible or t.row_count == 0:
            return None
        track, p, _total, _frees, mark = self._history[self._visible[min(t.cursor_row, len(self._visible) - 1)]]
        return (track, p, mark) if p is not None else None

    # ── acting on versions ───────────────────────────────────────────────────

    @on(DataTable.RowSelected, "#site-history")
    def _history_selected(self, _event) -> None:
        self.action_serve()

    def action_serve(self) -> None:
        repo, picked = self.selected_repo(), self.selected_point()
        if repo is None or picked is None:
            self.set_status("Pick a point in the history first.", "error")
            return
        track, point, mark = picked
        if mark == "stub":
            self.set_status("That point was deleted here — only its record is kept.", "error")
            return
        self.set_status(f"working out what serving {ops.suite_of(track)} {_date(point.date)} changes…")
        self._serve_preview(repo, track, point)

    def _post(self, fn, *args) -> None:
        """From an exclusive thread worker: hand `fn` to the screen — unless a
        later press has cancelled this worker (a thread can't be stopped, so
        its answer would still land over the newer one's)."""
        from textual.worker import get_current_worker
        if not get_current_worker().is_cancelled:
            self.app.call_from_thread(fn, *args)

    @work(thread=True, exclusive=True, group="site-preview", exit_on_error=False)
    def _serve_preview(self, repo: str, track, point) -> None:
        from mmw.site.versionref import name_of
        from mmw.site.db import error_words
        try:                                     # over ssh, a round trip: never on the screen's thread
            p = self.app.root_of(repo).serve_preview(repo, name_of(point), ops.suite_of(track))
        except Exception as e:  # noqa: BLE001
            self._post(self.set_status, error_words(e), "error")
            return
        self._post(self._confirm_serve, repo, track, point, p)

    def _confirm_serve(self, repo: str, track, point, p) -> None:
        from mmw.tui.ui.dialog import ConfirmDialog
        self.set_status("")
        suite, when = ops.suite_of(track), _date(point.date)
        details = _esc(f"now serving {', '.join(p.current) or 'nothing'}\n"
                       f"relinks {p.relinks:,} file(s) · nothing to copy · indexes switch last\n"
                       f"{p.label} {suite} stays pinned at {when} until you forward it"
                       + "".join(f"\n⚠ {line}" for line in p.warnings))
        current = {}
        for t, rows in _rows_of(self._history):
            for q, _total, _frees, mark in rows:
                if mark == "serving":
                    current[ops.suite_of(t)] = (q.date, q.ident)
        step = self._step(repo, current, {suite: (point.date, point.ident)}, pin=True)
        if step is None:
            return
        self.app.push_screen(
            ConfirmDialog(f"Serve {p.label} {suite} as of {when}?", "",
                          confirm_label="Serve", confirm_variant="primary",
                          cancel_variant="default", details=details),
            lambda ok: ok and self._switch([step], "Serving", p.relinks))

    def _step(self, repo: str, current: dict, target: dict, *, forward: bool = False, pin: bool = False):
        """One repository to switch, for the progress page (None: gone, said)."""
        root = self._shown_root(repo)
        if root is None:
            return None
        return ops.BundleStep(root, repo, self._label_of(repo), current, target, forward=forward, pin=pin)

    def _label_of(self, repo: str) -> str:
        return next((s.label for s in self._states if s.repo == repo), repo)

    def _shown_root(self, repo: str):
        """The root the list shows `repo` in — by its name, nothing asked:
        over ssh that is a round trip, and a repository another run merged
        away, or a host gone since, answers with an error. What is then done
        with the root says so itself. None: the root isn't here any more, said."""
        name = self._root_of.get(repo)
        root = next((r for r in (self.app.mset.roots if self.app.mset else []) if r.info.name == name), None)
        if root is None:
            self.set_status(f"{self._label_of(repo)}'s root isn't here any more — ctrl+r reads the mirror again",
                            "error")
        return root

    @on(Button.Pressed, "#btn-site-changes")
    def _changes_pressed(self, event) -> None:
        event.stop()
        self.action_changes()

    def action_changes(self) -> None:
        """What the selected point changed since the kept point before it in its suite."""
        from mmw.site.versionref import day_time, name_of
        from mmw.tui.changes import ChangesPage
        repo, picked = self.selected_repo(), self.selected_point()
        if repo is None or picked is None:
            self.set_status("Pick a point in the history first.", "error")
            return
        track, point, mark = picked
        if mark == "stub":
            self.set_status("That point was deleted here — only its record is kept.", "error")
            return
        at = next(i for i, row in enumerate(self._history) if row[1] is not None and row[1].id == point.id)
        before = next((p for t, p, _total, _frees, m in self._history[at + 1:]
                       if p is not None and t.id == track.id and m != "stub"), None)
        suite = ops.suite_of(track)
        if before is None:
            self.set_status(f"The oldest point of {suite} kept here — nothing before it to compare with.", "error")
            return
        root = self._shown_root(repo)
        if root is None:
            return
        self.app.push_screen(ChangesPage(lambda: root.diff(repo, name_of(before), name_of(point), suite),
                                         f"{suite}: {day_time(before.date)} → {day_time(point.date)}"))

    def action_compare(self) -> None:
        self.start_flow(self._compare)

    async def _compare(self) -> None:
        """What changed between the selected point and another kept one of its suite."""
        from mmw.site.versionref import day_time, name_of
        from mmw.tui.changes import ChangesPage, pick_other
        repo, picked = self.selected_repo(), self.selected_point()
        if repo is None or picked is None or picked[2] == "stub":
            self.set_status("Pick a kept point in the history first.", "error")
            return
        track, point, _mark = picked
        suite = ops.suite_of(track)
        others = [p for t, p, _total, _frees, m in self._history
                  if p is not None and t.id == track.id and m != "stub" and p.id != point.id]
        other = await pick_other(self, suite, [(p.date, p.snap_label, p) for p in others])
        root = self._shown_root(repo) if other is not None else None
        if root is None:
            return
        older, newer = sorted((point, other), key=lambda p: (p.date, p.id))
        self.app.push_screen(ChangesPage(lambda: root.diff(repo, name_of(older), name_of(newer), suite),
                                         f"{suite}: {day_time(older.date)} → {day_time(newer.date)}"))

    def action_serve_date(self) -> None:
        """Every suite of the selected repository as it was on a date (`mmw site serve REPO DATE`)."""
        from mmw.tui.ui.form import TextField
        from mmw.tui.ui.form_page import FormPage
        repo = self.selected_repo()
        if repo is None:
            self.set_status("Select a repository first.", "error")
            return
        picked = self.selected_point()
        from mmw.site.versionref import day
        self.app.push_screen(
            FormPage(f"Serve {self._label_of(repo)} as of a date",
                     [TextField("Date", day(picked[1].date) if picked else "", id="serve-date", required=True,
                                hint="2026-11-03, 3nov, or a label")], "Review…",
                     note="Each suite serves its newest point from then, and stays pinned there until you forward it."),
            lambda v: v and self._serve_date_preview(repo, v["serve-date"]))

    @work(thread=True, exclusive=True, group="site-preview", exit_on_error=False)
    def _serve_date_preview(self, repo: str, when: str) -> None:
        from mmw.site.db import error_words
        try:
            p = self.app.root_of(repo).serve_preview(repo, when, None)
        except Exception as e:  # noqa: BLE001 — no point from then, a host gone: said
            self._post(self.set_status, error_words(e), "error")
            return
        self._post(self._confirm_serve_date, repo, when, p)

    def _confirm_serve_date(self, repo: str, when: str, p) -> None:
        from mmw.tui.ui.dialog import ConfirmDialog
        root = self._shown_root(repo)
        if root is None:
            return

        def said(r) -> str:
            if getattr(r, "held", None):
                return f"{p.label}: not switched — held: {r.held}"
            return "\n".join([f"{p.label} serves {', '.join(p.target)} — pinned until you forward it",
                              *getattr(r, "warnings", ())])
        self.app.push_screen(
            ConfirmDialog(f"Serve {p.label} as of {when}?", "", confirm_label="Serve", confirm_variant="primary",
                          cancel_variant="default",
                          details=_esc(f"now serving {', '.join(p.current) or 'nothing'}\nwould serve "
                                       f"{', '.join(p.target)}\nrelinks {p.relinks:,} file(s) · nothing to copy · "
                                       "pinned until you forward it" + "".join(f"\n⚠ {line}" for line in p.warnings))),
            lambda ok: ok and self._run_action(f"Serving {p.label} as of {when}", [(repo, p.label)],
                                               lambda progress: root.serve(repo, when, None, progress=progress), said,
                                               wrong=lambda r: bool(getattr(r, "held", None))))

    def action_forward_all(self) -> None:
        """Every held or pinned repository to its newest (`mmw site forward --all`)."""
        from mmw.commands.site import forward_every
        from mmw.tui.ui.dialog import ConfirmDialog
        if self.app.mset is None or self._rootless() or not self._states:
            self.set_status("Nothing is served here yet.", "error")
            return
        self.app.push_screen(
            ConfirmDialog("Forward every held repository?", _esc("\n".join(
                ["Each serves its suites' newest points again; holds and pins are cleared.", *self.app.mset.left_out()])),
                confirm_label="Forward", confirm_variant="primary", cancel_variant="default"),
            lambda ok: ok and self._run_action(
                "Forwarding", [(s.repo, s.label) for s in self._states],
                lambda progress: forward_every(self.app.mset),
                lambda moved: f"moved forward: {len(moved)} repositor{'y' if len(moved) == 1 else 'ies'}"))

    def action_forward(self) -> None:
        repo = self.selected_repo()
        if repo is not None:
            self._forward_plan(repo)

    @work(thread=True, exclusive=True, group="site-preview", exit_on_error=False)
    def _forward_plan(self, repo: str) -> None:
        from mmw.site.db import error_words
        try:                                     # from the root itself (ssh: off the screen)
            rows = self.app.root_of(repo).history(repo)
        except Exception as e:  # noqa: BLE001
            self._post(self.set_status, error_words(e), "error")
            return
        self._post(self._forward, repo, rows)

    def _forward(self, repo: str, rows) -> None:
        state = next((s for s in self._states if s.repo == repo), None)
        if state is None:
            return
        info = _summary(rows)
        if not (state.held or info["pinned"] or info["newer"]):
            self.set_status(f"{state.label} already serves each suite's newest")
            return
        step = self._step(repo, {}, {}, forward=True)
        if step is None:
            return
        if not info["newer"]:                    # nothing to switch: only the hold or pins to clear
            self._act(f"{state.label}: {'hold' if state.held else 'pins'} cleared — already at its newest",
                      step.root.forward, repo)
            return
        self._switch([step], "Forwarding")

    def action_label(self) -> None:
        """Name the selected point (mmw site label REPO POINT NAME --track S)."""
        from mmw.site.versionref import name_of
        from mmw.tui.label_page import LabelPage
        repo, picked = self.selected_repo(), self.selected_point()
        if repo is None or picked is None:
            self.set_status("Pick a point in the history first.", "error")
            return
        track, point, mark = picked
        if mark == "stub":
            self.set_status("That point was deleted here — only its record is kept.", "error")
            return
        label = self._label_of(repo)
        suite, when = ops.suite_of(track), _date(point.date)
        root = self._shown_root(repo)
        if root is None:
            return

        def chosen(name) -> None:
            if name is None:
                return
            done = f"{label} {suite} {when}: " + (f"labelled {name}" if name else "name cleared")
            self._act(done, root.label, repo, name_of(point), name or None, track.name or None)
        self.app.push_screen(LabelPage(f"{label} {suite} {when}", point.snap_label), chosen)

    def action_hold(self) -> None:
        repo = self.selected_repo()
        root = self._shown_root(repo) if repo is not None else None
        if root is not None:
            self._act("held — bundles store its new points without serving them", root.hold, repo)

    def action_delete(self) -> None:
        repo, picked = self.selected_repo(), self.selected_point()
        if repo is None or picked is None:
            self.set_status("Pick a point in the history first.", "error")
            return
        track, point, mark = picked
        if mark == "stub":
            self.set_status("That point is already deleted here — only its record is kept.", "error")
            return
        from mmw.site.versionref import name_of
        from mmw.tui.ui.dialog import ConfirmDialog
        label = self._label_of(repo)
        suite, when = ops.suite_of(track), _date(point.date)
        root = self._shown_root(repo)
        if root is None:
            return
        args = (repo, name_of(point), suite)
        if mark == "serving":
            warn = (f"It is being served: {suite} then serves the next newest point kept here. "
                    "Its record stays in the history.")
            self.app.push_screen(
                ConfirmDialog(f"Delete {label} {suite} {when}, which is being served?", warn,
                              confirm_label="Delete anyway", confirm_variant="warning"),
                lambda ok: ok and self._run_action(f"Deleting {label} {suite} {when}", [(repo, label)],
                                                   lambda progress: root.delete(*args, True, progress=progress),
                                                   lambda freed: f"deleted {label} {suite} {when} — "
                                                                 f"{fmt_size(freed)} freed"))
            return
        warn = []                                 # what the CLI asks --yes for
        if point.snap_label:
            warn.append(f"It is labelled {_esc(point.snap_label)}; its name goes with it. ")
        if mark == "newest":
            warn.append("It is the newest point one of this mirror's networks sent, and that network's next bundle "
                        "builds on it: it then has to send a full bundle. ")
        elif mark == "incomplete":
            warn.append("If it is the newest point a network sent, that network then has to send a full bundle. ")
        asked = bool(warn)
        self.app.push_screen(
            ConfirmDialog(f"Delete {label} {suite} {when} from this site?", "".join(warn) +
                          "Its files go too, unless another kept point uses them. Its record stays.",
                          confirm_label="Delete anyway" if asked else "Delete",
                          **({"confirm_variant": "warning"} if asked else {})),
            lambda ok: ok and self._run_action(f"Deleting {label} {suite} {when}", [(repo, label)],
                                               lambda progress: root.delete(*args, asked, progress=progress),
                                               lambda freed: f"deleted {label} {suite} {when} — "
                                                             f"{fmt_size(freed)} freed"))

    def action_packages(self) -> None:
        repo = self.selected_repo()
        root = self._local_root(repo) if repo is not None else None
        if root is None:
            return
        from mmw.tui.site.packages import SitePackagesPage
        home, store = root.packages_target()
        self.app.push_screen(SitePackagesPage(home, store, repo), lambda _: self._load())

    def _has_pypi(self) -> bool:
        return any(st.repo == "pypi" for st in self._states)

    def more_entries(self):
        # Making the PyPI mirror is offered only while there is none; after,
        # its wheels are managed under Packages (k) like any layer.
        entries = super().more_entries()
        return [e for e in entries if e[0] != "pypi_from_folder"] if self._has_pypi() else entries

    def action_pypi_from_folder(self) -> None:
        if self.app.mset is None or self.no_roots():     # none yet: the wheels, then where the mirror goes
            self.query_one("#ways-in").pick_wheelhouse()
            return
        self.start_flow(self._pypi_from_folder)

    async def _pypi_from_folder(self) -> None:
        from mmw.site.pypi_layer import DIST_SUFFIXES
        from mmw.tui.path_pick import PathPickPage
        picked = await self.app.push_screen_wait(PathPickPage(
            "New PyPI mirror from a folder", "A wheelhouse: a folder of wheels and sdists, or one file",
            dirs_only=False, suffixes=DIST_SUFFIXES))
        if picked is not None:
            await self.pypi_from_paths([Path(picked)])

    async def pypi_from_paths(self, paths: list[Path]) -> None:
        """Serve `paths`' wheels and sdists from the PyPI mirror, making it
        (`mmw site packages add`)."""
        from mmw.site.pypi_layer import add_pypi_packages
        root = self._local_root()
        if root is None:
            return
        home, _store = root.packages_target()
        try:
            lines = await asyncio.to_thread(add_pypi_packages, home, paths)
        except Exception as e:  # noqa: BLE001 — the lock, a refusal: said on the page
            from mmw.site.db import error_words
            self.set_status(error_words(e), "error")
            return
        from mmw.tui.site.packages import tell_lines
        added = sum(line.startswith("added ") for line in lines)
        self._load(done=f"PyPI: {added} package{'' if added == 1 else 's'} added", kind="ok" if added else "warning")
        tell_lines(self.app, "New PyPI mirror", lines)

    def action_combine(self) -> None:
        """What the repository keeps combined: start, edit, reapply, stop
        (mmw site combine)."""
        from mmw.site.recipe import UNIONS
        from mmw.site.versionref import day
        repo, picked = self.selected_repo(), self.selected_point()
        if repo is None or (picked is None and repo not in UNIONS):
            self.set_status("Pick a point of the suite in the history first.", "error")
            return
        root = self._shown_root(repo)
        if root is None:
            return
        suite, days = "", []
        if repo not in UNIONS:
            track, point, _mark = picked
            if not track.name:
                self.set_status("Those files belong to no suite: there is nothing to combine.", "error")
                return
            newest = next((p for t, p, *_x in self._history if t.id == track.id and p is not None), None)
            suite = ops.suite_of(track)
            days = sorted({day(p.date) for p in (point, newest) if p is not None})
        self._read_recipe(root, repo, suite, days if len(days) > 1 else [])

    @work(thread=True, exclusive=True, group="site-combine", exit_on_error=False)
    def _read_recipe(self, root, repo: str, suite: str, days: list[str]) -> None:
        """**Blocking.** Over ssh, a round trip."""
        from mmw.site.db import error_words
        from mmw.tui.site.combine_flow import CombinePage
        keys = []
        try:
            recipe = next((r for r in root.recipes(repo) if r["suite"] == suite), None)
        except Exception as e:  # noqa: BLE001 — a lock, a host gone: said on the page
            self._post(self.set_status, error_words(e), "error")
            return
        if suite and hasattr(root, "keyring_root"):    # an ssh root's keys are there: typed by name
            from mmw.core.signing import Keyring, SigningError
            try:
                keys = [k.name for k in Keyring(root.keyring_root()).list()]
            except (SigningError, OSError):
                pass                                   # typed by name; combining says what is wrong
        self._post(self.app.push_screen, CombinePage(repo, self._label_of(repo), suite, days, keys, recipe),
                   lambda ask: ask and self._ask_combine(root, repo, ask))

    def action_block(self) -> None:
        """Keep one package out of merged PyPI or VS Code (mmw site combine
        REPO --block NAME) — the one the find box names, when it does."""
        from mmw.site.recipe import UNIONS
        from mmw.tui.site.combine_flow import BlockPage
        repo = self.selected_repo()
        if repo not in UNIONS:
            self.set_status("Blocking is for PyPI and VS Code: select one of them first.", "error")
            return
        root = self._shown_root(repo)
        if root is not None:
            self.app.push_screen(BlockPage(repo, self._label_of(repo), self._found_name if self._found else ""),
                                 lambda ask: ask and self._ask_combine(root, repo, ask))

    def _ask_combine(self, root, repo: str, ask: dict) -> None:
        if ask.get("again"):                           # nothing it wasn't asked for already
            self._do_combine(root, repo, ask)
            return
        self.set_status("working out what that changes…")
        self._preview_combine(root, repo, ask)

    @work(thread=True, exclusive=True, group="site-combine", exit_on_error=False)
    def _preview_combine(self, root, repo: str, ask: dict) -> None:
        from mmw.site.db import error_words
        try:
            lines = root.combine(repo, dry_run=True, **ask).lines
        except Exception as e:  # noqa: BLE001
            self._post(self.set_status, as_here(self.app, error_words(e)), "error")
            return
        self._post(self._confirm_combine, root, repo, ask, lines)

    def _confirm_combine(self, root, repo: str, ask: dict, lines: list[str]) -> None:
        from mmw.tui.ui.dialog import ConfirmDialog
        self.set_status("")
        label = self._label_of(repo)
        title, go = ((f"Stop combining {label}?", "Stop") if ask.get("stop") else
                     (f"Block in {label}?", "Block") if ask.get("block") and not ask.get("unblock") else
                     (f"Unblock in {label}?", "Unblock") if ask.get("unblock") and not ask.get("block") else
                     (f"Combine {label}?", "Combine"))
        self.app.push_screen(
            ConfirmDialog(title, "", confirm_label=go, confirm_variant="warning", cancel_variant="default",
                          details=_esc("\n".join(lines))),
            lambda ok: ok and self._do_combine(root, repo, ask))

    def _do_combine(self, root, repo: str, ask: dict) -> None:
        label = self._label_of(repo)

        def said(r) -> str:
            rest = "; ".join(line.strip() for line in r.lines)
            if ask.get("stop"):
                return rest
            name = f"{label} {r.suite}".rstrip()
            return (f"combined {name} from {', '.join(r.sources)}"
                    + (f" — re-signed with {r.key}; clients get its key at {r.key_url}" if r.key_url else "")
                    + (f"; {rest}" if rest else ""))
        self._run_action(f"Combining {label}", [(repo, label)],
                         lambda progress: root.combine(repo, progress=progress, **ask), said)

    def action_merge_into(self) -> None:
        """Fold the selected repository into another URL of the same archive."""
        from mmw.tui.pick import PickPage
        repo = self.selected_repo()
        if repo is None:
            self.set_status("Select the repository to merge first.", "error")
            return
        state = next(s for s in self._states if s.repo == repo)
        if state.merge_from:
            self._resume_or_abandon(state)
            return
        others = [s for s in self._states if s.repo != repo]
        options = [f"{s.label} ({s.repo})" for s in others]
        self.app.push_screen(
            PickPage("Merge into…", f"{state.label}'s history joins the repository you pick; it is served "
                     f"there, and {state.label}'s own paths no longer are", options),
            lambda choice: self._merge_picked(state, others, options, choice))

    def _merge_picked(self, state, others, options, choice) -> None:
        if not choice:
            return
        if len(choice) != 1:
            self.set_status("Pick one repository to merge into.", "error")
            return
        self._confirm_merge(state.repo, state.label, others[options.index(choice[0])])

    def _resume_or_abandon(self, state) -> None:
        """The unfinished merge into `state`: finish it, or give it up
        (`mmw site merge OLD NEW` / `--abandon`) — read on a thread (both
        roots' status, the plan, maybe over ssh), then asked here."""
        self._read_resume(state)

    @work(thread=True, exclusive=True, group="site-merge-plan", exit_on_error=False)
    def _read_resume(self, state) -> None:
        """**Blocking.**"""
        older = state.merge_from
        from mmw.site.db import error_words
        try:
            root = self.app.root_of(state.repo)
            apart = ops.merge_apart(self.app.mset, state.merge_label or older, state.repo)
            plan = root.merge_plan(older, state.repo)
        except Exception as e:  # noqa: BLE001 — said on the page
            self._post(self.set_status, error_words(e), "error")
            return
        self._post(self._ask_resume, state, root, apart, plan)

    def _ask_resume(self, state, root, apart, plan) -> None:
        from mmw.site.merge import describe
        from mmw.tui.ui.dialog import ConfirmDialog
        if not self.is_attached:
            return
        older = state.merge_from
        first = f"{self.app.status_words(apart)}.\n\n" if apart else ""
        if not state.merge_gating:            # older is part of it already: only the last steps are left
            self.app.push_screen(
                ConfirmDialog("Unfinished merge", _esc(f"{first}{state.merge_label or older} is already part of "
                              f"{state.label}; only the merge's last steps (nginx, the pages) are left. Finish "
                              "does them."), confirm_label="Finish", confirm_variant="primary",
                              cancel_variant="default"),
                lambda choice: self._resumed(state, older, root, choice))
            return
        self.app.push_screen(
            ConfirmDialog("Unfinished merge", _esc(f"{first}{describe(plan)}\n\nResume finishes it. Abandon gives it up: "
                          f"{state.label} keeps the points already carried, the other keeps its own, and you can "
                          "merge again later."), confirm_label="Resume", other_label="Abandon",
                          confirm_variant="primary", cancel_variant="default"),
            lambda choice: self._resumed(state, older, root, choice))

    def _resumed(self, state, older, root, choice) -> None:
        label = state.merge_label or older              # the job is titled by names, not keys
        if choice is True:
            self._run_action(f"Merging {label} into {state.label}", [(state.repo, state.label)],
                             lambda progress: root.merge(older, state.repo, confirmed=True),
                             lambda lines: " ".join(lines))
        elif choice == "other":
            self._run_action(f"Abandoning the merge of {label} into {state.label}", [(state.repo, state.label)],
                             lambda progress: root.abandon_merge(older, state.repo),
                             lambda lines: " ".join(lines))

    def _confirm_merge(self, older, old_label, target) -> None:
        """Ask before merging `older` into `target` — what it would do read on
        a thread (both roots' status, the plan, maybe over ssh)."""
        self._read_merge_plan(older, old_label, target)

    @work(thread=True, exclusive=True, group="site-merge-plan", exit_on_error=False)
    def _read_merge_plan(self, older, old_label, target) -> None:
        """**Blocking.**"""
        from mmw.site.db import error_words
        try:
            root = self.app.root_of(target.repo)
            apart = ops.merge_apart(self.app.mset, older, target.repo)
            plan = None if apart is not None else root.merge_plan(older, target.repo)
        except Exception as e:  # noqa: BLE001 — said on the page
            self._post(self.set_status, error_words(e), "error")
            return
        self._post(self._ask_merge, older, old_label, target, root, apart, plan)

    def _ask_merge(self, older, old_label, target, root, apart, plan) -> None:
        if not self.is_attached:
            return
        if apart is not None:
            self.set_status(apart, "error")
            return
        if plan.proof is None:
            self.set_status(f"Nothing shows {old_label} and {target.label} are one repository: no identical "
                            "Release, no suite in common.", "error")
            return
        from mmw.site.merge import describe
        from mmw.tui.ui.dialog import ConfirmDialog
        self.app.push_screen(
            ConfirmDialog("Merge repositories?", _esc(describe(plan)), confirm_label="Merge"),
            lambda ok: ok and self._run_action(
                f"Merging {old_label} into {target.label}", [(target.repo, target.label)],
                lambda progress: root.merge(older, target.repo, confirmed=True),
                lambda lines: " ".join(lines)))

    # ── settings and upkeep ──────────────────────────────────────────────────

    def action_suite_settings(self) -> None:
        """The selected suite's own settings: what it keeps, how far behind it serves."""
        repo, picked = self.selected_repo(), self.selected_point()
        if repo is None or picked is None:
            self.set_status("Pick a point of the suite in the history first.", "error")
            return
        track = picked[0]
        if not track.name:
            self.set_status("Those are files no Release names — they have no suite settings.", "error")
            return
        self._suite_settings_read(repo, track)

    @work(thread=True, exclusive=True, group="site-suite-settings", exit_on_error=False)
    def _suite_settings_read(self, repo: str, track) -> None:
        """The mirror's keep and lag, from the root (over ssh, round trips: never on the screen's thread)."""
        from mmw.site.home import keep_words, lag_words
        from mmw.tui.site.settings_flow import SuiteSettingsPage
        from mmw.site.db import error_words
        try:
            root = self.app.root_of(repo)
            site_keep, site_lag = root.keep_setting(), root.lag_setting()
        except Exception as e:  # noqa: BLE001 — merged away meanwhile, an ssh host out of reach: said
            self.app.call_from_thread(self.set_status, error_words(e), "error")
            return
        label = self._label_of(repo)
        suite = ops.suite_of(track)

        def save(c: dict):
            # By the track's own name: two suites never mistaken for each other.
            if "keep" in c:
                root.set_track_keep(repo, track.name, None if c["keep"] == "site" else c["keep"])
            if "lag" in c:
                root.set_track_lag(repo, track.name, None if c["lag"] == "site" else c["lag"])

        def chosen(c) -> None:
            if c is None:
                return
            if not c:
                self.set_status("Nothing changed.")
                return
            said = []
            if "keep" in c:
                said.append(f"keeps {'what the mirror keeps' if c['keep'] == 'site' else keep_words(c['keep'])}")
            if "lag" in c:
                said.append("serves as the mirror does" if c["lag"] == "site"
                            else f"serves {lag_words(None if c['lag'] == 'none' else c['lag'])}")
            self._act(f"{label} {suite} {' and '.join(said)}", save, c)
        self.app.call_from_thread(self.app.push_screen,
                                  SuiteSettingsPage(label, suite, track.keep, site_keep,
                                                    getattr(track, "lag", None), site_lag), chosen)

    def action_clean_up(self) -> None:
        """Clean up: the points past each suite's history setting."""
        if self._rootless():
            return
        roots = [r for r in (self.app.mset.roots if self.app.mset else []) if hasattr(r, "clean_plan")]
        if not roots:
            self.set_status("Nothing to clean up here.", "error")
            return
        self._clean_plan(roots)

    @work(thread=True, exclusive=True, group="site-clean", exit_on_error=False)
    def _clean_plan(self, roots) -> None:
        from mmw.site.db import error_words
        try:
            plans = [(r, r.clean_plan()) for r in roots]
        except Exception as e:  # noqa: BLE001 — said on the page
            self.app.call_from_thread(self.set_status, error_words(e), "error")
            return
        self.app.call_from_thread(self._confirm_clean, [(r, p) for r, p in plans if p])

    def _confirm_clean(self, plans) -> None:
        from mmw.tui.ui.markup import escape

        from mmw.core.format import fmt_size
        from mmw.tui.ui.dialog import ConfirmDialog
        if not plans:
            self.set_status("; ".join(["Nothing to clean up — every point is kept by the setting, or served, "
                                       "pinned or served before.", *self.app.mset.left_out()]))
            return
        items = [i for _r, plan in plans for i in plan]
        from mmw.tui.changes import SHOWN
        lines = [f"{escape(i.label)}  {escape(i.suite)} {i.date} — frees {fmt_size(i.frees)}" for i in items[:SHOWN]]
        if len(items) > SHOWN:
            lines.append(f"… and {len(items) - SHOWN:,} more")
        self.app.push_screen(
            ConfirmDialog(f"Clean up {len(items)} point(s)?",
                          "\n".join([*map(escape, self.app.mset.left_out()), "Their records stay in the history; their "
                                     "files go unless another kept point uses them."]),
                          confirm_label="Clean up", details="\n".join(lines)),
            lambda ok: ok and self._run_action(
                "Cleaning up", sorted({(i.repo, i.label) for i in items}),
                lambda progress: [r.clean({i.point for i in p}, progress=progress) for r, p in plans],
                lambda freed: f"cleaned up {ops.cleaned_words(freed, len(items), fmt_size)}"))


def _apply_run(choice):
    from mmw.tui.site.apply_flow import ApplyRun
    return ApplyRun(choice)


def _summary(history) -> dict:
    """From a repository's history (track, rows): the dates it serves,
    whether a suite is pinned, a newer point is stored but not served, or a
    point is incomplete."""
    served, pinned, newer, incomplete = [], False, False, False
    for t, rows in history:
        pinned = pinned or t.pinned is not None
        for i, (p, _total, _frees, mark) in enumerate(rows):
            incomplete = incomplete or mark == "incomplete"
            if mark == "serving":
                served.append(p.date)
                newer = newer or any(m in ("", "previous", "newest") for *_x, m in rows[:i])
    return {"served": served, "pinned": pinned, "newer": newer, "incomplete": incomplete}


def _rows_of(flat) -> list:
    """The history pane's flat rows back into (track, rows)."""
    out: dict = {}
    for track, p, total, frees, mark in flat:
        rows = out.setdefault(track.id, (track, []))[1]
        if p is not None:
            rows.append((p, total, frees, mark))
    return list(out.values())


class PassphrasePage(Page):
    """The CA key's passphrase, for this signing only — never kept. With
    `optional` (protecting a new CA), an empty one means none."""

    TITLE = "CA passphrase"
    AUTO_FOCUS = "#ca-pass"

    def __init__(self, title: str = "CA passphrase", go: str = "Sign", optional: bool = False,
                 name: str | None = None):
        """`name`: a new CA's, to change here too — then (name, passphrase) comes back."""
        super().__init__()
        self._name_given = name
        self.TITLE, self._go_label, self._optional = title, go, optional
        if optional:
            self.subtitle = "leave it empty for none — the key file is then all it takes to sign"

    def compose_body(self) -> ComposeResult:
        from textual.widgets import Input
        if self._name_given is not None:
            from mmw.tui.ui.form import Form, TextField
            yield Form(TextField("Name", self._name_given, id="ca-name", hint="What clients see it as."))
        yield Input(password=True, placeholder="passphrase", id="ca-pass")

    def compose_actions(self) -> ComposeResult:
        yield Button("Cancel", id="btn-pass-cancel", compact=True)
        yield Button(self._go_label, id="btn-pass-go", variant="primary", compact=True)

    @on(Button.Pressed, "#btn-pass-cancel")
    def _cancel(self) -> None:
        self.dismiss(None)

    def on_input_submitted(self, _event) -> None:
        self._go()

    @on(Button.Pressed, "#btn-pass-go")
    def _go(self) -> None:
        from textual.widgets import Input
        value = self.query_one("#ca-pass", Input).value
        if self._name_given is not None:
            name = self.query_one("#ca-name", Input).value.strip()
            if not name:
                self.set_status("The CA needs a name.", "error")
                return
            self.dismiss((name, value))
            return
        self.dismiss(value if self._optional else (value or None))


class ServeBundlePage(Page):
    """Which bundle to serve the whole mirror as of."""

    TITLE = "As of a bundle"

    def __init__(self, bundles: list[tuple[str, str | None, int, str]]):
        super().__init__()
        self.subtitle = "every repository as that bundle left it"
        self._bundles = bundles

    def compose_body(self) -> ComposeResult:
        from mmw.tui.ui.form import ChoiceField, Form
        stamps = [b[0] for b in self._bundles]
        several = len({b[3] for b in self._bundles}) > 1
        options = [(" · ".join([_bundle_when(stamp, stamps), *([network] if several else []),
                                *([label] if label else []),
                                f"{n} repositor{'y' if n == 1 else 'ies'} changed" if n
                                else "no repository changed"]), f"{stamp} {network}".strip())
                   for stamp, label, n, network in self._bundles]
        yield Form(ChoiceField("Bundle", options, options[0][1], id="bundle-pick",
                               hint="A repository the bundle didn't change serves its version from before it."))

    def on_mount(self) -> None:
        # The choice first. Not AUTO_FOCUS: a Select focused before it has
        # mounted its parts fails to.
        self.call_after_refresh(self.query_one("#bundle-pick").focus)

    def compose_actions(self) -> ComposeResult:
        yield Button("Cancel", id="btn-bundle-cancel", compact=True)
        yield Button("Review…", id="btn-bundle-go", variant="primary", compact=True)

    @on(Button.Pressed, "#btn-bundle-cancel")
    def _cancel(self) -> None:
        self.dismiss(None)

    @on(Button.Pressed, "#btn-bundle-go")
    def _go(self) -> None:
        from textual.widgets import Select
        self.dismiss(self.query_one("#bundle-pick", Select).value)


def _recheck(roots, key: str, progress) -> list:
    """**Blocking.** Every root's unverified adopted points, checked."""
    from mmw.commands.site import recheck
    return recheck(roots, Path(key) if key else None,
                   told=lambda r: progress("phase", text=f"checking {r.info.name}"))


def _rechecked(results) -> str:
    if not results:
        return "nothing to check — every adopted point's signature was checked when it was adopted"
    good = sum(1 for _l, _w, v in results if v == "verified")
    lines = [f"checked {len(results)} point(s): {good} verified"]
    lines += [f"{label}  {what}  {verdict}" for label, what, verdict in results if verdict != "verified"]
    return "\n".join(lines)


def _verify(roots, progress, problems: list[str]) -> list[str]:
    """**Blocking.** What is wrong in each root, added to `problems` as each
    is checked (nothing: all right)."""
    for r in roots:
        progress("phase", text=f"checking every file {r.info.name} serves")
        problems += r.verify()
    return problems


def _verified(problems: list[str], left_out: list[str] = ()) -> str:
    """`left_out`: the roots not here to check — never called right."""
    if left_out:
        return "\n".join([_verified(problems) + (" in the roots here" if not problems else ""), *left_out])
    if not problems:
        return "every served file is there and right"
    shown = problems[:20] + ([f"… and {len(problems) - 20} more"] if len(problems) > 20 else [])
    return "\n".join([f"{len(problems)} problem(s) — Close to repair them:", *shown])


class ActionRun(RunView):
    """One change that can take a while — deleting, cleaning up, combining:
    what it is doing now, each file it places or removes, and what it did.
    No Stop: each is one piece of work that must finish whole."""

    UNIT = "files"
    RATE = "handling"

    def __init__(self, title: str, rows: list[tuple[str, str]], job, said, wrong=None):
        """`said(result)`: what it did. `wrong(result)`: whether that is bad
        news (problems found) — then never said, or logged, as a success."""
        super().__init__(None, rows)
        self._wrong = wrong or (lambda _result: False)
        self.TITLE = title
        self.subtitle = and_list([label for _repo, label in rows])
        self._job, self._said = job, said

    def started(self) -> None:
        self.query_one("#btn-run-stop", Button).disabled = True

    def updated_note(self) -> str:
        return "done"

    def job(self, progress, stop):
        return self._job(progress)

    def _done(self, result) -> None:
        wrong, said = self._wrong(result), _esc(as_here(self.app, self._said(result)))
        self._failed_once = self._failed_once or wrong
        for repo in list(self._state):
            self._state[repo] = "done" if wrong else "updated"
        self.query_one("#run-repos", Static).update(self._repo_lines())
        self.query_one("#run-done", Static).update(
            f"[b $error]✗ {said}[/]" if wrong else f"[b $success]✓ {said}[/]")
        self.set_status("")
        self._finish()


class SwitchRun(RunView):
    """Serving versions — one, or every repository as of a bundle: each
    switched in turn, its files placed (counted where a root can say; an
    ssh root says only when it's done). Stop is taken between repositories."""

    UNIT = "files"
    RATE = "placing"
    STOP_NOTE = "stopping finishes the repository switching now; the rest stay as they are"

    def __init__(self, steps, title: str, total: int | None = None):
        steps = [s for s in steps if s.changes] or list(steps)      # never an empty page
        super().__init__(total, [(s.key, s.label) for s in steps])
        self.TITLE = title
        self._steps = steps
        self._warned: list[str] = []
        self.subtitle = and_list([s.label for s in steps])

    def updated_note(self) -> str:
        return "serving"

    def started(self) -> None:
        if len(self._steps) < 2:                  # one switch: nothing to stop between
            self.query_one("#btn-run-stop", Button).disabled = True

    def job(self, progress, stop):
        return ops.serve_bundle(self._steps, progress=progress, stop_event=stop, warn=self._warned.append)

    def _done(self, served) -> None:
        steps = {s.label: s for s in self._steps}
        lines = []
        for label in served:
            s = steps[label]
            what = ("each suite's newest" if s.forward else
                    ", ".join(f"{suite} {_date(date)}" for suite, (date, _i) in sorted(s.target.items())))
            lines.append(f"[b $success]✓ {_esc(label)} serves {_esc(what)}[/]")
        lines += [f"[$mmw-warn]⚠ {_esc(line)}[/]" for line in self._warned]
        pinned = [label for label in served if not steps[label].forward]
        if pinned:
            lines.append(f"{_esc(and_list(pinned))}: pinned there — Forward (f) moves "
                         f"{'it' if len(pinned) == 1 else 'them'} on")
        self.query_one("#run-done", Static).update("\n".join(lines))
        self.set_status("")
        self._finish()


class TidyRun(RunView):
    """Clearing moved repositories' old copies, root by root — the files
    removed counted where a root can say."""

    TITLE = "Tidying"
    UNIT = "files"
    RATE = "removing"

    def __init__(self, roots: list[str]):
        super().__init__(None, [(name, f"old copies in {name}") for name in roots])
        self.subtitle = "moved repositories' old copies, once nginx is recreated in both roots"

    def started(self) -> None:
        self.query_one("#btn-run-stop", Button).disabled = True

    def updated_note(self) -> str:
        return "tidied"

    def job(self, progress, stop):
        tidied = []
        for root in self.app.mset.roots:
            progress("repo", repo=root.info.name)
            tidied += root.tidy(progress=lambda rel: progress("receive", bytes=1, name=rel))
            progress("finished", repo=root.info.name)
        from mmw.commands.site import removable_conversion_backups
        self._backups = removable_conversion_backups(self.app.mset)
        progress("done")
        return tidied

    def _done(self, tidied) -> None:
        text = (f"[b $success]✓ cleared the old copies of {_esc(and_list(tidied))}[/]" if tidied else
                "nothing to tidy — no moved repository's old copy is left")
        if left := [*getattr(self, "_backups", ()), *self.app.mset.left_out()]:
            text += "\n" + _esc("\n".join(left))
        self.query_one("#run-done", Static).update(text)
        self.set_status("")
        self._finish()


class CaSetupPage(Page):
    """Signing needs a CA, and none is set up on this machine: load the
    mirror's existing one, or make one."""

    TITLE = "Certificates"
    AUTO_FOCUS = "#btn-ca-load"            # the primary choice: Enter loads the CA you have

    def __init__(self, why: str = ""):
        """`why`: in place of "none yet" — the one there is, or what is wrong with it."""
        super().__init__()
        self._why = why

    def compose_body(self) -> ComposeResult:
        yield Static(_esc(self._why) or "HTTPS needs a CA to sign each root's certificate, and this machine has none yet.\n\n"
                     "Load the CA this mirror already uses (its .crt and .key) — clients trust it already — "
                     "or make a new one, whose ca.crt every client then has to trust.\n\n"
                     "The CA is recorded on this machine only, never in a root.", id="ca-setup-text")

    def compose_actions(self) -> ComposeResult:
        yield Button("Cancel", id="btn-ca-cancel", compact=True)
        yield Button("Make new…", id="btn-ca-make", compact=True)
        yield Button("Load existing…", id="btn-ca-load", variant="primary", compact=True)

    @on(Button.Pressed, "#btn-ca-cancel")
    def _cancel(self) -> None:
        self.dismiss(None)

    @on(Button.Pressed, "#btn-ca-make")
    def _make(self) -> None:
        self.dismiss("make")

    @on(Button.Pressed, "#btn-ca-load")
    def _load(self) -> None:
        self.dismiss("load")


class MoveRun(RunView):
    """Moving repositories to another root: every file copied, then each
    switched; Stop before the switch leaves everything where it was."""

    TITLE = "Moving"
    RATE = "copying"
    STOP_NOTE = "stopping switches nothing; what was copied stays, and moving again picks up from there"
    UNCHANGED = "nothing was switched"

    def __init__(self, repo: str, from_root: str, to_root: str, preview):
        super().__init__(preview.copies, list(zip(preview.repos, preview.labels)))
        self._repo, self._from, self._to = repo, from_root, to_root
        self._preview = preview
        self.subtitle = f"{and_list(preview.labels)} → {to_root}"

    def received_note(self) -> str:
        return "copied — switches once everything is copied"

    def updated_note(self) -> str:
        return f"moved to {self._to}"

    def job(self, progress, stop):
        return ops.move_repo(self.app.mset, self._repo, self._to, progress=progress, stop_event=stop)

    def _done(self, result) -> None:
        for repo in self._state:
            self._state[repo] = "updated"
        self.query_one("#run-repos", Static).update(self._repo_lines())
        place = next((where(r.info.location) for r in self.app.mset.roots if r.info.name == self._to), "")
        lines = [f"[b $success]✓ moved {_esc(and_list(result.moved))} to {_esc(self._to)} ({_esc(place)})[/]",
                 f"copied {fmt_size(result.copied_bytes)} ({result.files:,} files)"]
        # The hostname routes to the new root once its nginx is recreated;
        # until the old root's is, that one keeps serving its copy.
        lines.append(f"[b $warning]! recreate nginx in {_esc(self._from)} and {_esc(self._to)}, "
                     "then tidy (t) clears the old copy[/]")
        lines += [f"[b $warning]! {_esc(n)}[/]" for n in result.notes + result.tls_notes]
        self.query_one("#run-done", Static).update("\n".join(lines))
        self.set_status("")
        self._finish()


class MoveRootPage(Page):
    """Which root a repository should live in."""

    TITLE = "Move"

    def __init__(self, label: str, current: str, roots: list[tuple[str, str]]):
        """`roots`: (name, location) — each shown with where it is, so a root
        on another machine never passes for a local one."""
        super().__init__()
        here = dict(roots).get(current)
        self.subtitle = f"{label} · now in {current}" + (f" ({where(here)})" if here else "")
        self._current, self._roots = current, roots

    def compose_body(self) -> ComposeResult:
        from mmw.tui.ui.form import ChoiceField, Form
        yield Form(ChoiceField("Root", [(f"{name} — {where(loc)}", name) for name, loc in self._roots],
                               self._current, id="move-root",
                               hint="Every kept version's files are copied there first; nothing is served "
                                    "from it until the copy is complete."))

    def on_mount(self) -> None:
        self.call_after_refresh(self.query_one("#move-root").focus)     # as ServeBundlePage's

    def compose_actions(self) -> ComposeResult:
        from mmw.tui.ui.widgets import Button
        yield Button("Cancel", id="btn-move-cancel", compact=True)
        yield Button("Move", id="btn-move-go", variant="primary", compact=True)

    @on(Button.Pressed, "#btn-move-cancel")
    def _cancel(self) -> None:
        self.dismiss(None)

    @on(Button.Pressed, "#btn-move-go")
    def _go(self) -> None:
        from textual.widgets import Select
        self.dismiss(self.query_one("#move-root", Select).value)


class _HistoryPane(Static):
    """The selected repository in full, its versions, and its hold."""

    def compose(self) -> ComposeResult:
        yield Static("", id="site-detail")
        yield Input(placeholder="find a package: the points where it changed — enter finds, esc clears",
                    id="site-find", compact=True)
        yield DataTable(cursor_type="row", zebra_stripes=True, id="site-history")
        yield Static("", id="site-point")
        with Horizontal(id="site-version-actions"):
            yield Button("Serve", id="btn-site-serve", compact=True)
            yield Button("Forward", id="btn-site-forward", compact=True)
            yield Button("Hold", id="btn-site-hold", compact=True)
            yield Button("Changes", id="btn-site-changes", compact=True)
            yield Button("Delete", id="btn-site-delete", variant="error", compact=True)
