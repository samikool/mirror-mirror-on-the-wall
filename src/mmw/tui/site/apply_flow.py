"""Applying a bundle from the far-side TUI (approved flow): choose it,
review what it does to each repository, then apply and see what needs a
person."""
import json
from dataclasses import dataclass
from pathlib import Path

from rich.text import Text

from textual import on
from textual.app import ComposeResult
from textual.widgets import Label, SelectionList, Static
from textual.widgets.selection_list import Selection

from mmw.commands.site import APPLY_STOP_NOTE
from mmw.core import disk_io
from mmw.core.format import fmt_size
from mmw.tui.ui.page import Page
from mmw.tui.site.run_view import RunView, as_here
from mmw.tui.ui.widgets import Button, JumpSelectionList

RECENT = "recent-bundles.json"           # on this machine, beside its recent roots


def recent_paths() -> list[str]:
    from mmw.site.recents import state_dir
    try:
        got = json.loads(disk_io.ops.read_text(state_dir() / RECENT))
        return [p for p in got if isinstance(p, str)] if isinstance(got, list) else []
    except (OSError, ValueError):
        return []


def remember(path: str) -> None:
    from mmw.site.recents import state_dir
    paths = [path] + [p for p in recent_paths() if p != path]
    try:
        disk_io.ops.mkdir(state_dir(), parents=True, exist_ok=True)
        disk_io.ops.write_text(state_dir() / RECENT, json.dumps(paths[:5]))
    except OSError:
        pass                               # a convenience, never a failure


@dataclass(frozen=True)
class ApplyChoice:
    src: str
    only: frozenset[str]
    total_bytes: int = 0
    labels: tuple = ()          # (repo, label) of every repository the bundle changes
    forward: frozenset[str] = frozenset()   # held repositories ticked: serve their new version
    place: dict | None = None               # new hostname → root location (None: the first root here)
    sizes: tuple = ()                       # (repo, bytes) from the manifest, for each row's progress
    deploy: frozenset[str] = frozenset()    # another network's repositories to deploy here


def _on(stamp: str | None, none: str) -> str:
    from mmw.site.versionref import day
    return day(stamp) if stamp else none


def _row_text(r, location: str) -> str:
    """A repository the bundle changes, and the root it lands in — on which
    machine, for one over ssh."""
    from mmw.tui.site.home import where
    dates = {}
    for suite, date in getattr(r, "point_dates", ()):
        dates.setdefault(suite, []).append(_on(date, "?"))
    ranges = "; ".join(f"{suite}: " + (min(ds) if min(ds) == max(ds) else f"{min(ds)} to {max(ds)}")
                       for suite, ds in sorted(dates.items()))
    detail = f" · {ranges}" if ranges else ""
    changes = getattr(r, "changes", ())
    if changes:
        detail += " · " + "; ".join(changes)
    if getattr(r, "points", None) is not None:          # another far side's points (format 3)
        return (f"{r.label}  +{r.points} point(s){detail}  ·  {r.files_sent:,} files  "
                f"{fmt_size(r.bytes_sent)}  ·  {where(location)}")
    return (f"{r.label}  {_on(r.serving_date, 'new')} → {_on(r.to_date, '?')}  ·  {r.files_sent:,} files  "
            f"{fmt_size(r.bytes_sent)}  ·  {where(location)}")


