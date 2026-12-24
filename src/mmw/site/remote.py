"""The remote side of a root reached over ssh: `mmw site _root VERB PATH …`.

The local mmw runs this over ssh; it answers in JSON lines on stdout, every
failure as `{"event": "error", "code": N, "message": …}` with exit N. An
apply is two-phase: the members arrive framed on stdin (a JSON header line,
then exactly `size` bytes), then an end frame; the root checks everything,
says `{"event": "checked", …}`, and waits for a `commit` (or `commit
others`: another root already changed) or `abort` line — so a set checks
every root, local or remote, before any switches. A connection that drops
before `commit` changes nothing.

Never a secret: nothing here reads keys or passphrases, and the CA key never
comes near it (certificates: the root makes its key and request; only the
request leaves and only the certificate arrives)."""
import dataclasses
import io
import json
import os
from dataclasses import asdict, is_dataclass
from pathlib import Path
from typing import BinaryIO

BEAT = 30             # seconds: how often the local side says a line while it has nothing to send
PATIENCE = 300        # seconds: a local side that beats and isn't heard for this long is gone
BEAT_LINE = b'{"beat": true}\n'

PROTOCOL = 3          # 2: timelines — versions named by date, per suite; 3: export to another network


# ── framing (the local side writes, the remote side reads) ────────────────────

def write_member(out: BinaryIO, name: str, kind: str, fh, size: int, linkname: str | None = None) -> None:
    head = {"name": name, "kind": kind, "size": size if kind != "link" else 0, "linkname": linkname}
    out.write((json.dumps(head) + "\n").encode())
    if kind != "link":
        left = size
        while left:
            chunk = fh.read(min(left, 1 << 20))
            if not chunk:
                raise EOFError(f"{name}: source ended {left} bytes early")
            out.write(chunk)
            left -= len(chunk)


def write_bytes_member(out: BinaryIO, name: str, data: bytes) -> None:
    import io
    write_member(out, name, "file", io.BytesIO(data), len(data))


def write_end(out: BinaryIO) -> None:
    out.write(b'{"end": true}\n')


class _Bounded:
    """Exactly `size` bytes of `fh` — a member's body."""

    def __init__(self, fh: BinaryIO, size: int):
        self._fh, self._left = fh, size

    def read(self, n: int = -1) -> bytes:
        if self._left <= 0:
            return b""
        n = self._left if n is None or n < 0 else min(n, self._left)
        data = self._fh.read(n)
        if not data:
            raise EOFError("the connection ended inside a member")
        self._left -= len(data)
        return data

    def drain(self) -> None:
        while self.read(1 << 20):
            pass


class _Member:
    def __init__(self, head: dict, fh):
        self.name, self.kind = head["name"], head["kind"]
        self.size, self.linkname, self.fh = head.get("size", 0), head.get("linkname"), fh


def read_members(stdin: BinaryIO):
    """Members until the end frame; EOFError if the stream stops first."""
    while True:
        line = stdin.readline()
        if not line:
            raise EOFError("the connection ended before the bundle did")
        head = json.loads(line)
        if head.get("beat"):
            continue
        if head.get("end"):
            return
        body = _Bounded(stdin, head.get("size", 0)) if head["kind"] != "link" else None
        yield _Member(head, body)
        if body is not None:
            body.drain()                    # whatever the taker didn't read


class Silence(ConnectionError):
    """The other side beats, and nothing was heard for too long."""


class _Patient(io.RawIOBase):
    def __init__(self, fd: int, patience: float):
        self._fd, self._patience = fd, patience

    def readable(self) -> bool:
        return True

    def readinto(self, b) -> int:
        import select
        if not select.select([self._fd], [], [], self._patience)[0]:
            raise Silence(f"nothing heard for {self._patience:.0f} s")
        data = os.read(self._fd, len(b))
        b[:len(data)] = data
        return len(data)


