"""The apps' sections, in sidebar order. Each is a Textual mode of `MmwApp` (or `SiteApp`)."""
from typing import NamedTuple


class Section(NamedTuple):
    mode: str
    label: str
    key: str   # app-level shortcut; Inputs consume digits first, so typing is safe


SECTIONS = (
    Section("repositories", "Sources", "1"),
    Section("networks", "Networks", "2"),
    Section("sync", "Sync", "3"),
    Section("publish", "Publish", "4"),
    Section("settings", "Settings", "5"),
)
SECTION_MODES = tuple(s.mode for s in SECTIONS)

# `mmw site manage`: the far side's sections, each a mode of `SiteApp`.
SITE_SECTIONS = (
    Section("repositories", "Repositories", "1"),
    Section("bundles", "Bundles", "2"),
    Section("mirror", "Mirror", "3"),
    Section("serving", "Serving", "4"),
    Section("activity", "Activity", "5"),
    Section("settings", "Settings", "6"),
)
