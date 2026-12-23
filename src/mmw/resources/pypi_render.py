"""Render a tree's PyPI pages from its shards — stdlib only.

Shipped as `pypi-data/render.py` beside the shards it reads, and run by one
rule (`render_derived` in `mmw.core.served_tree`): after a live publish, after a snapshot
replay, and on the far side after a bundle is applied. The pages under
`pypi.org/` are derived, never shipped: snapshots and bundles carry 256
shards instead of millions of pages.

Everything that needs `packaging` (normalized names, version order, the
version `pip install` would pick) was decided online and is in the shard;
this only formats it. A shard whose checksum matches the last render is
skipped; a changed one re-renders its projects and removes vanished ones.
"""
import gzip
import hashlib
import json
import os
import shutil
from html import escape

API_VERSION = "1.1"
OUT = "pypi.org"
STATE = ".mmw-rendered"
SHARDS = os.path.join("pypi-data", "shards")


def _json(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()


def _anchor(f):
    attrs = ['href="%s#sha256=%s"' % (escape(f["url"]), f["sha256"])]
    if f["requires_python"]:
        attrs.append('data-requires-python="%s"' % escape(f["requires_python"]))
    if f["yanked"]:
        attrs.append('data-yanked="%s"' % escape(f["yanked"] if isinstance(f["yanked"], str) else ""))
    if f["metadata"]:
        attrs += ['data-core-metadata="sha256=%s"' % f["metadata"],
                  'data-dist-info-metadata="sha256=%s"' % f["metadata"]]
    return "<a %s>%s</a><br />" % (" ".join(attrs), escape(f["filename"]))


def _html(title, body):
    return ("<!DOCTYPE html>\n<html>\n<head>\n"
            '<meta name="pypi:repository-version" content="%s">\n' % API_VERSION
            + "<title>%s</title>\n</head>\n<body>\n" % escape(title)
            + "\n".join(body) + "\n</body>\n</html>\n").encode()


def _simple_file(f):
    meta = {"sha256": f["metadata"]} if f["metadata"] else False
    entry = {"filename": f["filename"], "url": f["url"], "hashes": {"sha256": f["sha256"]}, "size": f["size"],
             "requires-python": f["requires_python"], "yanked": f["yanked"],
             "core-metadata": meta, "data-dist-info-metadata": meta}
    if f["upload_time"]:
        entry["upload-time"] = f["upload_time"]
    return entry


def _api_file(f):
    return {"filename": f["filename"], "url": f["url"], "digests": {"sha256": f["sha256"]}, "size": f["size"],
            "requires_python": f["requires_python"], "yanked": bool(f["yanked"]),
            "yanked_reason": f["yanked"] if isinstance(f["yanked"], str) else None,
            "packagetype": "bdist_wheel" if f["filename"].endswith(".whl") else "sdist",
            "upload_time_iso_8601": f["upload_time"]}


def project_pages(entry):
    """{path under pypi.org/: bytes} for one shard entry."""
    name, files = entry["name"], entry["files"]
    by_version = {}
    for f in files:
        by_version.setdefault(f["version"], []).append(f)
    return {
        "simple/%s/index.html" % name: _html("Links for %s" % name,
                                             ["<h1>Links for %s</h1>" % escape(name)]
                                             + [_anchor(f) for f in files]),
        "simple/%s/index.json" % name: _json({
            "meta": {"api-version": API_VERSION}, "name": name, "versions": entry["versions"],
            "files": [_simple_file(f) for f in files]}),
        "pypi/%s/json" % name: _json({
            "info": {"name": name, "version": entry["latest"]},
            "releases": {v: [_api_file(f) for f in by_version[v]] for v in entry["versions"]},
            "urls": [_api_file(f) for f in by_version[entry["latest"]]]}),
    }


def root_pages(names):
    names = sorted(names)
    return {
        "simple/index.html": _html("Simple index",
                                   ['<a href="/simple/%s/">%s</a><br />' % (n, escape(n)) for n in names]),
        "simple/index.json": _json({"meta": {"api-version": API_VERSION}, "projects": [{"name": n} for n in names]}),
    }


def _write(path, data):
    """Staged and renamed, and only when the bytes differ: a client mid-read
    sees the old page or the new one, and an unchanged page keeps its mtime."""
    try:
        with open(path, "rb") as fh:
            if fh.read() == data:
                return False
    except OSError:
        pass
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "wb") as fh:
        fh.write(data)
    os.replace(tmp, path)
    return True


def _remove_project(out, name):
    for rel in ("simple", "pypi"):
        shutil.rmtree(os.path.join(out, rel, name), ignore_errors=True)


def write_pages(pages):
    """The far side's writer: [(path, bytes)] one at a time → pages written.
    mmw passes its own (`disk_io`'s write lane) on the near side; the bytes
    are the same either way."""
    return sum(_write(path, data) for path, data in pages)