def patient(stdin: BinaryIO, patience: float | None = None) -> BinaryIO:
    """`stdin` (nothing read of it yet) that gives up on a side that beats and
    has gone silent. A network that dies says nothing: without this the run
    here would wait, and hold the site's lock, until sshd noticed."""
    try:
        fd = stdin.fileno()
    except (AttributeError, OSError, ValueError):
        return stdin                                # not a pipe (a test's bytes)
    return io.BufferedReader(_Patient(fd, PATIENCE if patience is None else patience), 1 << 18)


# ── the verbs ─────────────────────────────────────────────────────────────────

def _emit(stdout: BinaryIO, obj) -> None:
    stdout.write((json.dumps(obj, default=_jsonable) + "\n").encode())
    stdout.flush()


def _jsonable(o):
    if is_dataclass(o):
        return asdict(o)
    if isinstance(o, (set, frozenset)):
        return sorted(o)
    if isinstance(o, Path):
        return str(o)
    raise TypeError(f"not JSON: {type(o).__name__}")


def _state(st, newest) -> dict:
    serving = ({"id": st.serving.id, "label": st.serving.label, "number": st.serving.number,
                "stamp": st.serving.stamp, "snap_label": st.serving.snap_label,
                "digest": st.serving.digest} if st.serving else None)
    return {"repo": st.repo, "label": st.label, "bases": st.bases, "serving": serving, "held": st.held,
            "newest": newest, "root": st.root,
            **({"moving_in": st.moving_in} if st.moving_in else {}),
            **({"aliases": list(st.aliases)} if st.aliases else {}),
            **({"merge_from": st.merge_from, "merge_label": st.merge_label, "merge_gating": st.merge_gating}
               if st.merge_from else {})}


def serve_root_command(argv: list[str], stdin: BinaryIO, stdout: BinaryIO) -> int:
    import sqlite3
    from mmw.site.apply import ApplyError
    from mmw.site.home import read_root
    from mmw.site.lock import LockHeld
    from mmw.site.mset import LocalRoot
    from mmw.core.signing import SigningError
    if len(argv) < 2:
        _emit(stdout, {"event": "error", "code": 1, "message": "usage: mmw site _root VERB PATH …"})
        return 1
    verb, path, args = argv[0], os.path.expanduser(argv[1]), argv[2:]      # HOST:~/mirror: no shell expanded it
    if verb in ("init", "free", "empty", "opened"):
        return _pre_root(verb, path, args, stdout)
    info = read_root(path)
    if info is None:
        _emit(stdout, {"event": "error", "code": 1, "message": f"no mirror at {path}"})
        return 1
    root = LocalRoot(info)
    if verb not in _VERBS:
        _emit(stdout, {"event": "error", "code": 1, "message": f"unknown verb {verb!r} (protocol {PROTOCOL})"})
        return 1
    try:
        return _VERBS[verb](root, args, stdin, stdout)
    except ApplyError as e:
        code = e.code
        _emit(stdout, {"event": "error", "code": code, "message": str(e).strip("'\"")})
        return code
    except LockHeld as e:
        _emit(stdout, {"event": "error", "code": 5, "message": str(e), "lock": e.holder})
        return 5
    except (EOFError, ConnectionError) as e:
        _emit(stdout, {"event": "error", "code": 5, "message": f"the connection dropped — nothing changed ({e})"})
        return 5
    except (ValueError, LookupError, FileNotFoundError, OSError, sqlite3.Error, SigningError) as e:
        from mmw.site.db import error_words
        _emit(stdout, {"event": "error", "code": 1, "message": error_words(e)})
        return 1
    except Exception as e:  # noqa: BLE001 — a traceback here is seen by nobody: said where it was asked
        _emit(stdout, {"event": "error", "code": 1, "message": f"mmw failed there ({type(e).__name__}: {e}) — this "
                       "is a bug in mmw: please report it with the command you ran"})
        return 1


