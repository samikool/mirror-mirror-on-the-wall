"""`mmw settings` — the `[settings]` of mmw.toml, as the TUI's Settings page shows them."""
from pathlib import Path

from mmw.commands.common import eprint, load_config_or_none
from mmw.core import config
from mmw.core.words import words


def changed(cfg, **changes):
    """`cfg` with these settings; the one way the CLI and the TUI change them."""
    if "keep_points" in changes:
        from mmw.commands.retention import configure
        cfg = configure(cfg, keep=changes.pop("keep_points"))
    settings = cfg.settings
    if "mirror_dir" in changes and "database" not in changes:
        settings = settings.with_mirror_dir(changes.pop("mirror_dir"))
    return cfg.model_copy(update={"settings": settings.model_copy(update=changes)})


def theme_names(cfg_dir: Path) -> list[str]:
    from textual.theme import BUILTIN_THEMES

    from mmw.tui.theme import MMW_THEMES, THEMES_DIRNAME, load_custom_themes
    custom, _problems = load_custom_themes(Path(cfg_dir) / THEMES_DIRNAME)
    return list(dict.fromkeys([*(t.name for t in (*MMW_THEMES, *custom)), *sorted(BUILTIN_THEMES)]))


def run(cfg_dir: Path, **given) -> int:
    """Show them, or change those `given`."""
    cfg = load_config_or_none(cfg_dir)
    if cfg is None:
        return 1
    given = {k: v for k, v in given.items() if v is not None}
    if given:
        try:
            if "theme" in given and given["theme"] not in (names := theme_names(cfg_dir)):
                raise ValueError(f"no theme {given['theme']!r} — there is: {', '.join(names)}")
            if "mirror_dir" in given:
                given["mirror_dir"] = Path(given["mirror_dir"]).expanduser()
            new = changed(cfg, **given)
            config.save(new, cfg_dir)
        except (ValueError, OSError) as e:
            eprint(f"Not saved: {words(e)}")
            return 1
        if new.settings.mirror_dir != cfg.settings.mirror_dir:
            print(f"The pool directory is now {new.settings.mirror_dir} — nothing was moved.")
        cfg = new
    s = cfg.settings
    for label, value, how in (
            ("Pool directory", s.mirror_dir, "--mirror-dir"), ("Database", s.database, "mmw move-database"),
            ("Parallel downloads", s.max_connections, "--max-connections"),
            ("Disk link threads", s.disk_write_threads, "--disk-write-threads"),
            ("Disk read threads", s.disk_read_threads, "--disk-read-threads"),
            ("Disk read-ahead", f"{s.disk_readahead} files", "--disk-readahead"),
            ("Points to keep", s.keep_points, "mmw keep"),
            ("Check for updates", "yes" if s.update_check else "no", "--update-check"),
            ("Theme", s.theme, "--theme")):
        print(f"  {label:<20} {str(value):<40} {how}")
    return 0
