"""`PathPickPage` — browsing for a path instead of typing it.

Every path this TUI asks for lives somewhere the user has to go and look, and a
typo surfaces only as "no key files found". These drive the modal headlessly.
"""
import asyncio
import gc
import warnings

import pytest
from textual.app import App, ComposeResult
from textual.widgets import Button, DirectoryTree, Input, Label

from mmw.tui.path_pick import PathPickPage, _FilteredTree, _resolve_start
from waiting import settle, until


class _Harness(App):
    def __init__(self, screen):
        super().__init__()
        self._screen = screen
        self.result = "unset"

    def compose(self) -> ComposeResult:
        yield from ()

    def on_mount(self):
        self.push_screen(self._screen, lambda r: setattr(self, "result", r))


async def _settle(pilot, tries: int = 30):
    """Until no work is in flight — see tests/waiting.py. The count is ignored."""
    await settle(pilot)


def _run(scenario):
    asyncio.run(scenario())


def _tree(tmp_path):
    (tmp_path / "keys" / "nested").mkdir(parents=True)
    (tmp_path / "keys" / "a.gpg").write_text("x")
    (tmp_path / ".hidden").mkdir()
    (tmp_path / "notes.txt").write_text("x")
    (tmp_path / "b.sources").write_text("x")
    return tmp_path


# ── where it opens ───────────────────────────────────────────────────────────

def test_a_directory_start_roots_there(tmp_path):
    root, selected = _resolve_start(str(tmp_path))
    assert root == tmp_path and selected == tmp_path


def test_a_file_start_roots_at_its_parent(tmp_path):
    f = tmp_path / "x.sources"
    f.write_text("x")
    root, selected = _resolve_start(str(f))
    assert root == tmp_path and selected == f


def test_a_nonexistent_start_still_opens_somewhere(tmp_path):
    """An empty tree with no way forward is worse than the wrong directory."""
    root, _ = _resolve_start(str(tmp_path / "nope"))
    assert root.is_dir()


# ── browsing ─────────────────────────────────────────────────────────────────

def test_directories_are_shown_and_dotfiles_are_not(tmp_path):
    _tree(tmp_path)

    async def scenario():
        app = _Harness(PathPickPage("Pick", start=str(tmp_path)))
        async with app.run_test() as pilot:
            await _settle(pilot)
            names = [str(n.label) for n in app.screen.query_one(DirectoryTree).root.children]

        assert "keys" in names
        assert ".hidden" not in names
        assert "notes.txt" not in names, "dirs_only hides files"

    _run(scenario)


def test_files_of_interest_are_shown_when_asked(tmp_path):
    _tree(tmp_path)

    async def scenario():
        app = _Harness(PathPickPage(
            "Pick", start=str(tmp_path), dirs_only=False, suffixes=(".sources",)))
        async with app.run_test() as pilot:
            await _settle(pilot)
            names = [str(n.label) for n in app.screen.query_one(DirectoryTree).root.children]

        assert "b.sources" in names and "keys" in names
        assert "notes.txt" not in names, "a suffix filter still applies"

    _run(scenario)


def test_typing_a_path_reroots_the_tree(tmp_path):
    _tree(tmp_path)

    async def scenario():
        app = _Harness(PathPickPage("Pick", start=str(tmp_path)))
        async with app.run_test() as pilot:
            await _settle(pilot)
            inp = app.screen.query_one("#path-input", Input)
            inp.value = str(tmp_path / "keys")
            await pilot.pause()
            inp.post_message(Input.Submitted(inp, inp.value))
            await _settle(pilot)

            tree = app.screen.query_one(DirectoryTree)
            assert tree.path == tmp_path / "keys"
            assert "nested" in [str(n.label) for n in tree.root.children]

    _run(scenario)


def test_a_typed_path_that_does_not_exist_is_reported_not_crashed(tmp_path):
    async def scenario():
        app = _Harness(PathPickPage("Pick", start=str(tmp_path)))
        async with app.run_test() as pilot:
            await _settle(pilot)
            inp = app.screen.query_one("#path-input", Input)
            inp.value = str(tmp_path / "nope")
            inp.post_message(Input.Submitted(inp, inp.value))
            await _settle(pilot)

            assert "does not exist" in str(app.screen.query_one("#path-status", Label).render())
            assert app.screen.query_one(DirectoryTree).path == tmp_path

    _run(scenario)


