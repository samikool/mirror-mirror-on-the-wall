"""The acceptance pass's lab: installed mmw releases run as subprocesses with
their own empty state, a scratch upstream, and stock apt-get as the judge.
Nothing here imports mmw.site; see docs/internals/plans (acceptance)."""
import contextlib
import functools
import hashlib
import http.server
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "tests"))
from apt_upstream import UpstreamRepo  # noqa: E402
from debs import make_deb  # noqa: E402

WORK = Path(os.environ.get("MMW_ACCEPTANCE_WORK", REPO / ".superpowers/work/acceptance-1.5.13"))
RUNS = Path(os.environ.get("MMW_ACCEPTANCE_RUNS", Path.home() / ".cache/mmw-acceptance"))
ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def day(n: int) -> str:
    """The Release Date of upstream's day n (n >= 1), in 2026."""
    return time.strftime("%a, %d %b %Y 06:00:00 UTC", time.gmtime(1788242400 + 86400 * n))


def iso(n: int) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(1788242400 + 86400 * n))


class Failed(AssertionError):
    pass


class Crashed(Failed):
    """The interpreter died of a signal nobody sent: this PC's hardware is suspect, so the run is repeated."""


class Machine:
    """One computer: a home, a state dir, and one mmw release at a time."""
    # No docker: bundles then leave out the 160 MB nginx image (A1 carries the real one).
    extra_env = {"MMW_DOCKER": "/nonexistent/docker"}

    def __init__(self, base: Path, version: str = "dev"):
        self.base, self.version, self.log = base, version, []
        (base / "home").mkdir(parents=True, exist_ok=True)

    def env(self) -> dict:
        venv = WORK / "venvs" / self.version / "bin"
        return {"PATH": f"{venv}:/usr/bin:/bin", "HOME": str(self.base / "home"), "LANG": "C.UTF-8",
                "XDG_STATE_HOME": str(self.base / "state"), "XDG_CONFIG_HOME": str(self.base / "config"),
                "XDG_CACHE_HOME": str(self.base / "cache"), "COLUMNS": "200", "NO_COLOR": "1", "TERM": "dumb",
                "MMW_NO_UPDATE_CHECK": "1", **self.extra_env}

    def mmw(self, *args, ok: bool | None = True, kill_after: float | None = None, timeout=300):
        cmd = [str(WORK / "venvs" / self.version / "bin/mmw"), *map(str, args)]
        t = time.monotonic()
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                             text=True, env=self.env(), cwd=self.base, start_new_session=True)
        killed = False
        try:
            out, _ = p.communicate(timeout=kill_after if kill_after is not None else timeout)
        except subprocess.TimeoutExpired:
            killed = True
            os.killpg(p.pid, signal.SIGKILL)
            out, _ = p.communicate()
            if kill_after is None:
                raise Failed(f"hung after {timeout}s: mmw {' '.join(cmd[1:])}\n{out}") from None
        r = subprocess.CompletedProcess(cmd, p.returncode, ANSI.sub("", out), None)
        r.killed, r.took = killed, time.monotonic() - t
        self.log.append(f"$ [{self.version}] mmw {' '.join(cmd[1:])}  -> {'KILLED' if killed else r.returncode}\n{r.stdout}")
        with open(self.base / "log.txt", "a") as f:
            f.write(self.log[-1] + "\n")
        if not killed and p.returncode in (-11, -4, -7):
            raise Crashed(f"signal {-p.returncode}: {self.log[-1]}")
        if "Traceback (most recent call last)" in r.stdout:
            raise Failed(f"traceback: {self.log[-1]}")
        if not killed and ok is not None and (r.returncode == 0) != ok:
            raise Failed(f"expected {'success' if ok else 'refusal'}: {self.log[-1]}")
        return r