def _pre_root(verb: str, path: str, args: list[str], stdout) -> int:
    """Verbs for a root that may not exist yet: make one, or how much room."""
    from mmw.site.home import init_root
    try:
        if verb == "empty":
            from mmw.site.home import could_become_root
            from mmw.site.adopt import not_ours
            _emit(stdout, {"empty": could_become_root(Path(path)),
                           **({"unadopted": not_ours(Path(path), args)} if args else {})})
        elif verb == "init":
            name, set_id, network = args
            init_root(Path(path), name=name, set_id=set_id, network=network or None)
            _emit(stdout, {"ok": True})
        elif verb == "opened":                      # the mirrors that machine itself has opened
            from mmw.site import recents
            _emit(stdout, {"roots": [x for x in recents.known() if ":" not in x.split("/", 1)[0]]})
        else:
            from mmw.site.space import real_free
            _emit(stdout, {"free": real_free(path)})
        return 0
    except (ValueError, OSError) as e:
        _emit(stdout, {"event": "error", "code": 1, "message": str(e)})
        return 1


def _info(root, args, stdin, stdout) -> int:
    from mmw.core.runtime import mmw_version
    i = root.info
    _emit(stdout, {"name": i.name, "set_id": i.set_id, "network": i.network, "members": list(i.members),
                   "hosts": root.hosts_map(), "hosts_at": root.hosts_at(), "hostnames": sorted(root.hostnames()), "free": root.free_bytes(),
                   "foreign": sorted(root.foreign_repos()), "extra_hosts": root.extra_hosts(),
                   "path": str(i.path), "mmw": mmw_version(), "arch": root.arch(), "protocol": PROTOCOL, "beats": True})
    return 0


def _status(root, args, stdin, stdout) -> int:
    _emit(stdout, [_state(st, root.newest(st.repo)) for st in root.status()])
    return 0


def _has(root, args, stdin, stdout) -> int:
    wanted = {line.strip() for line in stdin.read().decode().splitlines() if line.strip()}
    _emit(stdout, sorted(root.has(wanted)))
    return 0


def _simple(fn):
    def verb(root, args, stdin, stdout) -> int:
        _emit(stdout, fn(root, args, stdin))
        return 0
    return verb


def _move_out_info(root, args, _stdin):
    info = root.move_out_info(args[0])
    if info.get("foreign_mirrors") and "confirms-mirror-entries" not in args[1:]:
        raise ValueError(f"{info['label']} was deployed from another network. Update mmw on the machine "
                         "starting the move so it can confirm delivery of the mirror entry, then retry.")
    return info


def _apply(root, args, stdin, stdout) -> int:
    import argparse
    p = argparse.ArgumentParser(prog="apply")
    p.add_argument("--forward", action="append", default=[])
    p.add_argument("--forward-all", action="store_true")
    p.add_argument("--only", action="append", default=None)
    p.add_argument("--repos-only", action="store_true")
    p.add_argument("--foreign", action="store_true")
    p.add_argument("--foreign-mirrors", default=None)
    p.add_argument("--beats", action="store_true")
    o = p.parse_args(args)
    if o.beats:
        stdin = patient(stdin)
    from mmw.core.served_tree import MANIFEST_MEMBER

    def progress(event, **data):
        if event in ("check", "switch", "done"):
            _emit_if_heard(stdout, {"event": event, **data})
    with root.applier(forward=set(o.forward), forward_all=o.forward_all,
                      only=set(o.only) if o.only is not None else None, progress=progress,
                      say=lambda *a: None, network_files=not o.repos_only,
                      foreign_mirrors=json.loads(o.foreign_mirrors) if o.foreign_mirrors else None,
                      foreign=o.foreign) as ra:
        for m in read_members(stdin):
            if m.name == MANIFEST_MEMBER:
                ra.begin(m.fh.read())
            elif m.kind == "blob":
                # Content another root of the set received: hashed into the store.
                checksum = m.linkname
                root.import_blob(m.fh, checksum)
                ra.got[m.name] = (checksum, m.size)
            else:
                ra.take(m)
        checked = ra.check()
        _emit(stdout, {"event": "checked", "result": checked, "first_time": not ra.db.applied()})
        while (line := stdin.readline()) == BEAT_LINE:
            pass
        control = line.decode().strip().split()
        if not control or control[0] != "commit":
            _emit(stdout, {"event": "aborted"})
            return 0
        if "stopped" in control:
            import threading
            ra.stop_event = threading.Event()
            ra.stop_event.set()                    # another root's stop: store and hold the rest here
        from urllib.parse import unquote
        ra.remember_as({unquote(a): unquote(k) for word in control if word.startswith("as=")
                        for a, _, k in [word[3:].partition("=")]})
        result = ra.commit(others_changed="others" in control)
        result.lines += _keys_left_behind(root, [unquote(w[4:]) for w in control if w.startswith("key=")])
        first_time = ra.first_time
    # Said once the lock is let go: a side that is gone can't keep it held.
    _emit(stdout, {"event": "result", "result": result, "first_time": first_time})
    return 0