def test_up_reroots_to_the_parent(tmp_path):
    _tree(tmp_path)

    async def scenario():
        app = _Harness(PathPickPage("Pick", start=str(tmp_path / "keys")))
        async with app.run_test() as pilot:
            await _settle(pilot)
            app.screen.query_one("#btn-up", Button).press()
            await _settle(pilot)

            assert app.screen.query_one(DirectoryTree).path == tmp_path.resolve()

    _run(scenario)


# ── result ───────────────────────────────────────────────────────────────────

def test_use_this_returns_the_current_path(tmp_path):
    _tree(tmp_path)

    async def scenario():
        app = _Harness(PathPickPage("Pick", start=str(tmp_path)))
        async with app.run_test() as pilot:
            await _settle(pilot)
            app.screen.query_one("#path-input", Input).value = str(tmp_path / "keys")
            app.screen.query_one("#btn-use", Button).press()
            await _settle(pilot)

        assert app.result == str(tmp_path / "keys")

    _run(scenario)


def test_use_this_on_a_file_returns_its_directory_in_dirs_only_mode(tmp_path):
    _tree(tmp_path)

    async def scenario():
        app = _Harness(PathPickPage("Pick", start=str(tmp_path)))
        async with app.run_test() as pilot:
            await _settle(pilot)
            app.screen.query_one("#path-input", Input).value = str(tmp_path / "notes.txt")
            app.screen.query_one("#btn-use", Button).press()
            await _settle(pilot)

        assert app.result == str(tmp_path)

    _run(scenario)


def test_cancelling_returns_none(tmp_path):
    async def scenario():
        app = _Harness(PathPickPage("Pick", start=str(tmp_path)))
        async with app.run_test() as pilot:
            await _settle(pilot)
            app.screen.query_one("#btn-cancel", Button).press()
            await _settle(pilot)

        assert app.result is None

    _run(scenario)


def test_path_pick_page_is_a_page():
    from mmw.tui.path_pick import PathPickPage
    from mmw.tui.ui.page import Page
    assert issubclass(PathPickPage, Page) and PathPickPage.SCROLLS is False


# ── a place that isn't a local folder yet: Add root ─────────────────────────

def _pick(tmp_path, typed, *, enter=False, **kw):
    async def scenario():
        app = _Harness(PathPickPage("Add a root", start=str(tmp_path), **kw))
        async with app.run_test() as pilot:
            await _settle(pilot)
            box = app.screen.query_one("#path-input", Input)
            box.value = typed
            if enter:
                box.focus()                  # where a person types it
                await pilot.press("enter")
                await _settle(pilot)
            if app.result == "unset":
                app.screen.query_one("#btn-use", Button).press()
                await _settle(pilot)
            status = str(app.screen.query_one("#path-status", Label).render()) if app.result == "unset" else ""
            return app.result, status
    return asyncio.run(scenario())


def test_an_ssh_location_is_taken_as_typed_when_remote_is_allowed(tmp_path):
    for enter in (False, True):
        result, _ = _pick(tmp_path, "sam-server-remote:/12-tb/mirrors", enter=enter, remote=True, new=True)
        assert result == "sam-server-remote:/12-tb/mirrors", enter


def test_an_ssh_location_is_refused_where_only_local_paths_make_sense(tmp_path):
    result, status = _pick(tmp_path, "sam-server-remote:/12-tb/mirrors")
    assert result == "unset" and "does not exist" in status


def test_a_new_folder_is_taken_when_new_is_allowed(tmp_path):
    result, _ = _pick(tmp_path, str(tmp_path / "fresh"), remote=True, new=True)
    assert result == str(tmp_path / "fresh")
    result, status = _pick(tmp_path, str(tmp_path / "no" / "such" / "place"), remote=True, new=True)
    assert result == "unset" and "no/such" in status            # its parent has to be there


def test_closing_straight_after_opening_never_trips_on_the_tree(tmp_path):
    # The tree reports highlights for a moment after mounting; Esc in that
    # moment used to meet a page with no path box left.
    root = _tree(tmp_path)

    async def scenario():
        for _ in range(5):
            app = _Harness(PathPickPage("Pick", start=str(root)))
            async with app.run_test() as pilot:
                app.screen.dismiss(None)
                await _settle(pilot)
                assert app.result is None
    _run(scenario)