class Connected(Machine):
    """The connected side: one mmw.toml beside its mirror."""
    def __init__(self, base, up, version="dev", *, network="lab", suites=("noble",), comps=("main",),
                 arches=None, url=None, extra_net="", extra=""):
        super().__init__(base, version)
        self.network, self.out = network, base / "bundles"
        self.pub = base / "pub"
        arches = arches or up.arches
        self.toml = f'''[settings]
mirror_dir = "{base}/mirror"

[[sources]]
url = "{url or up.url}"
provider = "apt"
suites = {json.dumps(list(suites))}
components = {json.dumps(list(comps))}
arches = {json.dumps(list(arches))}
gpg_key = """{up.key_armor}"""
gpg_key_name = "ubuntu-archive-keyring.gpg"

[[networks]]
name = "{network}"
root = "{self.pub}"
bundle_dir = "{self.out}"
{extra_net}
{extra}'''
        self.write()

    def write(self):
        (self.base / "mmw.toml").write_text(self.toml)

    def sync(self, **kw):
        return self.mmw("sync", "--quiet", **kw)

    def publish(self, *a, **kw):
        return self.mmw("publish", "--quiet", *a, **kw)

    def bundle(self, *args, **kw) -> Path:
        had = set(self.out.glob("*.tar"))
        self.mmw("bundle", *args, **kw)
        new = [p for p in self.out.glob("*.tar") if p not in had and not p.name.startswith("mmw-")]
        if len(new) != 1:
            raise Failed(f"expected one new bundle, got {new}\n{self.log[-1]}")
        return new[0]


class _Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *_a):
        pass


@contextlib.contextmanager
def serving(directory: Path):
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(_Quiet, directory=str(directory)))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{srv.server_address[1]}"
    finally:
        srv.shutdown()
        srv.server_close()


def sha(p: Path) -> str:
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def judge(up, archive: Path, suite: str, want: dict[str, tuple[str, str]], *, comps=("main",), arch="amd64",
          work: Path, key: str | None = None) -> None:
    """Stock apt: update verifies signatures, exactly `want` ({package:
    (version, sha256)}) is offered, and every one downloads with its hash."""
    root = work / f"apt-{time.monotonic_ns()}"
    for d in ("sources.list.d", "trusted.gpg.d", "var/lib/apt/lists/partial", "var/cache/apt/archives/partial",
              "etc/apt/apt.conf.d", "etc/apt/preferences.d", "got"):
        (root / d).mkdir(parents=True)
    for f in ("status", "none.list"):
        (root / f).write_text("")
    keyring = root / "up.asc"
    keyring.write_text(key or up.key_armor)
    opts = [f"-oDir={root}", f"-oDir::State::status={root}/status", "-oDebug::NoLocking=1",
            f"-oDir::Etc::sourcelist={root}/none.list", f"-oDir::Etc::sourceparts={root}/sources.list.d",
            f"-oDir::Etc::trustedparts={root}/trusted.gpg.d", f"-oAPT::Architecture={arch}",
            f"-oAPT::Architectures={arch}", "-oAcquire::Languages=none", "-oAcquire::Retries=0"]
    try:
        with serving(archive) as url:
            (root / "sources.list.d/a.list").write_text(
                f"deb [arch={arch} signed-by={keyring}] {url} {suite} {' '.join(comps)}\n")
            r = subprocess.run(["apt-get", *opts, "update"], capture_output=True, text=True, timeout=120)
            text = r.stdout + r.stderr
            if r.returncode or re.search(r"^[EW]:", text, re.M):
                raise Failed(f"apt-get update {suite}/{arch} at {archive}:\n{text}")
            r = subprocess.run(["apt-cache", *opts, "dumpavail"], capture_output=True, text=True, timeout=60)
            offered = {}
            for block in r.stdout.split("\n\n"):
                f = dict(ln.split(": ", 1) for ln in block.splitlines() if ": " in ln and ln[0] != " ")
                if f:
                    offered.setdefault(f["Package"], set()).add((f["Version"], f["SHA256"]))
            expect = {k: {v} for k, v in want.items()}
            if offered != expect:
                raise Failed(f"{suite}/{arch} at {archive} offers {offered}\nexpected {expect}")
            if want:
                r = subprocess.run(["apt-get", *opts, "download", *want], capture_output=True, text=True,
                                   cwd=root / "got", timeout=120)
                got = {p.name.split("_")[0]: sha(p) for p in (root / "got").glob("*.deb")}
                if r.returncode or got != {k: v[1] for k, v in want.items()}:
                    raise Failed(f"apt-get download {suite}/{arch}: {r.stdout}{r.stderr}\ngot {got}")
    finally:
        shutil.rmtree(root, ignore_errors=True)


