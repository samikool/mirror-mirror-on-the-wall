"""A root reached over ssh: the same interface as `mset.LocalRoot`, each
call answered by `mmw site _root VERB PATH …` on the remote host (see
`remote.py`). Every ssh goes through `ssh.py`: key auth only, never a prompt,
never a secret."""
import json
import queue
import threading
from dataclasses import replace
from pathlib import Path

from mmw.site import remote, ssh
from mmw.site.home import RootInfo


def _made(cls, got: dict):
    """A remote's answer as the class the local root returns. A newer mmw
    there may say more than this one knows: that is left out."""
    from dataclasses import fields
    known = {f.name for f in fields(cls)}
    return cls(**{k: v for k, v in got.items() if k in known})


def _version(d):
    from mmw.site.db import VersionInfo
    return VersionInfo(d.get("id", 0), d.get("repo", ""), d["number"], d.get("label", ""), d.get("digest", ""),
                       d.get("stamp", ""), d.get("snap_label"))


def _call(host: str, verb: str, path: str, *args: str, input: bytes | None = None):
    try:
        out = ssh.run(host, ssh.mmw_argv("site", "_root", verb, path, *args), input=input)
    except ssh.RemoteFailed as e:
        said = _said(e.stdout)
        raise remote_error(said if isinstance(said, dict) else {}, e.code) from None
    except ssh.Dropped:
        if verb in CHANGES:
            raise
        raise ssh.SshError(ssh.UNREACHABLE.format(host=host)) from None
    return _said(out)


# The verbs that change the root: a connection lost before their answer may have changed it.
CHANGES = {"init", "set-identity", "merge", "merge-abandon", "serve", "forward", "hold", "delete", "label", "clean",
           "set-track-keep", "set-track-lag", "set-options", "keep-policy", "combine", "keep-combined", "tidy", "move-in",
           "move-out-finish", "set-moving-in", "break-lock", "cert", "remove-original", "check-signatures", "verify",
           "record-export", "forget-export"}


def _said(out: bytes):
    """A remote's answer: its last line of JSON; None when it gave none."""
    for line in reversed(out.decode("utf-8", "replace").splitlines()):
        try:
            return json.loads(line)
        except ValueError:
            continue
    return None


def older(root: "SshRoot", what: str) -> ValueError:
    return ValueError(f"{root.info.name}: its mmw is older and can't {what} — update it: "
                      f"mmw site open {root.info.location} --install INSTALLER")


class _UnknownVerb(Exception):
    """The far side's mmw doesn't have this verb (an older one)."""


def _end(proc) -> None:
    """A remote left early: ended, not waited on while it still works."""
    import subprocess
    proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()


def remote_error(event: dict, code: int, *, applying: bool = False):
    """A remote's refusal as the local root would raise it: a held lock is
    one here too; the codes of an apply mean something only to an apply."""
    from mmw.site.apply import ApplyError
    from mmw.site.lock import RelayedLockHeld
    message = event.get("message") or f"the remote mmw failed ({code})"
    if event.get("lock"):
        return RelayedLockHeld(message, event["lock"])
    if applying and code in (2, 3, 5):
        return ApplyError(code, message)
    return ValueError(message)


def remote_info(location: str) -> dict | None:
    """The root at an ssh location (`_root info`), or None: no mirror there."""
    _kind, host, path = ssh.parse_location(location)
    ssh.check_remote_mmw(host)
    try:
        info = _call(host, "info", path)
    except ValueError as e:
        if "no mirror at" in str(e):
            return None
        raise
    from mmw.site.remote import PROTOCOL
    if info.get("protocol") != PROTOCOL:
        reason = f"mmw on {host} speaks protocol {info.get('protocol')}, this one {PROTOCOL}"
        raise ssh.RemoteMmw(f"{reason} — install the same mmw on both", reason=reason, installable=True)
    return info


def init_remote(location: str, *, name: str, set_id: str, network: str | None) -> None:
    _kind, host, path = ssh.parse_location(location)
    _call(host, "init", path, name, set_id, network or "")      # "": none yet