def test_late_tree_highlight_preserves_a_typed_file_path(tmp_path):
    """A load finishing after typing must not replace the user's path."""
    from types import SimpleNamespace
    bundle = tmp_path / 'chosen.tar'
    bundle.write_bytes(b'bundle')

    async def scenario():
        page = PathPickPage('Choose bundle', start=str(tmp_path), dirs_only=False)
        app = _Harness(page)
        async with app.run_test() as pilot:
            await _settle(pilot)
            box = page.query_one('#path-input', Input)
            box.value = str(bundle)
            page._highlighted(SimpleNamespace(node=SimpleNamespace(
                data=SimpleNamespace(path=tmp_path))))
            assert box.value == str(bundle)
            page.query_one('#btn-use', Button).press()
            await _settle(pilot)
        return app.result

    assert asyncio.run(scenario()) == str(bundle)


def test_on_mount_with_its_tree_gone_never_fails(tmp_path):
    """A flow can dismiss the picker as it is pushed: its on_mount then runs
    with the tree already removed, and must not raise (seen in CI:
    NoMatches '#path-tree' on PathPickPage)."""
    page = PathPickPage("Pick", start=str(tmp_path))

    async def scenario():
        app = _Harness(page)
        async with app.run_test(size=(100, 30)) as pilot:
            await _settle(pilot)
            await page.query_one("#path-tree", DirectoryTree).remove()
            page.on_mount()
    asyncio.run(scenario())


def _never_awaited(run) -> list[str]:
    """What `run()` left as never-awaited coroutines. The warning comes when
    a coroutine is collected, so collect before reading."""
    with warnings.catch_warnings(record=True) as seen:
        warnings.simplefilter("always")
        run()
        gc.collect()
    return [str(w.message) for w in seen if "never awaited" in str(w.message)]


@pytest.mark.filterwarnings("error::RuntimeWarning")
def test_dismissed_as_it_is_pushed_never_fails(tmp_path):
    """Add… then Esc at once: the picker leaves every screen stack before
    its message loop runs, and its queued ScreenResume must not then look
    for the breadcrumb its teardown removed (seen in CI on 3.10:
    NoMatches '#breadcrumb' on PathPickPage) — nor leave its tree's first
    load as a coroutine never awaited."""
    page = PathPickPage("Pick", start=str(tmp_path))

    class Gone(App):
        result = "unset"

        def on_mount(self):
            self.push_screen(page, lambda r: setattr(self, "result", r))
            page.dismiss(None)               # before the page has processed anything

    async def scenario():
        app = Gone()
        async with app.run_test(size=(100, 30)) as pilot:
            await settle(pilot)
            assert page not in app.screen_stack
        return app.result
    got = []
    assert _never_awaited(lambda: got.append(asyncio.run(scenario()))) == []
    assert got == [None]


@pytest.mark.filterwarnings("error::RuntimeWarning")
def test_a_tree_that_never_runs_leaves_nothing_unawaited(tmp_path):
    """Built and dropped without mounting (the picker's compose, then gone):
    its first load waits for a mount that never comes — no coroutine is made."""
    assert _never_awaited(lambda: _FilteredTree(tmp_path, dirs_only=True, suffixes=())) == []


def test_a_mounted_tree_still_loads_its_path(tmp_path):
    """The first load, put off until mount, still happens."""
    _tree(tmp_path)
    page = PathPickPage("Pick", start=str(tmp_path))

    async def scenario():
        app = _Harness(page)
        async with app.run_test(size=(100, 30)) as pilot:
            tree = page.query_one("#path-tree", DirectoryTree)
            await until(pilot, lambda: [str(n.label) for n in tree.root.children] == ["keys"])
    asyncio.run(scenario())


def test_textual_still_keeps_screen_stacks_where_the_page_guard_reads_them(tmp_path):
    """`Page._on_a_stack` reads Textual's private `App._screen_stacks`. If an
    upgrade renamed it, the guard would quietly assume every page is on a
    stack and the race above would be back: fail here instead."""
    page = PathPickPage("Pick", start=str(tmp_path))

    async def scenario():
        app = _Harness(page)
        async with app.run_test(size=(100, 30)) as pilot:
            await settle(pilot)
            stacks = app._screen_stacks
            assert isinstance(stacks, dict)
            assert page in stacks[app.current_mode] and page._on_a_stack()
            page.dismiss(None)
            await until(pilot, lambda: page not in app.screen_stack)
            assert not page._on_a_stack()
    asyncio.run(scenario())
