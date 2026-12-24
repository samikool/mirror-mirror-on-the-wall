"""Which repository here an arriving one is — by content, not by URL.

An arriving repository is one already here when its key differs only by
scheme, when it is served at the same bases, or when it carries a Release
identical to one already held (the same bytes: the same archive, wherever it
was fetched from). It is then applied under the key it has here, and that is
remembered (`db.ALIAS`): the next bundle may hold only newer Releases. A tree
adopted from apply.py (`adopted:<base>`) is claimed and renamed by the
bundle instead, as before. Sharing only Origin, Label and codename — as
archive.ubuntu.com and ports.ubuntu.com do — is said, never merged; sharing
only a suite's name says nothing (Ubuntu and Docker both have a noble).
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field, replace

ADOPTED = "adopted:"


@dataclass
class Known:
    key: str
    label: str
    bases: list[str]
    idents: set[str] = field(default_factory=set)
    fields: set[tuple[str, str, str]] = field(default_factory=set)
    aliases: set[str] = field(default_factory=set)             # other keys it arrived under before


@dataclass
class Matches:
    mapping: dict[str, str] = field(default_factory=dict)      # arriving key → the key it has here
    rebase: dict[str, tuple[str, str]] = field(default_factory=dict)  # arriving key → (its base, ours)
    adopted: set[str] = field(default_factory=set)             # arriving keys that claim an adopted tree
    lines: list[str] = field(default_factory=list)


def _fields(origin, label, name) -> tuple[str, str, str] | None:
    return (origin or "", label or "", name) if name else None


def known_from_db(db) -> list[Known]:
    out = []
    for st in db.repo_states():
        k = Known(st.repo, st.label, list(st.bases), aliases=set(st.aliases))
        for t in db.tracks(st.repo):
            if f := _fields(t.origin, t.label, t.codename or t.suite):
                k.fields.add(f)
            k.idents |= {p.ident for p in db.points(t.id, stubs=True)}
        out.append(k)
    return out


def known_from_set(mset) -> list[Known]:
    from mmw.site import ops
    roots = {r.info.name: r for r in mset.roots}
    out = []
    for name, st in ops.set_status(mset):
        k = Known(st.repo, st.label, list(st.bases), aliases=set(st.aliases))
        try:
            history = roots[name].history(st.repo)
        except Exception:  # noqa: BLE001 — an unreadable history still matches by key and bases
            history = []
        for t, points in history:
            if f := _fields(t.origin, t.label, t.codename or t.suite):
                k.fields.add(f)
            k.idents |= {p.ident for p, *_rest in points}
        out.append(k)
    return out


def _incoming(header) -> dict[str, dict]:
    """key → {label, bases, idents, fields} of what the bundle carries."""
    out = {}
    if header.format == 3:
        for key, meta in (header.points or {}).items():
            pts = meta.get("points") or []
            out[key] = {"label": meta["label"], "bases": list(meta["bases"]),
                        "idents": {p["ident"] for p in pts},
                        "fields": {f for p in pts if (f := _fields((p.get("fields") or {}).get("Origin"),
                                                                    (p.get("fields") or {}).get("Label"),
                                                                    (p.get("fields") or {}).get("Codename")
                                                                    or (p.get("fields") or {}).get("Suite")))}}
    else:
        for key, meta in (header.repos or {}).items():
            out[key] = {"label": meta["label"], "bases": list(meta.get("bases") or []), "idents": set(),
                        "fields": set()}
    return out


def _under(mine: list[str], theirs: list[str]) -> bool:
    """Every one of `theirs` is one of `mine` or lies under one."""
    return bool(theirs) and all(any(b == m or b.startswith(m + "/") for m in mine) for b in theirs)


def match(known: list[Known], header, *, foreign: bool = False) -> Matches:
    """`foreign`: another network's bundle — it adds history to what is
    here and never moves it: a repository it brings from another host is
    re-based onto the base it is served at here. So does a far side's
    history, whoever sends it: only a network's own selection moves its host,
    and not back to an address merged away here (`site merge` chose the other)."""
    from mmw.core.repos import repository_identity, same_release_identity
    out = Matches()
    keys = {k.key for k in known}
    arriving = _incoming(header)
    foreign = foreign or (header.format == 3 and not header.selection)
    for key, inc in sorted(arriving.items()):
        if key in keys:
            # Its own key, at an address it was moved from here: with no Release in common
            # to move it back by (`_rebase_to`), what comes goes where it is served.
            # (Only one known by its URL: PyPI's and VS Code's hosts are what they are.)
            k = next(k for k in known if k.key == key)
            if ("://" in key and not key.startswith(ADOPTED) and len(k.bases) == len(inc["bases"]) == 1 and k.bases != inc["bases"]
                    and k.idents and not same_release_identity(k.idents, inc["idents"])):
                out.mapping[key], out.rebase[key] = key, (inc["bases"][0], k.bases[0])
                out.lines.append(f"{k.label} stays served at {k.bases[0]} here")
            continue
        same, why = None, ""
        for k in known:
            if key in k.aliases:
                same, why = k, "matched before"
            elif not k.key.startswith(ADOPTED) and repository_identity(k.key) == repository_identity(key):
                same, why = k, "the same repository by another URL scheme"
            elif sorted(k.bases) == sorted(inc["bases"]) or (k.key.startswith(ADOPTED) and _under(inc["bases"], k.bases)):
                same, why = k, f"served at {', '.join(k.bases)} here"
            elif same_release_identity(k.idents, inc["idents"]):
                same, why = k, "it holds an identical Release"
            if same is not None:
                break
        if same is None:
            alike = {f for f in inc["fields"] if f[0]}          # an Origin nobody named tells nothing
            look = next((k for k in known if k.fields & alike), None)
            if look is not None:
                origin, _label, name = sorted(look.fields & alike)[0]
                first = "deploy it here (--deploy), then" if foreign else "run"
                out.lines.append(f"{inc['label']} looks like {look.label} (same {origin} {name}) — if it is one "
                                 f"repository, {first}: mmw site merge '{look.label}' '{inc['label']}'")
            continue
        if same.key.startswith(ADOPTED):
            out.adopted.add(key)                     # the bundle claims it as it applies
            continue
        if same.key in arriving or same.key in out.mapping.values():
            out.lines.append(f"{inc['label']} is the same archive as {same.label}, which this bundle brings too "
                             f"— applied on its own: mmw site merge '{inc['label']}' '{same.label}'")
            continue
        if (foreign or key in same.aliases) and sorted(same.bases) != sorted(inc["bases"]):
            if header.format != 3 or len(same.bases) != 1 or len(inc["bases"]) != 1:
                out.lines.append(f"{inc['label']} looks like {same.label} ({why}) but is served elsewhere — "
                                 f"applied on its own: mmw site merge '{inc['label']}' '{same.label}'")
                continue
            out.rebase[key] = (inc["bases"][0], same.bases[0])
        out.mapping[key] = same.key
        out.lines.append(f"{inc['label']} is {same.label} here ({why})")
    taken = {*arriving, *out.mapping.values()}
    for key in header.left or ():                    # what it dropped, by the name that has here
        if key not in keys and key not in out.mapping:
            same = next((k for k in known if key in k.aliases and k.key not in taken), None)
            if same is not None:
                out.mapping[key] = same.key
    return out


def left_out(known: list[Known], header) -> list[str]:
    """The repositories here that a bundle says its network no longer has:
    those it names (`left`), and — a bundle that lists all the network's
    repositories says so in its settings (`lists_all`) — each one here it doesn't
    list, or a drop said in a bundle that got lost would never be heard.
    Whoever applies it looks at whether that network sent it. One that may
    still be there under a key not matched yet (it shares a suite's name with
    a repository only the bundle knows) is left alone. `header`: re-keyed."""
    told = json.loads(header.settings or "{}")
    if not told.get("lists_all") or header.format != 3:
        return list(header.left or [])
    listed = set(header.points or {})
    unmatched = {f[2] for key, inc in _incoming(header).items() if key not in {k.key for k in known}
                 for f in inc["fields"]}
    waiting = set(told.get("unsynced") or ())      # selected there, not synced yet
    gone = [k.key for k in known if k.key not in listed and not {k.key, *k.aliases} & waiting
            and not {f[2] for f in k.fields} & unmatched]
    return sorted({*(header.left or ()), *gone} - listed)


def _moved(path: str, bases: tuple[str, str] | None) -> str:
    if bases is None:
        return path
    from mmw.core.repos import rebase_files
    return next(iter(rebase_files({path: ""}, *bases)))


def _rebased_meta(meta: dict, bases: tuple[str, str] | None) -> dict:
    if bases is None:
        return meta
    return {**meta, "bases": [bases[1]],
            "points": [{**p, "track": _moved(p["track"], bases)} for p in meta.get("points") or []]}


def rekey(header, rows: list[tuple], mapping: dict[str, str], rebase: dict | None = None):
    """The header and rows with each arriving key as it is here (and, for a
    key in `rebase`, its paths at the base it has here). A row's path is its
    first item, its repository its third."""
    rebase = rebase or {}
    if not mapping:
        return header, rows
    if header.format == 3:
        header = replace(header, points={mapping.get(k, k): _rebased_meta(v, rebase.get(k))
                                         for k, v in (header.points or {}).items()},
                         left=None if header.left is None else [mapping.get(k, k) for k in header.left])
    else:
        header = replace(header, repos={mapping.get(k, k): v for k, v in (header.repos or {}).items()})
    rows = [(_moved(row[0], rebase.get(row[2])), row[1], mapping.get(row[2], row[2]), *row[3:]) for row in rows]
    return header, rows


def rekeyed_manifest(data: bytes, mapping: dict[str, str], rebase: dict | None = None) -> bytes:
    """A manifest's bytes with its repository keys (and re-based paths) as they are here."""
    rebase = rebase or {}
    if not mapping:
        return data
    lines = data.decode().splitlines()
    head = json.loads(lines[0])
    if isinstance(head.get("points"), dict):
        head["points"] = {mapping.get(k, k): _rebased_meta(v, rebase.get(k)) for k, v in head["points"].items()}
    if isinstance(head.get("left"), list):
        head["left"] = [mapping.get(k, k) for k in head["left"]]
    if isinstance(head.get("repos"), dict):
        head["repos"] = {mapping.get(k, k): v for k, v in head["repos"].items()}
    out = [json.dumps(head, sort_keys=True)]
    for line in lines[1:]:
        if not line.strip():
            continue
        row = json.loads(line)
        if row.get("r") in mapping:
            row["p"] = _moved(row["p"], rebase.get(row["r"]))
            row["r"] = mapping[row["r"]]
        out.append(json.dumps(row))
    return ("\n".join(out) + "\n").encode()


def shared_bases(db) -> list[str]:
    """One line per base two repositories here both serve."""
    owners: dict[str, list[str]] = {}
    for st in db.repo_states():
        for b in st.bases:
            owners.setdefault(b, []).append(st.label)
    return [f"{a} and {b} both serve {base} — mmw site merge '{a}' '{b}'"
            for base, labels in sorted(owners.items()) if len(labels) > 1
            for a, b in [sorted(labels)[:2]]]