def _emit_if_heard(stdout, obj) -> None:
    """How far it is: left out when nobody takes it. A dead connection never
    stops a switch half-way."""
    import select
    try:
        if select.select([], [stdout.fileno()], [], 0)[1]:
            _emit(stdout, obj)
    except (AttributeError, io.UnsupportedOperation):
        _emit(stdout, obj)                          # not a pipe (a test's bytes)
    except OSError:
        pass


def _keys_left_behind(root, names: list[str]) -> list[str]:
    """The signing keys the bundle carried that this root lacks: a private
    key is never sent over ssh, so what to do here."""
    import socket

    from mmw.core.signing import Keyring, SigningError
    if not names:
        return []
    keyring = Keyring(root.home)
    try:
        here = {k.name for k in keyring.list()}
    except (SigningError, OSError):
        here = set()
    finally:
        keyring.stop_agent()
    host = socket.gethostname()
    return [f"  signing key {n!r} came with this bundle; a private key is never sent over ssh — to sign with it "
            f"there, on {host}: mmw site signing-key import {n} --file FILE" for n in names if n not in here]


def _export(root, args, stdin, stdout) -> int:
    if not root.has({args[0]}):
        raise FileNotFoundError(f"no blob {args[0][:12]}… in {root.info.name} — "
                                "that root's store lacks it: mmw site verify --repair there")
    _emit(stdout, {"ok": True})                    # the header: an error line instead is never bytes
    with root.export_blob(args[0]) as fh:
        while chunk := fh.read(1 << 20):
            stdout.write(chunk)
    stdout.flush()
    return 0


def _import(root, args, stdin, stdout) -> int:
    root.import_blob(stdin, args[0])
    _emit(stdout, {"ok": True})
    return 0


def _export_many(root, args, stdin, stdout) -> int:
    """Files, as asked: a line of checksums, then each one's header line and
    bytes, in that order; until nothing more is asked."""
    stdin = patient(stdin)
    while line := stdin.readline():
        for checksum in json.loads(line):
            if not root.has({checksum}):
                raise FileNotFoundError(f"no blob {checksum[:12]}… in {root.info.name} — "
                                        "that root's store lacks it: mmw site verify --repair there")
            with root.export_blob(checksum) as fh:
                left = os.fstat(fh.fileno()).st_size
                stdout.write((json.dumps({"c": checksum, "size": left}) + "\n").encode())
                while left:
                    try:
                        chunk = fh.read(min(left, 1 << 20))
                    except OSError:
                        chunk = b""
                    if not chunk:
                        return 1                    # an error line now would be taken for the file
                    stdout.write(chunk)
                    left -= len(chunk)
        stdout.flush()
    return 0


def _import_many(root, args, stdin, stdout) -> int:
    """Files framed as an apply's, each checked against its checksum."""
    n = 0
    for m in read_members(patient(stdin)):
        root.import_blob(m.fh, m.linkname)
        n += 1
    _emit(stdout, {"ok": True, "files": n})
    return 0


def _export_plan_lines(root, args, stdin, stdout) -> int:
    for part in root.export_plan_parts(**_json_in(stdin)):     # each line as soon as it is planned
        _emit(stdout, part)
        del part                         # gone before the next repository is planned
    return 0


def _json_in(stdin) -> dict:
    return json.loads(stdin.read().decode() or "{}")


