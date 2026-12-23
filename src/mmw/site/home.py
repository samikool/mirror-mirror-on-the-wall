"""A site's home: the directory holding its state (database, settings,
lock), on the share beside the root it serves, so any machine that mounts
the share sees the same site."""
import os
import uuid
from dataclasses import dataclass
from pathlib import Path

import tomli_w
from pydantic import BaseModel, field_validator

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10
    import tomli as tomllib

from mmw.core import disk_io

SETTINGS = "site.toml"
STORE = Path(".mmw") / "store"
ROOT_HOME = Path(".mmw") / "site"            # every root is its own site: its home is here


class RootConfig(BaseModel):
    name: str
    path: Path                          # where mmw sees it (this machine's mount)
    serve_path: Path                    # where the serving host sees it (Compose mounts)


MAX_DAYS = 36500                     # a century, as `[settings] keep_points` takes: dates before year 1 don't exist
MAX_POINTS = 1_000_000


def parse_keep(value) -> int | str:
    """A history setting: a number of points (≥ 1), "all", or an age ("90d")."""
    import re
    text = str(value).strip().lower()
    if text == "all":
        return "all"
    if re.fullmatch(r"0*[1-9][0-9]{0,4}d", text) and int(text[:-1]) <= MAX_DAYS:
        return text
    if re.fullmatch(r"0*[1-9][0-9]{0,6}", text) and int(text) <= MAX_POINTS:
        return int(text)
    raise ValueError(f"keep {value!r}: a number of points (up to {MAX_POINTS:,}), all, or an age like 90d "
                     f"(up to {MAX_DAYS}d)")


def parse_lag(value) -> str | None:
    """A lag: an age ("7d") — each suite serves its newest point at least
    that old — or none (None, "none", "0d")."""
    import re
    if value is None:
        return None
    text = str(value).strip().lower()
    if text in ("none", "0d", ""):
        return None
    if re.fullmatch(r"0*[0-9]{1,5}d", text) and int(text[:-1]) <= MAX_DAYS:
        return text if int(text[:-1]) else None
    raise ValueError(f"lag {value!r}: an age like 7d (up to {MAX_DAYS}d), or none")


def _too_big(value) -> bool:
    """A number or an age over the limits, as an older mmw stored them."""
    import re
    return re.fullmatch(r"[0-9]+d?", str(value).strip().lower()) is not None and len(str(value).strip()) > 5


def lag_words(lag: str | None) -> str:
    """A lag, said: "no lag", "7 days behind"."""
    if not lag:
        return "no lag"
    n = int(lag[:-1])
    return f"{n} day{'' if n == 1 else 's'} behind"


class SiteSettings(BaseModel):
    roots: list[RootConfig]             # the first is the primary
    # History kept per suite: the newest N, "all", or an age ("90d"). Acts
    # only in Clean up — or after each apply with `auto_clean`.
    keep: int | str = "all"
    auto_clean: bool = False

    @field_validator("keep", mode="before")
    @classmethod
    def _keep_reads(cls, value):
        try:
            return parse_keep(value)
        except ValueError:
            if _too_big(value):              # stored before there was a limit: it kept everything
                return "all"
            raise
    # Serve each suite's newest point at least this old ("7d"); None: the newest.
    lag: str | None = None

    @field_validator("lag", mode="before")
    @classmethod
    def _lag_reads(cls, value):
        try:
            return parse_lag(value)
        except ValueError:
            if _too_big(value):              # stored before there was a limit: as far back as a lag goes
                return f"{MAX_DAYS}d"
            raise
    dated: bool = True                  # every held point at {base}/@YYYY-MM-DD/
    # The site's CA, by path only: mmw never copies the key, never keeps its passphrase.
    ca_cert: Path | None = None
    ca_key: Path | None = None
    # v2: the root's identity — its set (one connected-side network's roots),
    # its own name, and the names (never paths) of every root in the set.
    set_id: str | None = None
    network: str | None = None
    name: str | None = None
    members: list[str] = []
    hosts: dict[str, str] = {}          # hostname → the name of the root holding it, set-wide
    hosts_at: str = ""                  # when `hosts` was last written (the newest map wins)

    @property
    def primary(self) -> RootConfig:
        return self.roots[0]

    @property
    def root(self) -> Path:
        """The primary root's path."""
        return self.primary.path

    def root_named(self, name: str | None) -> RootConfig:
        if name is None:
            return self.primary
        for r in self.roots:
            if r.name == name:
                return r
        raise ValueError(f"no root {name!r} — this site has: {', '.join(r.name for r in self.roots)}")


def resolve_home(explicit: Path | None) -> Path:
    if explicit is not None:
        return Path(explicit)
    env = os.environ.get("MMW_SITE_HOME")
    if env:
        return Path(env)
    raise ValueError("pass --home or set MMW_SITE_HOME")


def default_home(root: Path) -> Path:
    return Path(root) / ".mmw" / "site"


def init_site(home: Path, root: Path) -> SiteSettings:
    home, root = Path(home), Path(root)
    if disk_io.ops.exists(home / SETTINGS):
        raise FileExistsError(f"{home} is already a site")
    disk_io.ops.served_dir(root)                 # nginx enters it; `.mmw` in it is left to the umask
    disk_io.ops.mkdir(home, parents=True, exist_ok=True)
    disk_io.ops.mkdir(root / STORE, parents=True, exist_ok=True)
    root = root.resolve()
    settings = SiteSettings(roots=[RootConfig(name="main", path=root, serve_path=root)])
    save_settings(home, settings)
    return settings