class ApplyReviewPage(Page):
    """Step 1: every repository the bundle brings, ticked unless held."""

    TITLE = "Apply"
    HELP = ("Import the listed points. Ticked repositories serve their newest complete points; pins stay in control.\n"
            "Older points are stored; rollback and removing retained points are explicit site actions.\n"
            "Unticked and held repositories store arrivals and keep serving their current points.")

    def __init__(self, plan, src: str, lines: tuple[str, ...] = (), foreign: bool = False,
                 picked: "frozenset[str] | None" = None, back: "dict[str, str] | None" = None, older: bool = False):
        """`picked`: what was ticked on the placing page (None: there was
        none). `back`: repositories held back, → their root, which isn't here. `older`: than
        its network's newest bundle here (`lines` says so)."""
        super().__init__()
        self._older = older
        self._picked, self._back = picked, dict(back or {})
        self._foreign = foreign
        self._plan, self._src = plan, src
        self._lines = tuple(lines)              # what applying another network's bundle would say (dry run too)
        self.subtitle = f"{Path(src).name} · {plan.network} → {plan.created}"
        self._changed = [r for r in plan.rows if not r.unchanged]

    def _ticked(self, r) -> bool:
        return not r.held and r.repo not in self._back and (self._picked is None or r.repo in self._picked)

    def _line(self, r) -> str:
        if r.repo in self._back:
            return f"{r.label}  held back — its root {self._back[r.repo]} isn't here"
        mset = getattr(self.app, "mset", None)          # none in a bare harness: the path as it is
        where_is = {str(x.info.path): x.info.location for x in (mset.roots if mset else [])}
        return _row_text(r, where_is.get(str(r.root), str(r.root)))

    def compose_body(self) -> ComposeResult:
        yield JumpSelectionList(*[Selection(Text(self._line(r)), r.repo, self._ticked(r), disabled=r.repo in self._back)
                                  for r in self._changed],
                                id="review-repos", compact=True)
        for r in self._plan.rows:
            if r.unchanged:
                yield Label(f"[dim]  {escape_markup(r.label)}  already at {_on(r.serving_date, 'it')}[/]")
        if self._lines:
            yield Static("\n".join(self._lines), id="review-foreign", markup=False)
        picked = {r.repo for r in self._changed if self._ticked(r)}
        yield Static(self._notes(picked), id="review-notes")
        yield Static(self._totals(), id="review-totals")

    def compose_actions(self) -> ComposeResult:
        yield Button("Cancel", id="btn-review-cancel", compact=True)
        yield Button("Apply", id="btn-review-go", variant="primary", compact=True)

    def on_mount(self) -> None:
        self.query_one("#review-repos").focus()

    @on(SelectionList.SelectedChanged, "#review-repos")
    def _update(self, _event=None) -> None:
        picked = set(self.query_one("#review-repos", SelectionList).selected)
        self.query_one("#review-notes", Static).update(self._notes(picked))

    def _notes(self, picked: set[str]) -> Text:
        notes = [f"⚠ {r.label}: {problem}" for r in self._plan.rows for problem in r.problems]
        for r in self._changed:
            if r.repo in self._back:
                continue
            serving = _on(r.serving_date, "nothing")
            if r.held and r.repo not in picked:
                notes.append(f"◐ {r.label}: held at {serving}. {_on(r.to_date, 'What it brings')} is stored "
                             f"either way; it keeps serving {serving}.")
            elif r.repo not in picked:
                notes.append(f"◐ {r.label}: stored and held — keeps serving {serving}.")
        return Text("\n".join(notes), style="yellow")

    def _totals(self) -> str:
        sent = sum(r.bytes_sent for r in self._changed)
        if self._foreign:                        # another network's: the line above the notes says why
            return (f"not applied: this network's nginx setup, settings and keys (but a deployed repository's own)\n"
                    f"{fmt_size(self._plan.bytes)} to read · {fmt_size(sent)} for the repositories")
        if self._older:                          # what the newer one said of the network stays
            return ("not applied: its keys, nginx setup and network files (a newer bundle's are here)\n"
                    f"{fmt_size(self._plan.bytes)} to read · {fmt_size(sent)} for the repositories")
        return (f"always applied: keys · nginx setup · {self._plan.network_files} network file(s)\n"
                f"{fmt_size(self._plan.bytes)} to read · {fmt_size(sent)} for the repositories")

    @on(Button.Pressed, "#btn-review-cancel")
    def _cancel(self) -> None:
        self.dismiss(None)

    @on(Button.Pressed, "#btn-review-go")
    def _go(self) -> None:
        picked = frozenset(self.query_one("#review-repos", SelectionList).selected)
        held = {r.repo for r in self._changed if r.held}
        self.dismiss(ApplyChoice(self._src, picked, self._plan.bytes,
                                 tuple((r.repo, r.label) for r in self._changed), picked & held,
                                 sizes=tuple((r.repo, r.bytes_sent) for r in self._changed)))


class DeployPage(Page):
    """Another network's bundle: its repositories this mirror doesn't hold.
    Unticked, they are skipped; ticked, they are placed and deployed here."""

    TITLE = "Another network's bundle"
    HELP = ("This bundle was made for another network. The repositories this mirror\n"
            "holds take its history; its nginx, settings and TLS stay out.\n"
            "Tick a repository below to deploy it here as well.")

    def __init__(self, network: str, not_here: dict[str, str], full: bool = True):
        super().__init__()
        self._not_here, self._network, self._full = not_here, network, full
        self.subtitle = f"from network {network}"

    def compose_body(self) -> ComposeResult:
        yield Label(f"Not mirrored here ({len(self._not_here)}): tick to deploy")
        if not self._full:
            yield Label("This bundle has only what its own far side lacks, so a repository ticked here may stay "
                        f"incomplete. One with every file: mmw bundle -n {self._network} --full", id="deploy-delta",
                        markup=False)
        yield JumpSelectionList(*[Selection(Text(label), key, False)
                                  for key, label in sorted(self._not_here.items(), key=lambda kv: kv[1])],
                                id="deploy-repos", compact=True)

    def compose_actions(self) -> ComposeResult:
        yield Button("Cancel", id="btn-deploy-cancel", compact=True)
        yield Button("Continue", id="btn-deploy-go", variant="primary", compact=True)

    def on_mount(self) -> None:
        self.query_one("#deploy-repos").focus()

    @on(Button.Pressed, "#btn-deploy-cancel")
    def _cancel(self) -> None:
        self.dismiss(None)

    @on(Button.Pressed, "#btn-deploy-go")
    def _go(self) -> None:
        self.dismiss(frozenset(self.query_one("#deploy-repos", SelectionList).selected))


