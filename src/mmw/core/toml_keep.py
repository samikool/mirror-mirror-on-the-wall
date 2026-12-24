"""A saved mmw.toml that keeps what a person wrote in it.

mmw writes the file from its models, and tomli_w knows no comments. So the
old text is cut into its entries ([settings], each [[sources]], each
[[networks]]) and an entry the save doesn't change is written back as it was,
byte for byte. In a changed one, only the keys that changed are written anew.

The text is only cut here, never trusted: the caller reads the result again
and falls back to a plain rewrite unless it says exactly what was to be saved.
"""
from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field

import tomli_w

try:
    import tomllib
except ModuleNotFoundError:                 # Python 3.10
    import tomli as tomllib

_HEADER = re.compile(r"\s*(\[\[?)\s*([^\[\]#]+?)\s*\]\]?\s*(#.*)?$")
_KEY = re.compile(r"""\s*("[^"]*"|'[^']*'|[A-Za-z0-9_-]+)\s*[.=]""")


@dataclass
class _Part:
    """A key with its value, or a line that is a comment or blank (key None)."""
    key: str | None
    text: str


@dataclass
class _Block:
    """A header and what follows it, up to the next one."""
    path: str                         # "sources", "networks.select"
    lead: str = ""                    # the comment lines above the header
    header: str = ""
    parts: list[_Part] = field(default_factory=list)

    def text(self) -> str:
        return self.lead + self.header + "".join(p.text for p in self.parts)


def _open_after(line: str, state: tuple[str, int]) -> tuple[str, int]:
    """(the quote a string is still open in, how many brackets are) after `line`."""
    quote, depth = state
    i = 0
    while i < len(line):
        c = line[i]
        if quote:
            if c == "\\" and quote[0] == '"':
                i += 2
                continue
            if line.startswith(quote, i):
                i += len(quote)
                while len(quote) == 3 and line.startswith(quote[0], i):      # `""""`: the string ends with a quote
                    i += 1
                quote = ""
                continue
        elif c in "\"'":
            quote = c * 3 if line.startswith(c * 3, i) else c
            i += len(quote)
            continue
        elif c == "#":
            break
        elif c in "[{":
            depth += 1
        elif c in "]}":
            depth -= 1
        i += 1
    return (quote if len(quote) == 3 else ""), depth


def _blocks(text: str) -> list[_Block]:
    out = [_Block("")]
    state, key = ("", 0), None
    for line in text.splitlines(keepends=True):
        if state != ("", 0):
            out[-1].parts[-1].text += line
            state = _open_after(line, state)
            continue
        header = _HEADER.match(line)
        if header and not _KEY.match(line):
            block = _Block(re.sub(r"\s*\.\s*", ".", header[2]), header=line)
            block.lead = _take_lead(out[-1])
            out.append(block)
            continue
        found = _KEY.match(line)
        key = found[1].strip("\"'") if found else None
        out[-1].parts.append(_Part(key, line))
        state = _open_after(line, ("", 0)) if found else ("", 0)
    return out


def _take_lead(block: _Block) -> str:
    """The comments above the next header: those at the end of `block`, but
    for any that follow its last key without a blank line between."""
    n = len(block.parts)
    while n and block.parts[n - 1].key is None:
        n -= 1
    if n or block.header:
        while n < len(block.parts) and block.parts[n].text.strip():
            n += 1
    lead = "".join(p.text for p in block.parts[n:])
    del block.parts[n:]
    return lead


@dataclass
class _Entry:
    """[settings], one [[sources]] or one [[networks]], with its sub-tables."""
    kind: str
    blocks: list[_Block]

    def text(self) -> str:
        return "".join(b.text() for b in self.blocks)


def _entries(text: str) -> tuple[str, list[_Entry], str]:
    """(what stands before the first entry, the entries, the comments at the end)."""
    first, *blocks = _blocks(text)
    entries: list[_Entry] = []
    for b in blocks:
        kind = b.path.split(".", 1)[0]
        if "." in b.path and entries and entries[-1].kind == kind:
            entries[-1].blocks.append(b)
        else:
            entries.append(_Entry(kind, [b]))
    tail = _take_lead(entries[-1].blocks[-1]) if entries else ""
    return first.text(), entries, tail


def _after_value(text: str) -> str:
    """The comment behind a key's value, with the space before it."""
    text = text.rstrip("\n")
    line = text.rsplit("\n", 1)[-1]
    for at in (i for i, c in enumerate(line) if c == "#"):
        if _closed(text[:len(text) - len(line) + at]):          # else it is inside the value
            return line[len(line[:at].rstrip()):]
    return ""


def _closed(text: str) -> bool:
    try:
        tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return False
    return True


