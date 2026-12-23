"""`ThemedApp` — an App wired to mmw's stylesheet and themes.

`MmwApp` is one; component tests use it directly so they render with the real
stylesheet and real colour roles rather than Textual's defaults.
"""
from pathlib import Path

from textual.app import App

from mmw.core import config
from mmw.core.config import DEFAULT_THEME
from mmw.tui.theme import MMW_THEMES, THEMES_DIRNAME, load_custom_themes, role_defaults

STYLESHEET = Path(__file__).resolve().parent.parent / "mmw.tcss"


class ThemedApp(App):
    CSS_PATH = str(STYLESHEET)
    HAS_SECTIONS = False    # a SectionedApp: pages show the section sidebar
    # A bare host of a SyncView / TransferView (a component test) finds the
    # view here; a SectionedApp keeps them in its `jobs` instead.
    active_transfer = None
    active_sync = None

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for theme in MMW_THEMES:
            self.register_theme(theme)
        self.theme = DEFAULT_THEME

    def notify(self, message: str, *, title: str = "", severity="information", timeout: float | None = None,
               markup: bool = True) -> None:
        """A toast's words are shown as they are: names, paths and other
        programs' messages, where a `[/x]` read as markup would end the app."""
        super().notify(message, title=title, severity=severity, timeout=timeout, markup=False)

    def get_theme_variable_defaults(self) -> dict[str, str]:
        # Re-evaluated on every theme change, so the roles follow the theme.
        return role_defaults(self.current_theme)

    def apply_config_theme(self, cfg: config.Config, cfg_dir: Path) -> list[str]:
        """Register `cfg_dir/themes/*.toml` and apply the configured theme.

        Returns the notes to show the user. Reads files, so call it from
        __init__ (before the event loop exists), never from a handler."""
        custom, problems = load_custom_themes(cfg_dir / THEMES_DIRNAME)
        for theme in custom:
            self.register_theme(theme)
        notes = [f"Theme file skipped — {p}" for p in problems]
        wanted = cfg.settings.theme
        if wanted in self.available_themes:
            self.theme = wanted
        else:
            notes.append(f"Theme {wanted!r} not found — showing {DEFAULT_THEME!r}. "
                         "mmw.toml is unchanged.")
        return notes