class ApplyRun(RunView):
    """Steps 2 and 3: the bundle arriving, each repository switching, and
    then what was done and what needs a person."""

    TITLE = "Applying"
    STOP_NOTE = APPLY_STOP_NOTE
    UNCHANGED = "the mirror is unchanged"       # apply checks everything before changing anything

    def __init__(self, choice: ApplyChoice):
        super().__init__(choice.total_bytes, list(choice.labels), dict(choice.sizes))
        self._choice = choice
        self.subtitle = Path(choice.src).name
        self._anyway: set[str] = set()          # empty former roots the person said to apply into

    def job(self, progress, stop):
        from mmw.site.apply import apply_to_set, nginx_steps
        mset = self.app.mset
        place = self._choice.place
        if place is None:
            place = {"*": mset.roots[0].info.location} if mset is not None else {}
        result = apply_to_set(mset, self._choice.src, place=place, apply_anyway=self._anyway,
                              only=set(self._choice.only), forward=set(self._choice.forward),
                              deploy=set(self._choice.deploy),
                              progress=progress, stop_event=stop, say=lambda *a: None)
        return result.merged(), nginx_steps(result)

    def handled(self, e: Exception) -> bool:
        from mmw.site.apply import MaybeUnmounted
        if isinstance(e, MaybeUnmounted):
            self.app.call_from_thread(self._ask_anyway, e)
            return True
        return False

    def _ask_anyway(self, e) -> None:
        """A former root that's empty now may be an unmounted share: asked, never assumed."""
        from mmw.tui.ui.dialog import ConfirmDialog

        def answered(ok) -> None:
            if ok:
                self._anyway |= set(e.locations)
                self._run()
            else:
                self._failed(str(e))
        self.app.push_screen(ConfirmDialog("Apply anyway?", escape_markup(str(e)), confirm_label="Apply anyway",
                                           confirm_variant="warning", cancel_variant="default"), answered)

    def job_done(self, outcome) -> None:
        self._done(*outcome)

    def _done(self, result, steps=()) -> None:
        for repo in result.updated:
            self._state[repo] = "updated"
        for repo in result.stored_held:
            self._state[repo] = "stored · held"
        for repo in getattr(result, "incomplete", {}):
            if repo not in result.updated:
                self._state[repo] = "stored · incomplete"
        for repo in result.refused:
            self._state[repo] = "refused"
        for repo in result.stopped:
            self._state[repo] = "not switched (stopped) · held"
        for repo, state in self._state.items():
            if state in ("waiting", "received", "receiving"):
                self._state[repo] = "unchanged"
        for repo, suites in getattr(result, "refused_suites", {}).items():
            if repo not in result.refused:              # the rest of it went on
                n = len(suites)
                self._state[repo] = f"{self._state.get(repo, 'unchanged')} · {n} suite{'s' * (n != 1)} refused"
        self.query_one("#run-repos", Static).update(self._repo_lines())
        if result.stopped:
            n = len(result.stopped)
            lines = [f"[b $warning]◐ stopped part-way through {result.created}: {len(result.updated)} switched; "
                     f"{n} repositor{'y' if n == 1 else 'ies'} not switched — stored and held, still serving "
                     "what they did (forward them, f in Repositories, to serve the new points)[/]"]
        else:
            lines = [f"[b $success]✓ applied {result.created}[/]"]
        lines += [escape_markup(as_here(self.app, line)) for line in result.lines]
        lines += [f"[b $warning]! {escape_markup(as_here(self.app, a))}[/]" for a in result.actions]
        for name, verb, cmds in steps:
            lines.append(f"[b $warning]! {verb} nginx in {escape_markup(name)} on the serving host:[/]")
            lines += [f"    {escape_markup(c)}" for c in cmds]
        self.query_one("#run-done", Static).update("\n".join(lines))
        self.set_status("")
        self._finish()


def escape_markup(text: str) -> str:
    from mmw.tui.ui.markup import escape
    return escape(text)