def _changed(old: _Entry, was: dict, now: dict) -> _Entry:
    """`old`, saying `now`: a key whose value is as it `was` keeps its lines,
    the others are written anew with the comment behind them."""
    fresh = _entries(_plain(old.kind, now))[1][0]
    def same(k: str) -> bool:               # one in neither says the default: it stays too
        return was.get(k) == now.get(k)
    top, new_top = old.blocks[0], fresh.blocks[0]
    new = {p.key: p.text for p in new_top.parts if p.key}
    parts, seen = [], set()
    for p in top.parts:
        if p.key is None or same(p.key):
            parts.append(p)
        elif p.key in new and p.key not in seen:
            parts.append(_Part(p.key, new[p.key].rstrip("\n") + _after_value(p.text) + "\n"))
        seen.add(p.key)
    last = max((i for i, p in enumerate(parts) if p.key), default=-1) + 1
    parts[last:last] = [_Part(k, t) for k, t in new.items() if k not in seen and not same(k)]
    if parts and not parts[max(last - 1, 0)].text.endswith("\n"):
        parts[max(last - 1, 0)].text += "\n"
    blocks = [_Block(top.path, top.lead, top.header, parts)]
    leads: dict[str, list[str]] = {}
    for b in old.blocks[1:]:
        key = b.path.split(".")[1]
        if same(key):
            blocks.append(b)
        else:
            leads.setdefault(b.path, []).append(b.lead)
    for b in fresh.blocks[1:]:
        if same(b.path.split(".")[1]):
            continue
        kept = leads.get(b.path)
        blocks.append(_Block(b.path, kept.pop(0) if kept else b.lead, b.header, b.parts))
    return _Entry(old.kind, blocks)


def _plain(kind: str, value: dict) -> str:
    """One entry as a table of its own, its lists of tables too (tomli_w
    writes short ones on one line, where nothing can be added to them)."""
    tables = {k: v for k, v in value.items() if v and isinstance(v, list) and all(isinstance(x, dict) for x in v)}
    text = tomli_w.dumps({kind: {k: v for k, v in value.items() if k not in tables}})
    if kind != "settings":
        text = text.replace(f"[{kind}]\n", f"[[{kind}]]\n", 1)
    return text + "".join(f"\n[[{kind}.{k}]]\n{tomli_w.dumps(x)}" for k, v in tables.items() for x in v)


def _pairs(was: list[dict], now: list[dict], key: Callable[[dict], object]) -> dict[int, int]:
    """Index in `now` → index in `was` of the same entry: an equal one, else
    one of the same key, else the one that stood in its place (renamed)."""
    out: dict[int, int] = {}
    for alike in (lambda a, b: a == b, lambda a, b: key(a) == key(b)):
        for i, new in enumerate(now):
            if i not in out:
                j = next((j for j, old in enumerate(was) if j not in out.values() and alike(old, new)), None)
                if j is not None:
                    out[i] = j
    for i in range(len(now) if len(now) == len(was) else 0):
        if i not in out and i not in out.values():
            out[i] = i
    return out


def _without(entry: _Entry, keys: set[str]) -> None:
    entry.blocks[0].parts = [p for p in entry.blocks[0].parts if p.key not in keys]
    entry.blocks[1:] = [b for b in entry.blocks[1:] if b.path.split(".")[1] not in keys]


def rewrite(text: str, was: dict, now: dict, key: Callable[[str, dict], object],
            retired: Callable[[str, int], set[str]] = lambda kind, i: set()) -> str | None:
    """`text`, which says `was`, made to say `now`; None when it is written in
    a way this can't follow. `key(kind, entry)`: what an entry keeps when it
    is changed (a source's address, a network's name). `retired(kind, i)`: the
    keys of its i-th entry that mean nothing any more, and go."""
    first, entries, tail = _entries(text)
    kinds = list(dict.fromkeys([e.kind for e in entries] + [k for k in ("settings", "sources", "networks") if k in now]))
    out = [first]
    for kind in kinds:
        olds = [e for e in entries if e.kind == kind]
        before, after = ([v] if isinstance(v, dict) else list(v) for v in (was.get(kind, []), now.get(kind, [])))
        if len(olds) != len(before):
            return None                         # `sources = [ {…} ]`, say
        for i, old in enumerate(olds):
            _without(old, retired(kind, i))
        pairs = _pairs(before, after, lambda e: key(kind, e))
        for i, value in enumerate(after):
            j = pairs.get(i)
            if j is None:
                new = _plain(kind, value)
            else:
                new = (olds[j] if before[j] == value else _changed(olds[j], before[j], value)).text()
            if "".join(out).strip() and not new.startswith("\n") and not out[-1].endswith("\n\n"):
                out.append("\n" if out[-1].endswith("\n") else "\n\n")
            out.append(new)
    if tail and out[-1] and not out[-1].endswith("\n"):
        out.append("\n")
    return "".join(out) + tail