def _history(root, args, stdin):
    return [{"track": t, "points": [{"point": p, "total": total, "frees": frees, "mark": mark}
                                    for p, total, frees, mark in rows]}
            for t, rows in root.history(args[0])]


def _diff(root, args, stdin):
    from mmw.core.point_diff import to_json
    return to_json(root.diff(args[0], args[1], args[2] or None, args[3] or None))


def _package_history(root, args, stdin):
    from mmw.core.point_diff import events_to_json
    return events_to_json(root.package_history(args[0], args[1]))


def _clean(root, args, stdin):
    freed = root.clean(_json_in(stdin).get("points"))
    return {"freed": int(freed), "points": freed.points}


def _break_lock(root, args, stdin):
    return {"removed": root.break_lock()}


def _csr(root, args, stdin):
    """The root's key stays here; the request goes back. stdin: the CA's
    certificate (public), to tell whether the one here still fits."""
    from cryptography import x509

    from mmw.site.certs import prepare_csr
    ca_cert = x509.load_pem_x509_certificate(stdin.read())
    hosts, notes, csr, action = prepare_csr(root.info, ca_cert, force="--force" in args)
    return {"hosts": hosts, "notes": notes, "csr": csr.decode() if csr else None, "action": action}


def _cert(root, args, stdin):
    from mmw.site.certs import install_cert
    return {"notes": install_cert(root.info, stdin.read())}