def empty_at(location: str) -> bool:
    _kind, host, path = ssh.parse_location(location)
    return bool(_call(host, "empty", path)["empty"])


def unadopted_at(location: str, bases: list[str]) -> list[str]:
    """`adopt.not_ours` on the host at `location`."""
    _kind, host, path = ssh.parse_location(location)
    return list(_call(host, "empty", path, *bases).get("unadopted", ()))


def opened_on(host: str) -> list[str]:
    """The roots `host`'s own mmw has opened there, the most recent first."""
    try:
        return list(_call(host, "opened", "-")["roots"])
    except ValueError:                              # an older mmw there
        return []


def free_at(location: str) -> int:
    _kind, host, path = ssh.parse_location(location)
    return int(_call(host, "free", path)["free"])


class SshRoot:
    """A root on another machine, reached with plain ssh and key auth."""

    is_local = False

    def _dates(self, verb, **args):
        try:
            return self._call(verb, input=json.dumps(args).encode())
        except ValueError as e:
            if "unknown verb" in str(e):
                return {}
            raise

    def served_dates(self, repos: list[str]) -> dict[str, str]:
        return self._dates("served-dates", repos=repos)

    def dated_urls(self) -> list[tuple[str, str]]:
        return list(map(tuple, self._dates("dated-urls")))

    def dated_expired(self) -> list[tuple[str, str]]:
        return list(map(tuple, self._dates("dated-expired")))

    def __init__(self, location: str, info: dict):
        self._kind, self.host, self.path = ssh.parse_location(location)
        self._info = info
        self.info = RootInfo(location, Path(info["path"]), Path(info["path"]) / ".mmw" / "site", info["name"],
                             info["set_id"], info["network"], tuple(info["members"]))

    def _call(self, verb: str, *args: str, input: bytes | None = None):
        return _call(self.host, verb, self.path, *args, input=input)

    def __repr__(self) -> str:
        return f"SshRoot({self.info.name!r} at {self.info.location!r})"

    def hostnames(self) -> set[str]:
        return set(self._info["hostnames"])

    def arch(self) -> str:
        """The remote machine's architecture — from its mmw, or (an older
        mmw that doesn't say) `uname -m`; never assumed."""
        if not self._info.get("arch"):
            m = ssh.run(self.host, ["uname", "-m"]).decode().strip()
            self._info["arch"] = {"arm64": "aarch64"}.get(m, m)
        return self._info["arch"]

    def free_bytes(self) -> int:
        return int(self._call("info")["free"])

    def status(self) -> list:
        from mmw.site.db import RepoState
        rows = self._call("status")
        self._newest = {r["repo"]: r["newest"] for r in rows}
        return [RepoState(r["repo"], r["label"], r["bases"], _version({**r["serving"], "repo": r["repo"]})
                          if r["serving"] else None, r["held"], root=r.get("root"), merge_from=r.get("merge_from"),
                          merge_label=r.get("merge_label") or r.get("merge_from"),
                          merge_gating=r.get("merge_gating", True), moving_in=r.get("moving_in"),
                          aliases=tuple(r.get("aliases", ()))) for r in rows]

    def newest(self, repo: str) -> int | None:
        if not hasattr(self, "_newest"):
            self.status()
        return self._newest.get(repo)

    def repo_key(self, ref: str) -> str | None:
        return self._call("repo-key", ref)["key"]

    def labels(self) -> list[str]:
        return self._call("labels")

    def has(self, checksums: set[str]) -> set[str]:
        return set(self._call("has", input="\n".join(sorted(checksums)).encode()))

    def hosts_map(self) -> dict[str, str]:
        return dict(self._call("info")["hosts"])

    def hosts_at(self) -> str:
        return self._call("info").get("hosts_at", "")

    def foreign_repos(self) -> set[str]:
        """Deployed from another network (an older remote says none) — from
        the `info` this root already fetched when the set opened it (planning
        makes no extra round-trip); an apply to this root refreshes it."""
        return set(self._info.get("foreign", ()))

    def set_identity(self, *, members=None, hosts=None) -> bool:
        """Whether what the cached `info` says of the root was re-read after
        (as `refresh_info`): a hosts map moved changes the hostnames it serves."""
        self._call("set-identity", input=json.dumps({k: v for k, v in (("members", members), ("hosts", hosts))
                                                      if v is not None}).encode())
        return self.refresh_info()

    def refresh_info(self) -> bool:
        """The root changed (an apply, a move, its identity): what the cached
        `info` says of its mutable fields (foreign, hostnames, members) is
        stale. Only those are taken — its name, set id, network and path stay
        as `self.info` has them — and only when they are lists of strings. The change has
        succeeded, so a failed or odd reply keeps the old cache; False says so."""
        try:
            fresh = self._call("info")
        except Exception:  # noqa: BLE001 — ssh, remote and apply errors alike: never fail a finished change
            return False
        if not isinstance(fresh, dict):
            return False
        taken = {}
        for key in ("foreign", "hostnames", "members"):
            value = fresh.get(key, [] if key == "foreign" else None)    # an older remote says no foreign
            if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
                return False
            taken[key] = value
        self._info.update(taken)
        self.info = replace(self.info, members=tuple(taken["members"]))     # who, where and what stay
        return True

    def keep_setting(self) -> "int | str":
        keep = self._call("keep-versions")["keep"]
        return "all" if keep is None else keep           # an older remote: None kept every version

    def history(self, key: str):
        from mmw.site.db import PointInfo, TrackInfo
        return [(_made(TrackInfo, {**t["track"], "networks": tuple(t["track"].get("networks", ()))}), [(_made(PointInfo, p["point"]), p["total"], p["frees"], p["mark"])
                                           for p in t["points"]])
                for t in self._call("history", key)]

    def deleted(self, key: str) -> list[str]:
        try:
            return self._call("deleted", key)["stamps"]
        except ValueError as e:
            if "unknown verb" in str(e):    # an older mmw there: nothing recorded
                return []
            raise

    def diff(self, key: str, a: str, b: str | None = None, track: str | None = None) -> list:
        from mmw.core.point_diff import from_json
        try:
            return from_json(self._call("diff", key, a, b or "", track or ""))
        except ValueError as e:
            if "unknown verb" in str(e):
                raise ValueError(f"{self.info.name}: its mmw is older — update it to compare points") from None
            raise

    def package_history(self, key: str, name: str) -> list:
        from mmw.core.point_diff import events_from_json
        try:
            return events_from_json(self._call("package-history", key, name))
        except ValueError as e:
            if "unknown verb" in str(e):
                raise ValueError(f"{self.info.name}: its mmw is older — update it to find packages") from None
            raise

    def merge_plan(self, older: str, newer: str):
        from mmw.site.merge import SiteMergePlan
        return SiteMergePlan(**self._call("merge-plan", older, newer))

    def merge(self, older: str, newer: str, *, confirmed: bool = False) -> list[str]:
        return self._call("merge", older, newer, *(["--confirmed"] if confirmed else []))["lines"]

    def abandon_merge(self, older: str, newer: str, *, dry_run: bool = False) -> list[str]:
        try:
            return self._call("merge-abandon", older, newer, *(["--dry-run"] if dry_run else []))["lines"]
        except ValueError as e:
            if "unknown verb" in str(e):
                raise ValueError(f"{self.info.name}: its mmw is older — update it to abandon a merge") from None
            raise

    def merge_finishing(self) -> dict:
        try:
            return self._call("merge-finishing")
        except ValueError as e:
            if "unknown verb" in str(e):    # an older mmw there: nothing to wait for
                return {"finishing": False, "stale": None}
            raise

    def merge_notes(self, *, take: bool = False) -> list[tuple[str | None, str]]:
        try:
            return [tuple(n) for n in self._call("merge-notes", *(["--take"] if take else []))["notes"]]
        except ValueError as e:
            if "unknown verb" in str(e):    # an older mmw there: it has none to say
                return []
            raise

    def marks(self, repo: str) -> list[str]:
        try:
            return self._call("marks", repo)["lines"]
        except ValueError as e:
            if "unknown verb" in str(e):    # an older mmw there: it can't say
                return []
            raise

    def narrowing(self, key: str) -> list[str]:
        try:
            return self._call("narrowing", key)["lines"]
        except ValueError as e:
            if "unknown verb" in str(e):    # an older mmw there: it can't say
                return []
            raise

    def serve_preview(self, key: str, when: str, track: str | None = None):
        from mmw.site.ops import ServePreview
        return _made(ServePreview, self._call("serve-preview", key, when, *([track] if track else [])))

    def serve(self, key: str, when: str, track: str | None = None, progress=None):
        # The remote answers once it's done: no file-by-file progress over ssh.
        from mmw.site.switch import SwitchResult
        result = self._call("serve", key, when, *([track] if track else []))
        result["warnings"] = tuple(result.get("warnings", ()))
        return _made(SwitchResult, result)

    def forward(self, key: str | None, progress=None) -> list[str]:
        return self._call("forward", *([key] if key else []))

    def hold(self, key: str) -> str:
        return self._call("hold", key)["label"]

    def delete(self, key: str, when: str, track: str | None = None, force: bool = False, progress=None) -> int:
        return self._call("delete", key, when, track or "", *(["--force"] if force else []))["freed"]

    def label(self, key: str, when: str, name: str | None, track: str | None = None) -> list[str]:
        return self._call("label", key, when, name or "", track or "")["lines"]

    def space(self):
        from mmw.site.ops import PointSpace, SpaceReport
        report = _made(SpaceReport, self._call("space"))
        report.repos = {k: [_made(PointSpace, p) for p in rows] for k, rows in report.repos.items()}
        report.roots = {k: tuple(v) for k, v in report.roots.items()}
        return report

    def export_plan_parts(self, target: str, repos: list[str] | None, mode: str, since: str | None):
        """The plan in pieces, each taken as its line arrives — a repository
        at a time; a far side whose mmw predates that verb answers the
        one-document `export-plan`, given here in the same pieces."""
        from mmw.site.export import parts_of_plan
        ask = json.dumps({"target": target, "repos": repos, "mode": mode, "since": since}).encode()
        try:
            yield from self._stream("export-plan-lines", ask)
        except _UnknownVerb:
            yield from parts_of_plan(self._call("export-plan", input=ask))

    def _stream(self, verb: str, ask: bytes):
        """`verb`'s plan, a part per line as it comes, refused if damaged,
        out of place or cut short. Left early — the reader stopped, or a
        line refused — the remote is ended, never waited on."""
        from mmw.site.export import check_parts

        def damaged(why: str) -> ValueError:
            return ValueError(f"couldn't read the export plan from {self.host} ({why}) — nothing was sent; try again")
        proc = ssh.popen(self.host, ssh.mmw_argv("site", "_root", verb, self.path))
        try:
            proc.stdin.write(ask)
            proc.stdin.close()
        except BrokenPipeError:
            pass
        failure: dict = {}
        began = eof = False

        def lines():
            nonlocal began, eof
            for n, raw in enumerate(ssh.answers(proc.stdout), 1):
                if not raw.strip():
                    continue
                try:
                    part = json.loads(raw)
                except ValueError:
                    part = None
                del raw                       # its bytes: not held while the next line comes
                if not isinstance(part, dict):
                    raise damaged(f"line {n} isn't JSON")
                if part.get("event") == "error":
                    failure.update(part)
                    continue
                began = True
                yield part
                del part                      # not held while the next line comes
            eof = True

        refused = None
        try:
            try:
                for part in check_parts(lines(), damaged):
                    yield part
                    del part
            except ValueError as e:
                if not eof:
                    raise
                refused = e                   # it ended short: the remote may say why, below
        finally:
            proc.stdout.close()
            if eof:
                proc.wait()
            else:
                _end(proc)
        if proc.returncode == 255:
            raise ssh.SshError(ssh.UNREACHABLE.format(host=self.host))
        if proc.returncode != 0 or failure:
            if str(failure.get("message", "")).startswith("unknown verb") and not began:
                raise _UnknownVerb(verb)
            raise remote_error(failure, proc.returncode)
        if refused is not None:
            raise refused

    def export_targets(self) -> list[str]:
        return self._call("export-targets")

    def record_export(self, target: str, sent: list, stamp: str) -> None:
        self._call("record-export", input=json.dumps({"target": target, "sent": sent, "stamp": stamp}).encode())

    # ── retention, per-suite keep, slice notes, combining (as a local root) ──

    def clean_plan(self):
        from mmw.site.ops import CleanItem
        return [CleanItem(**d) for d in self._call("clean-plan")]

    def clean(self, points=None, progress=None) -> int:
        body = {"points": sorted(points) if points is not None else None}
        from mmw.site.ops import Cleaned
        got = self._call("clean", input=json.dumps(body).encode())
        return Cleaned(got["freed"], got.get("points"))

    def keep_costs(self) -> dict:
        return {int(k) if k.isdigit() else k: v for k, v in self._call("keep-costs").items()}

    def set_track_keep(self, repo: str, track: str, keep) -> None:
        self._call("set-track-keep", repo, track, "" if keep is None else str(keep))

    def set_track_lag(self, repo: str, track: str, lag) -> None:
        self._call("set-track-lag", repo, track, "" if lag is None else str(lag))

    def lag_setting(self) -> str | None:
        try:
            return self._call("lag-setting")["lag"]
        except ValueError as e:
            if "unknown verb" in str(e):    # an older mmw there: it serves with no lag
                return None
            raise

    def set_options(self, *, keep=None, auto_clean: bool | None = None, dated: bool | None = None,
                    lag: str | None = None) -> None:
        body = {"keep": keep, "auto_clean": auto_clean, "dated": dated}
        if lag is not None:
            body["lag"] = lag
        self._call("set-options", input=json.dumps(body).encode())

    def point_rows(self, repo: str) -> dict[int, dict]:
        try:
            return {int(k): v for k, v in self._call("point-rows", repo).items()}
        except ValueError as e:
            if "unknown verb" in str(e):    # an older mmw there: the history shows without them
                return {}
            raise

    def point_notes(self, repo: str) -> dict[int, str]:
        return {int(k): v for k, v in self._call("point-notes", repo).items()}

    def combine(self, repo: str, track: str | None = None, whens=(), key: str | None = None, progress=None, **more):
        """An older mmw there combines once ("combine") and keeps nothing up: said, not used."""
        from mmw.site.combine import CombineResult
        body = {"repo": repo, "track": track, "whens": list(whens), "key": key, **more}
        try:
            return _made(CombineResult, self._call("keep-combined", input=json.dumps(body).encode()))
        except ValueError as e:
            if "unknown verb" in str(e):
                raise older(self, "keep a repository combined") from None
            raise

    def recipes(self, repo: str | None = None) -> list[dict]:
        try:
            return self._call("recipes", *([repo] if repo else []))
        except ValueError as e:
            if "unknown verb" in str(e):    # an older mmw there: it keeps none
                return []
            raise

    def forget_export(self, target: str, stamp: str) -> None:
        self._call("forget-export", input=json.dumps({"target": target, "stamp": stamp}).encode())

    def _adopted(self, verb: str, *args: str, input: bytes | None = None):
        """What was adopted there. An older mmw doesn't answer: said, never
        taken for nothing to say."""
        try:
            return self._call(verb, *args, input=input)
        except ValueError as e:
            if "unknown verb" in str(e):
                raise ValueError(f"{self.info.name}: its mmw is older and can't be asked over ssh — update it "
                                 f"(mmw site open {self.info.location} --install …), or run this on "
                                 f"{self.host}") from None
            raise

    def check_signatures(self, key: bytes | None = None) -> list[tuple[str, str, str]] | None:
        got = self._adopted("check-signatures", input=key or b"")["checked"]
        return None if got is None else [tuple(x) for x in got]

    def _original(self, got: dict | None):
        from mmw.site.adopt import Original
        return None if got is None else _made(Original, {**got, "path": Path(got["path"])})

    def originals(self) -> list:
        return [self._original(x) for x in self._adopted("originals")]

    def original(self, path):
        return self._original(self._adopted("original", str(path)))

    def remove_original(self, path, other_roots=()) -> int:
        return self._adopted("remove-original", str(path), *map(str, other_roots))["freed"]

    def verify_points(self):
        from mmw.core.point_check import PointProblem
        return [PointProblem(**p) for p in self._call("verify", "--points")]

    def verify(self, repair: bool = False):
        return self._call("verify", *(["--repair"] if repair else []))

    def keep(self, keep) -> None:
        """The history setting — a policy Clean up applies. An older remote mmw
        knew only `keep`, which deleted at once: it is never sent that."""
        try:
            self._call("keep-policy", "all" if keep is None else str(keep))
        except ValueError as e:
            if "unknown verb" in str(e):
                raise ValueError(f"{self.info.name}: its mmw is older — update it first (mmw site open "
                                 f"{self.info.location} --install …), then set its history") from None
            raise

    def lock_holder(self) -> tuple[str, str] | None:
        """As `LocalRoot.lock_holder`, asked on the host."""
        try:
            held = self._call("lock-holder")["held"]
        except ValueError as e:
            if "unknown verb" in str(e):    # an older mmw there: only that there may be one
                return "a run on its host (an older mmw there can't say more)", "unknown"
            raise
        return tuple(held) if held else None

    def break_lock(self) -> bool:
        return self._call("break-lock")["removed"]

    def tidy(self, progress=None) -> list[str]:
        return self._call("tidy")

    def details(self) -> dict:
        return self._call("details")

    def converted_notice(self):
        return self._call("converted-notice")

    def conversion_backups(self):
        return self._call("conversion-backups")

    def tls_notes(self) -> list[str]:
        return self._call("tls-notes")

    def serving(self):
        """Built on the far host (its files), named as this machine reaches it."""
        from mmw.site.ops import ServingFacts
        got = self._call("serving")
        got.update(root=self.info.name, location=self.info.location)
        return _made(ServingFacts, got)

    def move_out_info(self, key: str) -> dict:
        info = self._call("move-out-info", key, "confirms-mirror-entries")
        for version in info["versions"]:
            version["files"] = list(map(tuple, version["files"]))
        for track in info.get("tracks", []):
            for point in track["points"]:
                point["files"] = list(map(tuple, point["files"]))
        info["layer_files"] = list(map(tuple, info.get("layer_files", [])))
        return info

    def move_in(self, key: str, info: dict) -> tuple[bool, list[str], bool]:
        got = self._call("move-in", key, input=json.dumps(info).encode())
        # An older far side says no lines, and never that it took a mirror entry.
        return got["changed"], got.get("lines", []), got.get("foreign") is True

    def move_out_finish(self, key: str, to: str, info: dict) -> bool:
        return self._call("move-out-finish", key, to, input=json.dumps(info).encode())["changed"]

    def set_moving_in(self, key: str, src: str) -> None:
        self._call("set-moving-in", key, src)

    def blob_reader(self):
        from mmw.site.blobs import RemoteReader
        return RemoteReader(self)

    def blob_writer(self):
        from mmw.site.blobs import RemoteWriter
        return RemoteWriter(self)

    def layer_details(self, repo: str) -> dict:
        try:
            return self._call("layer-details", repo)
        except ValueError as e:
            if "unknown verb" in str(e):    # an older mmw there: it can't say
                return {}
            raise

    def site_settings(self):
        """`auto_clean` and `dated`; None: an older mmw there can't say."""
        from types import SimpleNamespace
        try:
            return SimpleNamespace(**self._call("site-settings"))
        except ValueError as e:
            if "unknown verb" in str(e):
                return None
            raise

    def extra_hosts(self) -> list[str]:
        return list(self._info.get("extra_hosts", ()))

    def applier(self, **opts):
        return RemoteApply(self, **opts)

    def sign(self, *, password, days: int, force: bool):
        from mmw.site.certs import sign_remote
        return sign_remote(self, password=password, days=days, force=force)