class Archive:
    """The scratch upstream plus what each of its days should serve."""
    def __init__(self, base: Path, arches=("amd64",)):
        self.base, self.days, self.notes = base, {}, []
        self.up = UpstreamRepo(base, {}, arches)

    def publish(self, n: int, content: dict[tuple[str, str], list[tuple[str, str, str]]]) -> None:
        """content: {(suite, comp): [(package, version, arch)]}"""
        debs = {k: [make_deb(self.base / "debs", *p) for p in v] for k, v in content.items()}
        self.up.republish(debs, day(n))
        self.days[n] = {k: [(p, sha(d)) for p, d in zip(v, debs[k])] for k, v in content.items()}

    def want(self, n, suite, comps=("main",), arch="amd64"):
        return {p: (ver, h) for c in comps for (p, ver, a), h in self.days[n].get((suite, c), ())
                if a in (arch, "all")}

    def judge(self, archive, n, suite="noble", comps=("main",), arch="amd64", *, key=None, plus=None):
        judge(self.up, archive, suite, {**self.want(n, suite, comps, arch), **(plus or {})},
              comps=comps, arch=arch, work=self.base, key=key)


REPO_NAME = "0-127"      # the label mmw derives for http://127.0.0.1:PORT/ubuntu
OLD = ("1.3.0", "1.4.0", "1.5.0", "1.5.1", "1.5.6", "1.5.9", "1.5.11")


def two(ver: str, suite="noble", comp="main") -> dict:
    return {(suite, comp): [("tool", ver, "amd64"), ("doc", ver, "all"), ("same", "1", "amd64")]}


def far_net(version: str) -> str:
    return 'far_side = "mmw"' if version in ("1.3.0", "1.4.0") else ""


def archive_dir(root: Path) -> Path:
    [d] = [p.parent for p in root.glob("127.0.0.1_*/*/dists")]
    return d


def verify(far: Machine, a: Archive) -> None:
    """`site verify` and `--points`; the known F5 is noted, so what comes after it is still seen."""
    r = far.mmw("site", "verify", ok=None)
    if r.returncode:
        wrong = [ln for ln in r.stdout.splitlines() if "✗" in ln]
        if len(wrong) != 1 or "nginx/mirror.conf: differs" not in wrong[0]:
            raise Failed(f"verify: {far.log[-1]}")
        a.notes.append("F5: verify fails on nginx/mirror.conf")
    far.mmw("site", "verify", "--points")


def served_right(far: Machine, a: Archive, root: Path, newest: int, kept=(), *, repo=REPO_NAME, at=None,
                 **sel) -> None:
    """The plan's check after every step."""
    where = at or archive_dir(root)
    a.judge(where, newest, **sel)
    for n in kept:
        far.mmw("site", "serve", repo, iso(n), "--yes")
        a.judge(where, n, **sel)
        verify(far, a)
    if kept:
        far.mmw("site", "forward", repo)
        a.judge(where, newest, **sel)
    st = far.mmw("site", "status").stdout
    if iso(newest) not in st:
        raise Failed(f"status doesn't name {iso(newest)}:\n{st}")
    verify(far, a)


def pip_judge(root: Path, work: Path, want: dict[str, tuple[str, str]]) -> None:
    """Stock pip downloads each {project: (version, sha256)} from the served
    tree; files.pythonhosted.org links are pointed at it, as DNS would."""
    class H(_Quiet):
        def do_GET(self):
            path = self.path.split("?")[0].split("#")[0]
            f = (root / "files.pythonhosted.org" / path[7:].lstrip("/") if path.startswith("/files/")
                 else root / "pypi.org" / path.lstrip("/"))
            if f.is_dir():
                f = f / "index.html"
            if not f.is_file():
                return self.send_error(404)
            body = f.read_bytes()
            if not path.startswith("/files/"):
                here = f"http://127.0.0.1:{self.server.server_address[1]}/files".encode()
                body = body.replace(b"https://files.pythonhosted.org", here)
            self.send_response(200)
            self.send_header("Content-Type", "text/html" if f.suffix == ".html" else "application/octet-stream")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    out = work / f"pip-{time.monotonic_ns()}"
    out.mkdir(parents=True)
    try:
        for name, (ver, digest) in want.items():
            r = subprocess.run([str(WORK / "venvs/pip/bin/python"), "-I", "-m", "pip", "--isolated", "download",
                                "--no-deps", "--no-cache-dir", "--disable-pip-version-check", "-d", str(out),
                                "-i", f"http://127.0.0.1:{srv.server_address[1]}/simple/", f"{name}=={ver}"],
                               capture_output=True, text=True, timeout=120)
            got = {sha(p) for p in out.iterdir()}
            if r.returncode or digest not in got:
                raise Failed(f"pip download {name}=={ver}: {r.stdout}{r.stderr}")
    finally:
        srv.shutdown()
        srv.server_close()
        shutil.rmtree(out, ignore_errors=True)