def render(root, say=None, write_pages=write_pages, stop=None):
    """Bring `root/pypi.org/` in line with `root/pypi-data/shards/`. Returns
    (pages written, projects removed).

    `stop()` is asked after each shard. Once true, the shard just written is
    recorded as unfinished (it re-renders next time, its old project names
    kept so vanished ones still go) and nothing after it is touched.

    Before its first page is written every shard that changes is recorded as
    unfinished, with the names it had and will have: a run killed on the way is
    then finished, or undone, by the next, whichever point that one renders."""
    root = str(root)
    out = os.path.join(root, OUT)
    state_dir = os.path.join(out, STATE)
    state_path = os.path.join(state_dir, "shards.json")
    try:
        with open(state_path) as fh:
            previous = json.load(fh)
    except (OSError, ValueError):
        previous = {}
    shard_dir = os.path.join(root, SHARDS)
    names = sorted(n for n in os.listdir(shard_dir) if n.endswith(".json.gz")) if os.path.isdir(shard_dir) else []
    pending = {}
    for shard in names:
        with open(os.path.join(shard_dir, shard), "rb") as fh:
            blob = fh.read()
        known = previous.get(shard)
        if not (known and known[0] == hashlib.sha256(blob).hexdigest()):
            projects = json.loads(gzip.decompress(blob))["projects"]
            pending[shard] = ["", sorted(set(projects) | set(known[1] if known else []))]
    if pending:
        previous = {**previous, **pending}
        _save_state(state_dir, state_path, previous)
    current, written, removed, changed = {}, 0, 0, False
    for i, shard in enumerate(names, start=1):
        with open(os.path.join(shard_dir, shard), "rb") as fh:
            blob = fh.read()
        digest = hashlib.sha256(blob).hexdigest()
        known = previous.get(shard)
        if known and known[0] == digest and os.path.isdir(os.path.join(out, "simple")):
            current[shard] = known
        else:
            changed = True
            projects = json.loads(gzip.decompress(blob))["projects"]
            written += write_pages([(os.path.join(out, rel), data)
                                    for entry in projects.values()
                                    for rel, data in project_pages(entry).items()])
            if stop and stop():
                current[shard] = ["", sorted(set(projects) | set(known[1] if known else []))]
                for rest in names[i:]:
                    if rest in previous:
                        current[rest] = previous[rest]
                _save_state(state_dir, state_path, current)
                return written, removed
            for gone in set(known[1] if known else []) - set(projects):
                _remove_project(out, gone)
                removed += 1
            current[shard] = [digest, sorted(projects)]
        if say and (i % 16 == 0 or i == len(names)):
            say("PyPI pages: %d/%d shards rendered" % (i, len(names)))
    everyone = {n for _digest, projects in current.values() for n in projects}
    for shard in set(previous) - set(current):
        for gone in set(previous[shard][1]) - everyone:
            _remove_project(out, gone)
            removed += 1
        changed = True
    if changed or not os.path.exists(os.path.join(out, "simple", "index.html")):
        written += write_pages([(os.path.join(out, rel), data) for rel, data in root_pages(everyone).items()])
    _save_state(state_dir, state_path, current)
    if say:
        say("PyPI pages: %d written, %d projects removed" % (written, removed))
    return written, removed


def _read_state(root):
    try:
        with open(os.path.join(str(root), OUT, STATE, "shards.json")) as fh:
            state = json.load(fh)
        return {shard: (digest, projects) for shard, (digest, projects) in state.items()}
    except (OSError, ValueError, TypeError, AttributeError):
        return {}


def _projects_there(root):
    try:
        with os.scandir(os.path.join(str(root), OUT, "simple")) as found:
            return {e.name for e in found if e.is_dir()}
    except OSError:
        return set()


def unfinished(root):
    """Are the pages those of another render than the shards beside them — one
    that was killed, or never ran?"""
    shard_dir, state = os.path.join(str(root), SHARDS), _read_state(root)
    names = [n for n in os.listdir(shard_dir) if n.endswith(".json.gz")] if os.path.isdir(shard_dir) else []
    for shard in names:
        with open(os.path.join(shard_dir, shard), "rb") as fh:
            if hashlib.sha256(fh.read()).hexdigest() != state.get(shard, ("",))[0]:
                return True
    projects = {name for _digest, held in state.values() for name in held}
    return set(state) != set(names) or bool(names) and projects != _projects_there(root)


def forget(root):
    """Have the next render write every page again, and take away those of no shard."""
    state = _read_state(root)
    held = {name for _digest, projects in state.values() for name in projects}
    marked = {shard: ["", list(projects)] for shard, (_digest, projects) in state.items()}
    marked["strays"] = ["", sorted(_projects_there(root) - held)]
    state_dir = os.path.join(str(root), OUT, STATE)
    _save_state(state_dir, os.path.join(state_dir, "shards.json"), marked)


def _save_state(state_dir, state_path, current):
    os.makedirs(state_dir, exist_ok=True)
    _write(state_path, json.dumps(current, sort_keys=True).encode())


if __name__ == "__main__":
    import sys
    render(sys.argv[1] if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
           say=print)