class RemoteApply:
    """One ssh root's part of an apply: members framed down the pipe, the
    remote checks, then commits (or aborts) when the set says so."""

    def __init__(self, root: SshRoot, *, forward=None, forward_all=False, only=None, progress=None,
                 stop_event=None, say=print, dry_run=False, network_files=True, foreign_mirrors=None,
                 foreign=False):
        self.root, self.progress, self.stop_event = root, progress, stop_event
        self.aliases: dict[str, str] = {}
        self.opts = {"forward": sorted(forward or ()), "forward_all": forward_all,
                     "only": sorted(only) if only is not None else None,
                     "network_files": network_files, "foreign_mirrors": dict(foreign_mirrors or {}),
                     "foreign": foreign}
        self.got: dict[str, tuple[str, int]] = {}
        self.links: dict[str, str] = {}
        self.tls: dict[str, bytes] = {}
        # Carried signing keys: kept by this side's roots, never sent down the pipe. Only their
        # names go: the root says which it lacks, and what to do there.
        self.signing: dict[str, bytes] = {}
        self.dry_run = dry_run
        self.expected: dict[str, str] | None = None
        self.first_time = False
        self._events: "queue.Queue[dict]" = queue.Queue()
        self._done = False

    def __enter__(self) -> "RemoteApply":
        args = ssh.mmw_argv("site", "_root", "apply", self.root.path)
        for k in self.opts["forward"]:
            args += ["--forward", k]
        if self.opts["forward_all"]:
            args.append("--forward-all")
        for k in self.opts["only"] or []:
            args += ["--only", k]
        if not self.opts["network_files"]:
            args.append("--repos-only")
        if self.opts["foreign"]:
            args.append("--foreign")
        if self.opts["foreign_mirrors"]:
            args += ["--foreign-mirrors", json.dumps(self.opts["foreign_mirrors"], sort_keys=True)]
        from mmw.site.blobs import Beats
        self._beats = Beats(self._beat)
        beats = self.root._info.get("beats")             # an older mmw there takes none, and waits for ever
        self._proc = ssh.popen(self.root.host, args + (["--beats"] if beats else []))
        if beats:
            self._beats.start()
        self._reader = threading.Thread(target=self._read, daemon=True)
        self._reader.start()
        return self

    def _beat(self) -> None:
        self._proc.stdin.write(remote.BEAT_LINE)
        self._proc.stdin.flush()

    def _read(self) -> None:
        for line in ssh.answers(self._proc.stdout):
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if event.get("event") in ("check", "switch", "done"):
                if self.progress:                 # progress, never a reply
                    self.progress(event["event"], **{k: v for k, v in event.items() if k != "event"})
            else:
                self._events.put(event)
        self._events.put({"event": "eof"})

    def _send(self, write) -> None:
        try:
            with self._beats.lock:
                write(self._proc.stdin)
        except (BrokenPipeError, OSError):
            raise self._failure() from None

    def _failure(self):
        from mmw.site.apply import ApplyError
        self._beats.stop()
        try:
            self._proc.stdin.close()
        except OSError:
            pass
        self._proc.wait()
        self._reader.join(timeout=5)
        while not self._events.empty():               # the remote's own error, if it said one
            event = self._events.get_nowait()
            if event.get("event") == "error":
                return remote_error(event, event.get("code", 1), applying=True)
        name = self.root.info.name
        if getattr(self, "_committing", False):              # first: ssh exits 255 for this drop too
            return ApplyError(5, f"{name}: the connection to {self.root.host} dropped while it was switching — "
                                 f"{name} may serve some of the new points already, or all; check mmw site status, "
                                 "then apply the bundle again to finish")
        if self._proc.returncode == 255:
            return ssh.SshError(ssh.UNREACHABLE.format(host=self.root.host))
        return ApplyError(5, f"{name}: the connection to {self.root.host} dropped — nothing changed there")

    def _wait(self, want: str) -> dict:
        event = self._events.get()
        if event.get("event") == want:
            return event
        if event.get("event") == "error":
            raise remote_error(event, event.get("code", 1), applying=True)
        raise self._failure()

    def remember_as(self, aliases: dict[str, str]) -> None:
        self.aliases = dict(aliases)             # sent with the word to commit

    def begin(self, manifest: bytes) -> None:
        from mmw.core.served_tree import MANIFEST_MEMBER
        self._send(lambda out: remote.write_bytes_member(out, MANIFEST_MEMBER, manifest))
        if self.expected is None:
            rows = [json.loads(x) for x in manifest.decode().splitlines()[1:] if x.strip()]
            self.expected = {r["p"]: r["c"] for r in rows}

    def take(self, m) -> None:
        from mmw.core.served_tree import TLS_PREFIX
        if m.name.startswith(TLS_PREFIX):
            self.tls[m.name[len(TLS_PREFIX):]] = m.fh.read()
        elif m.name.startswith(".mmw/"):
            return                                  # control members: only the manifest crosses
        elif m.kind == "link":
            self.links[m.name] = m.linkname
        else:
            self._send(lambda out: remote.write_member(out, m.name, "file", m.fh, m.size))
            self.got[m.name] = ((self.expected or {}).get(m.name, ""), m.size)

    def take_blob(self, name: str, checksum: str, size: int, from_root) -> None:
        if from_root is not None:
            with from_root.export_blob(checksum) as fh:
                self._send(lambda out: remote.write_member(out, name, "blob", fh, size, linkname=checksum))
        self.got[name] = (checksum, size)

    def check(self):
        from mmw.core.served_tree import TLS_PREFIX
        from mmw.site.apply import ApplyResult

        def tail(out):
            for name, target in self.links.items():
                remote.write_member(out, name, "link", None, 0, linkname=target)
            for name, data in sorted(self.tls.items()):
                remote.write_bytes_member(out, TLS_PREFIX + name, data)
            remote.write_end(out)
            out.flush()
        self._send(tail)
        event = self._wait("checked")
        return ApplyResult(**event["result"])

    def commit(self, *, others_changed: bool = False):
        from urllib.parse import quote

        from mmw.site.apply import ApplyError, ApplyResult
        stopped = self.stop_event is not None and self.stop_event.is_set()
        if stopped and not others_changed:
            self._send(lambda out: (out.write(b"abort\n"), out.flush()))
            raise ApplyError(5, "stopped before anything changed — what arrived is stored")
        control = "commit" + (" others" if others_changed else "") + (" stopped" if stopped else "")
        control += "".join(f" as={quote(a, safe='')}={quote(k, safe='')}" for a, k in sorted(self.aliases.items()))
        control += "".join(f" key={quote(name, safe='')}" for name in sorted(self.signing))
        self._beats.stop()
        self._committing = True
        self._send(lambda out: (out.write(control.encode() + b"\n"), out.flush(), out.close()))
        event = self._wait("result")
        self.first_time = bool(event.get("first_time"))
        self._done = True
        result = ApplyResult(**event["result"])
        if not self.dry_run and not self.root.refresh_info():
            result.lines.append(f"  {self.root.info.name}: couldn't re-read what it serves after this apply — "
                                "it is re-read next time mmw opens it")
        return result

    def __exit__(self, *exc) -> None:
        self._beats.stop()
        try:
            if not self._done and not self._proc.stdin.closed:
                self._proc.stdin.write(b"abort\n")
                self._proc.stdin.close()
        except (BrokenPipeError, OSError):
            pass
        self._proc.wait()
        self._reader.join(timeout=5)