_VERBS = {
    "info": _info,
    "status": _status,
    "dated-urls": _simple(lambda r, a, i: r.dated_urls()),
    "dated-expired": _simple(lambda r, a, i: r.dated_expired()),
    "served-dates": _simple(lambda r, a, i: r.served_dates(**_json_in(i))),
    "has": _has,
    "apply": _apply,
    "export": _export,                             # one file: an older local mmw asks these two
    "import": _import,
    "export-many": _export_many,
    "import-many": _import_many,
    "layer-details": _simple(lambda r, a, i: r.layer_details(a[0])),
    "site-settings": _simple(lambda r, a, i: {"auto_clean": r.site_settings().auto_clean,
                                              "dated": r.site_settings().dated}),
    "repo-key": _simple(lambda r, a, i: {"key": r.repo_key(a[0])}),
    "labels": _simple(lambda r, a, i: r.labels()),
    "set-identity": _simple(lambda r, a, i: {"ok": r.set_identity(**_json_in(i))}),
    "keep-versions": _simple(lambda r, a, i: {"keep": r.keep_setting()}),
    "history": _simple(_history),
    "export-plan-lines": _export_plan_lines,
    "export-plan": _simple(lambda r, a, i: r.export_plan(**_json_in(i))),   # an older local mmw asks this
    "export-targets": _simple(lambda r, a, i: r.export_targets()),
    "record-export": _simple(lambda r, a, i: r.record_export(**_json_in(i)) or {"ok": True}),
    "forget-export": _simple(lambda r, a, i: r.forget_export(**_json_in(i)) or {"ok": True}),
    # Retention, per-suite keep, slice notes and combining — as on a local root.
    "clean-plan": _simple(lambda r, a, i: [dataclasses.asdict(x) for x in r.clean_plan()]),
    "clean": _simple(_clean),
    "keep-costs": _simple(lambda r, a, i: {str(k): v for k, v in r.keep_costs().items()}),
    "set-track-keep": _simple(lambda r, a, i: r.set_track_keep(a[0], a[1], a[2] or None) or {"ok": True}),
    "set-track-lag": _simple(lambda r, a, i: r.set_track_lag(a[0], a[1], a[2] or None) or {"ok": True}),
    "lag-setting": _simple(lambda r, a, i: {"lag": r.lag_setting()}),
    "set-options": _simple(lambda r, a, i: r.set_options(**_json_in(i)) or {"ok": True}),
    "point-rows": _simple(lambda r, a, i: {str(k): v for k, v in r.point_rows(a[0]).items()}),
    "point-notes": _simple(lambda r, a, i: {str(k): v for k, v in r.point_notes(a[0]).items()}),
    "combine": _simple(lambda r, a, i: dataclasses.asdict(r.combine(**_json_in(i)))),   # an older local mmw asks this
    "keep-combined": _simple(lambda r, a, i: dataclasses.asdict(r.combine(**_json_in(i)))),
    "recipes": _simple(lambda r, a, i: r.recipes(a[0] if a else None)),
    "serve-preview": _simple(lambda r, a, i: r.serve_preview(a[0], a[1], a[2] if len(a) > 2 else None)),
    "serve": _simple(lambda r, a, i: r.serve(a[0], a[1], a[2] if len(a) > 2 else None)),
    "forward": _simple(lambda r, a, i: r.forward(a[0] if a else None)),
    "hold": _simple(lambda r, a, i: {"label": r.hold(a[0])}),
    "delete": _simple(lambda r, a, i: {"freed": r.delete(a[0], a[1], a[2] or None if len(a) > 2 else None,
                                                         "--force" in a[3:])}),
    "space": _simple(lambda r, a, i: r.space()),
    "label": _simple(lambda r, a, i: {"lines": r.label(a[0], a[1], a[2] or None, a[3] or None)}),
    "verify": _simple(lambda r, a, i: r.verify_points() if "--points" in a else r.verify(bool(a and a[0] == "--repair"))),
    "keep": _simple(lambda r, a, i: r.keep(a[0]) or {"ok": True}),
    "keep-policy": _simple(lambda r, a, i: r.keep(a[0]) or {"ok": True}),
    "break-lock": _simple(_break_lock),
    "lock-holder": _simple(lambda r, a, i: {"held": r.lock_holder()}),
    "tidy": _simple(lambda r, a, i: r.tidy()),
    "converted-notice": _simple(lambda r, a, i: r.converted_notice()),
    "conversion-backups": _simple(lambda r, a, i: r.conversion_backups()),
    "tls-notes": _simple(lambda r, a, i: r.tls_notes()),
    "details": _simple(lambda r, a, i: r.details()),
    "serving": _simple(lambda r, a, i: dataclasses.asdict(r.serving())),
    "deleted": _simple(lambda r, a, i: {"stamps": r.deleted(a[0])}),
    "narrowing": _simple(lambda r, a, i: {"lines": r.narrowing(a[0])}),
    "marks": _simple(lambda r, a, i: {"lines": r.marks(a[0])}),
    "diff": _simple(_diff),
    "package-history": _simple(_package_history),
    "merge-plan": _simple(lambda r, a, i: __import__("dataclasses").asdict(r.merge_plan(a[0], a[1]))),
    "merge": _simple(lambda r, a, i: {"lines": r.merge(a[0], a[1], confirmed="--confirmed" in a[2:])}),
    "merge-abandon": _simple(lambda r, a, i: {"lines": r.abandon_merge(a[0], a[1], dry_run="--dry-run" in a[2:])}),
    "merge-finishing": _simple(lambda r, a, i: r.merge_finishing()),
    "merge-notes": _simple(lambda r, a, i: {"notes": r.merge_notes(take="--take" in a)}),
    "check-signatures": _simple(lambda r, a, i: {"checked": r.check_signatures(i.read() or None)}),
    "originals": _simple(lambda r, a, i: r.originals()),
    "original": _simple(lambda r, a, i: r.original(a[0])),
    "remove-original": _simple(lambda r, a, i: {"freed": r.remove_original(a[0], [Path(p) for p in a[1:]])}),
    "csr": _simple(_csr),
    "cert": _simple(_cert),
    "move-out-info": _simple(_move_out_info),
    "move-in": _simple(lambda r, a, i: dict(zip(("changed", "lines", "foreign"), r.move_in(a[0], _json_in(i))))),
    "move-out-finish": _simple(lambda r, a, i: {"changed": r.move_out_finish(a[0], a[1], _json_in(i))}),
    "set-moving-in": _simple(lambda r, a, i: r.set_moving_in(a[0], a[1] if len(a) > 1 else "") or {"ok": True}),
}