def save_settings(home: Path, settings: SiteSettings) -> None:
    data: dict = {"roots": [{"name": r.name, "path": str(r.path), "serve_path": str(r.serve_path)}
                            for r in settings.roots]}
    for key in ("set_id", "network", "name"):
        if getattr(settings, key) is not None:
            data[key] = getattr(settings, key)
    if settings.members:
        data["members"] = list(settings.members)
    if settings.hosts:
        data["hosts"] = dict(sorted(settings.hosts.items()))
    if settings.hosts_at:
        data["hosts_at"] = settings.hosts_at
    if settings.keep != "all":
        data["keep"] = settings.keep
    if settings.lag:
        data["lag"] = settings.lag
    if settings.auto_clean:
        data["auto_clean"] = True
    if not settings.dated:
        data["dated"] = False
    if settings.ca_cert is not None:
        data["ca_cert"], data["ca_key"] = str(settings.ca_cert), str(settings.ca_key)
    disk_io.ops.atomic_write(Path(home) / SETTINGS, tomli_w.dumps(data).encode())


def load_site(home: Path) -> SiteSettings:
    path = Path(home) / SETTINGS
    if not disk_io.ops.exists(path):
        home_ = Path(home)
        root = home_.parent.parent if home_ == root_home(home_.parent.parent) else home_
        raise FileNotFoundError(f"no site at {home} — to make one there: mmw site apply BUNDLE --root '*'={root}; "
                                "to use a mirror elsewhere: mmw site open PATH")
    data = tomllib.loads(disk_io.ops.read_text(path))
    if "keep_versions" in data:                        # before `keep`: a number was an opt-in to clean
        data.setdefault("keep", data["keep_versions"])
        data.setdefault("auto_clean", True)
        data.pop("keep_versions")
    if "root" in data and "roots" not in data:        # a site made before roots had names
        root = data.pop("root")
        data["roots"] = [{"name": "main", "path": root, "serve_path": root}]
    settings = SiteSettings.model_validate(data)
    if settings.set_id is not None:
        # A v2 root is wherever its home is mounted now: paths don't travel.
        here = Path(home).resolve().parent.parent
        r = settings.roots[0]
        moved = r.serve_path == r.path
        settings.roots[0] = r.model_copy(update={"path": here, "serve_path": here if moved else r.serve_path})
    return settings


# ── v2: every root its own site ──────────────────────────────────────────────

def root_home(root: Path) -> Path:
    return Path(root) / ROOT_HOME


def new_set_id() -> str:
    return uuid.uuid4().hex


@dataclass(frozen=True)
class RootInfo:
    location: str                       # as the user gave it (recents keep this)
    path: Path
    home: Path
    name: str
    set_id: str | None
    network: str | None
    members: tuple[str, ...]


def could_become_root(path: Path) -> bool:
    """Nothing there yet — a missing folder, an empty one, or a fresh disk
    with only lost+found — so making it a root takes nobody's files."""
    if not disk_io.ops.exists(path):
        return True
    return {p.name for p in Path(path).iterdir()} <= {"lost+found"}


def init_root(root: Path, *, name: str, set_id: str, network: str | None, serve_path: Path | None = None) -> Path:
    """Make `root` a root of set `set_id`; its home. A root of another set is refused."""
    home = root_home(root)
    if disk_io.ops.exists(home / SETTINGS):
        have = load_site(home)
        if have.set_id != set_id:
            raise ValueError(f"{root} already holds the mirror of network {have.network!r} — "
                             f"not {network!r}; pick another root")
        return home
    settings = init_site(home, root)
    r = settings.roots[0]
    if serve_path is not None:
        settings.roots[0] = r.model_copy(update={"serve_path": Path(serve_path)})
    save_settings(home, settings.model_copy(update={"set_id": set_id, "network": network, "name": name,
                                                    "members": [name]}))
    return home


def read_root(location: str) -> RootInfo | None:
    """The root at `location`, or None: no mirror there (or nothing mounted)."""
    path = Path(location).expanduser()
    home = root_home(path)
    if not disk_io.ops.exists(home / SETTINGS):
        return None
    # An interrupted adoption isn't an opened mirror yet. Keep discovery
    # (local and SSH) on the first-run path until Look/Adopt finishes it.
    if disk_io.ops.exists(home / 'adoption.json'):
        return None
    s = load_site(home)
    return RootInfo(location, path.resolve(), home, s.name or path.name, s.set_id, s.network,
                    tuple(s.members or [s.name or path.name]))


def hostnames(home: Path) -> set[str]:
    """Every hostname a root holds: the first component of its repositories' bases."""
    from mmw.site.db import SiteDB
    with SiteDB(home) as db:
        return {b.split("/", 1)[0] for st in db.repo_states() for b in st.bases
                if not db.get_meta(f"moving_in:{st.repo}")}         # a move's copy not yet its home


def keep_words(keep) -> str:
    """A keep setting, said: "the newest 3", "every point", "90 days of points"."""
    if keep == "all":
        return "every point"
    if isinstance(keep, str):
        return f"{keep[:-1]} days of points"
    return f"the newest {keep}"
