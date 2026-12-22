"""F: kills and a full disk. G: upstream moves mid-sync."""
import functools
import shutil
import subprocess
import threading

import lab
from lab import Archive, Connected, Failed, Machine, archive_dir, iso, served_right, sha, two, verify
from scen_abc import foreign, key_file, old_connected, scenario as _scenario

SCENARIOS = {}
scenario = functools.partial(_scenario, into=SCENARIOS)
NAME = lab.REPO_NAME
KILLS = 10
HALF = [0]           # which half of the kills this scenario's process makes (each runs in its own)


def killed(name, *args):
    """A scenario run as two halves side by side: the even kills and the odd ones."""
    def deco(fn):
        for half in (0, 1):
            def run(base, a, *rest, _half=half):
                HALF[0] = _half
                fn(base, a, *rest)
            scenario(f"{name} ({half + 1} of 2)", *args)(run)
        return fn
    return deco


def many(ver: str, n=120) -> dict:
    return {("noble", "main"): [(f"p{i}", ver if i % 3 else "1", "amd64") for i in range(n)]}


def copy(src, dst):
    subprocess.run(["rm", "-rf", str(dst)], check=True)
    subprocess.run(["cp", "-a", str(src), str(dst)], check=True)       # hardlinks inside it stay hardlinks


def retry(m: Machine, args, notes):
    """The same command again; a refusal's own advice about the dead run's lock is followed once."""
    try:
        r = m.mmw(*args, ok=None)
    except Failed as e:
        if "LockHeld:" not in str(e):
            raise
        notes.append("F9: traceback on a dead run's lock")
        m.mmw("site", "verify", "--break-lock", ok=None)
        r = m.mmw(*args, ok=None)
    if r.returncode and "--break-lock" in r.stdout:
        r = m.mmw(*args, "--break-lock", ok=None)
        if r.returncode and "No such option" in r.stdout:
            m.mmw("site", "verify", "--break-lock", ok=None)
            r = m.mmw(*args, ok=None)
    if r.returncode:
        raise Failed(f"the same command again fails: {m.log[-1]}")
    return r


def kills(base, m: Machine, args, during, after, notes, done=None):
    """Run `args` whole once for its length, then again from the same state
    killed at KILLS moments spread over it; `during` judges what is served
    after the kill, `after` once the command has been run again."""
    copy(m.base, base / "saved")
    took = m.mmw(*args).took
    after()
    for i in range(HALF[0], KILLS, 2):
        copy(base / "saved", m.base)
        at = 0.15 + (took - 0.1) * i / (KILLS - 1)
        r = m.mmw(*args, kill_after=at, ok=None)
        try:
            during()
            if r.killed and not (done and done()):
                retry(m, args, notes)
            after()
        except lab.Crashed:
            raise
        except Failed as e:
            raise Failed(f"killed at {at:.2f}s of {took:.2f}s: {e}") from None


def either(a, where, *days):
    errs = []
    for n in days:
        try:
            return a.judge(where, n)
        except Failed as e:
            errs.append(str(e)[:1500])
    raise Failed("neither day is served whole after the kill:\n" + "\n".join(errs))


def far_with_one(base, a):
    a.publish(1, many("1.0"))
    c = Connected(base / "conn", a.up)
    c.sync()
    far, root = Machine(base / "far"), base / "far/root"
    far.mmw("site", "apply", c.bundle(), "--root", f"*={root}")
    return c, far, root


@killed("F1 apply killed")
def f1(base, a):
    c, far, root = far_with_one(base, a)
    a.publish(2, many("2.0"))
    c.sync()
    b, d = c.bundle(), archive_dir(root)
    kills(base, far, ("site", "apply", b), lambda: either(a, d, 1, 2),
          lambda: served_right(far, a, root, 2, [1]), a.notes)


@killed("F1b first apply killed")
def f1b(base, a):
    a.publish(1, many("1.0"))
    c = Connected(base / "conn", a.up)
    c.sync()
    far, root = Machine(base / "far"), base / "far/root"
    kills(base, far, ("site", "apply", c.bundle(), "--root", f"*={root}"), lambda: None,
          lambda: served_right(far, a, root, 1), a.notes)


@killed("F1c serve killed")
def f1c(base, a):
    c, far, root = far_with_one(base, a)
    a.publish(2, many("2.0"))
    c.sync()
    far.mmw("site", "apply", c.bundle())
    d = archive_dir(root)

    def after():
        a.judge(d, 1)
        served_right(far, a, root, 1)
        far.mmw("site", "forward", NAME)
        a.judge(d, 2)
    kills(base, far, ("site", "serve", NAME, iso(1), "--yes"), lambda: either(a, d, 1, 2), after, a.notes)


@killed("F2 adopt in place killed")
def f2(base, a):
    a.publish(1, many("1.0"))
    far, root = Machine(base / "far"), base / "far/root"
    tree = foreign(a, root)
    kills(base, far, ("site", "adopt", root, "--key", key_file(a, base), "--yes"), lambda: a.judge(tree, 1),
          lambda: served_right(far, a, root, 1, [1], at=tree, repo="Ubuntu"), a.notes)


@killed("F2b adopt of a published tree killed")
def f2b(base, a):
    a.publish(1, many("1.0"))
    c = Connected(base / "conn", a.up)
    c.sync()
    c.publish()
    far, root = Machine(base / "far"), base / "far/root"
    shutil.copytree(c.pub, root)
    d = archive_dir(root)
    kills(base, far, ("site", "adopt", root, "--yes"), lambda: a.judge(d, 1),
          lambda: (a.judge(d, 1), verify(far, a)), a.notes)


@killed("F3 merge killed")
def f3(base, a):
    a.publish(1, many("1.0"))
    port = a.up.url.split(":")[2].split("/")[0]
    x = Connected(base / "a", a.up, network="oak")
    y = Connected(base / "b", a.up, network="oak", url=f"http://localhost:{port}/ubuntu")
    far, root = Machine(base / "far"), base / "far/root"
    x.sync()
    far.mmw("site", "apply", x.bundle(), "--root", f"*={root}")
    a.publish(2, many("2.0"))
    y.sync()
    far.mmw("site", "apply", y.bundle(), "--root", f"*={root}")
    old, new = root / f"127.0.0.1_{port}/ubuntu", root / f"localhost_{port}/ubuntu"

    def during():
        a.judge(new, 2)
        if (old / "dists/noble/InRelease").exists():
            a.judge(old, 1)
    # Run again after it finished, merge has nothing left to do: that refusal is right.
    args = ("site", "merge", NAME, "localhost", "--yes")
    copy(far.base, base / "saved")
    took = far.mmw(*args).took
    served_right(far, a, root, 2, [1], at=new, repo="localhost")
    for i in range(HALF[0], KILLS, 2):
        copy(base / "saved", far.base)
        at = 0.15 + (took - 0.1) * i / (KILLS - 1)
        try:
            r = far.mmw(*args, kill_after=at, ok=None)
            during()
            if r.killed and NAME in far.mmw("site", "status", ok=None).stdout:
                retry(far, args, a.notes)
            served_right(far, a, root, 2, [1], at=new, repo="localhost")
        except lab.Crashed:
            raise
        except Failed as e:
            raise Failed(f"killed at {at:.2f}s of {took:.2f}s: {e}") from None


@killed("F4 move killed")
def f4(base, a):
    c, far, root = far_with_one(base, a)
    a.publish(2, many("2.0"))
    c.sync()
    far.mmw("site", "apply", c.bundle())
    # A second root, made by a second hostname placed there.
    big = base / "far/big"
    port = a.up.url.split(":")[2].split("/")[0]
    y = Connected(base / "b", a.up, url=f"http://localhost:{port}/ubuntu")
    y.sync()
    far.mmw("site", "apply", y.bundle(), "--root", f"*={big}")
    d, moved = archive_dir(root), big / f"127.0.0.1_{port}/ubuntu"

    def after():
        a.judge(moved, 2)
        far.mmw("site", "serve", NAME, iso(1), "--yes")
        a.judge(moved, 1)
        far.mmw("site", "forward", NAME)
        a.judge(moved, 2)
        verify(far, a)
    args = ("site", "move", NAME, "big", "--yes")
    copy(far.base, base / "saved")
    took = far.mmw(*args).took
    after()
    for i in range(HALF[0], KILLS, 2):
        copy(base / "saved", far.base)
        at = 0.15 + (took - 0.1) * i / (KILLS - 1)
        try:
            r = far.mmw(*args, kill_after=at, ok=None)
            a.judge(d, 2)                                     # the old root serves until tidy
            if r.killed:
                r = far.mmw(*args, ok=None)
                if r.returncode and "--break-lock" in r.stdout:
                    r = far.mmw(*args, "--break-lock", ok=None)
                if r.returncode and "already" not in r.stdout:
                    raise Failed(f"again: {far.log[-1]}")
            after()
        except lab.Crashed:
            raise
        except Failed as e:
            raise Failed(f"killed at {at:.2f}s of {took:.2f}s: {e}") from None


@killed("F5 sync killed")
def f5(base, a):
    a.publish(1, many("1.0"))
    c = Connected(base / "conn", a.up)
    c.sync()
    c.publish()
    a.publish(2, many("2.0"))
    d = archive_dir(c.pub)

    def during():
        c.publish(ok=None)                 # a cron publish right after the crash: old day or new, whole
        either(a, d, 1, 2)

    def after():
        c.publish()
        a.judge(d, 2)
        c.mmw("verify")
        c.publish("-n", "lab", "--as-of", iso(1))
        a.judge(d, 1)
    kills(base, c, ("sync", "--quiet"), during, after, a.notes)


@killed("F5b publish killed")
def f5b(base, a):
    a.publish(1, many("1.0"))
    c = Connected(base / "conn", a.up)
    c.sync()
    c.publish()
    a.publish(2, many("2.0"))
    c.sync()
    d = archive_dir(c.pub)
    kills(base, c, ("publish", "--quiet"), lambda: either(a, d, 1, 2), lambda: a.judge(d, 2), a.notes)


@killed("F6 bundle killed")
def f6(base, a):
    c, far, root = far_with_one(base, a)
    a.publish(2, many("2.0"))
    c.sync()
    copy(far.base, base / "far-saved")

    def during():
        for p in c.out.glob("*.tar"):
            assert p.stat().st_size
        for p in c.out.glob("*-to-*.tar"):   # a file under the final name must be a whole bundle
            far.mmw("site", "apply", p, "--dry-run")

    def after():
        copy(base / "far-saved", far.base)
        for p in sorted(c.out.glob("*-to-*.tar")):
            far.mmw("site", "apply", p)
        a.judge(archive_dir(root), 2)
    # Killed after the bundle was in place: whole (`during` checked it), and there is nothing to send again.
    kills(base, c, ("bundle",), during, after, a.notes, done=lambda: any(c.out.glob("*-to-*.tar")))


@killed("F7 conversion killed 1.3.0", "1.3.0")
@killed("F7 conversion killed 1.4.0", "1.4.0")
def f7(base, a, v):
    _, one, two_ = old_connected(base, a, v)
    far, root = Machine(base / "far", v), base / "far/root"
    far.mmw("site", "apply", one, "--root", f"*={root}")
    far.mmw("site", "apply", two_)
    far.version = "dev"
    d = archive_dir(root)

    def after():
        if (root / ".mmw/site/lock").exists():
            if " nothing " in far.mmw("site", "status").stdout:
                a.notes.append("F10: status says 'nothing' over a killed conversion")
            far.mmw("site", "verify", "--break-lock")
        served_right(far, a, root, 2, [1, 2])
    kills(base, far, ("site", "status"), lambda: a.judge(d, 2), after, a.notes)


class Small(Machine):
    """A machine whose every file is on a small tmpfs, in a container of the
    nginx image with the venv mounted read-only."""
    def __init__(self, base, mb: int):
        super().__init__(base)
        import os
        import sys
        self.name = f"mmw-acceptance-{os.getpid()}"
        py = (lab.WORK / "venvs/dev/bin/python").resolve().parents[1]
        links = lab.WORK / "venvs/dev/pyvenv.cfg"
        pyhome = [ln.split("=")[1].strip() for ln in links.read_text().splitlines() if ln.startswith("home")][0]
        mounts = [a for p in {str(lab.WORK / "venvs"), str(py), str(lab.Path(pyhome).parent)}
                  for a in ("-v", f"{p}:{p}:ro")]
        subprocess.run(["docker", "run", "-d", "--rm", "--name", self.name, "--network", "none", "-u", "1000:1000",
                        "--tmpfs", f"/small:size={mb}m,mode=1777", *mounts, "-v", f"{base}:/in:ro",
                        "--entrypoint", "sleep", "nginx:latest", "1200"], check=True, capture_output=True)
        _ = sys

    def sh(self, script, ok=True, wait=True):
        p = subprocess.Popen(["docker", "exec", self.name, "sh", "-c", script], stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, text=True)
        if not wait:
            return p
        out = p.communicate(timeout=200)[0]
        with open(self.base / "log.txt", "a") as f:
            f.write(f"$ {script} -> {p.returncode}\n{out}\n")
        if "Traceback (most recent" in out:
            raise Failed(f"traceback: {script}\n{out}")
        if ok is not None and (p.returncode == 0) != ok:
            raise Failed(f"expected {'success' if ok else 'refusal'}: {script} -> {p.returncode}\n{out}")
        return subprocess.CompletedProcess(script, p.returncode, out, None)

    def site(self, args, **kw):
        exe = lab.WORK / "venvs/dev/bin/mmw"
        return self.sh(f"cd /small && HOME=/small/home XDG_STATE_HOME=/small/state MMW_NO_UPDATE_CHECK=1 NO_COLOR=1 "
                       f"COLUMNS=200 TMPDIR=/small {exe} site {args}", **kw)

    def out(self, path):
        """The served tree, brought out for the judge."""
        dst = self.base / "out"
        shutil.rmtree(dst, ignore_errors=True)
        dst.mkdir()
        subprocess.run(f"docker exec {self.name} tar -C {path} --exclude=./.mmw -cf - . | tar -C {dst} -xf -",
                       shell=True, check=True)
        return archive_dir(dst)

    def close(self):
        subprocess.run(["docker", "rm", "-f", self.name], capture_output=True)


def big(a, base, n, mb):
    import os

    from debs import make_deb_with_data
    debs = [make_deb_with_data(base / f"big{n}", f"big{i}", f"{n}.0", os.urandom(1 << 20)) for i in range(mb)]
    a.up.republish({("noble", "main"): debs}, lab.day(n))
    a.days[n] = {("noble", "main"): [((p.name.split("_")[0], f"{n}.0", "amd64"), sha(p)) for p in debs]}


@scenario("F8 disk full during apply")
def f8(base, a):
    import time
    big(a, base, 1, 20)
    c = Connected(base / "conn", a.up)
    c.sync()
    one = c.bundle()
    big(a, base, 2, 40)
    c.sync()
    two_ = c.bundle()
    (base / "far").mkdir()
    for n, p in ((1, one), (2, two_)):
        shutil.copy(p, base / f"far/b{n}.tar")
    m = Small(base / "far", 90)
    try:
        m.site("apply /in/b1.tar --root '*'=/small/root")
        a.judge(m.out("/small/root"), 1)
        # Too little room from the start: refused before anything changes.
        m.sh("dd if=/dev/zero of=/small/fill bs=1M count=50 2>/dev/null")
        m.site("apply /in/b2.tar", ok=False)
        a.judge(m.out("/small/root"), 1)
        m.site("verify")
        # Room at the check, gone while it writes.
        for wait in (0.5, 0.7, 0.9):
            m.sh("rm -f /small/fill")
            p = m.site("apply /in/b2.tar", wait=False)
            time.sleep(wait)
            m.sh("dd if=/dev/zero of=/small/fill bs=1M 2>/dev/null", ok=None)
            out = p.communicate(timeout=100)[0]
            with open(m.base / "log.txt", "a") as f:
                f.write(f"apply while filling at {wait}s -> {p.returncode}\n{out}\n")
            if "Traceback (most recent" in out:
                raise Failed(f"traceback on a full disk:\n{out}")
            try:
                served = m.out("/small/root")          # a whole day, whichever: it may fill after the switch
                either(a, served, 1, 2) if p.returncode else a.judge(served, 2)
            except Failed as e:
                raise Failed(f"filled at {wait}s: exit {p.returncode}\n{out}\n{e}") from None
            if p.returncode and "/small/root" not in out and "'root'" not in out:
                a.notes.append("F11: a full disk said without the root's name")
            if not p.returncode:
                break
        m.sh("rm -f /small/fill")
        m.site("apply /in/b2.tar")
        a.judge(m.out("/small/root"), 2)
        m.site("verify")
        m.site("verify --points")
    finally:
        m.close()


@scenario("F8b disk full during adopt")
def f8b(base, a):
    big(a, base, 1, 10)
    (base / "far").mkdir()
    foreign(a, base / "far/tree")
    m = Small(base / "far", 60)
    try:
        m.sh("mkdir /small/root && cp -r /in/tree/. /small/root/ && dd if=/dev/zero of=/small/fill bs=4k 2>/dev/null; "
             "rm -f /small/none", ok=None)
        for free_kb in (0, 60, 200, 400):
            m.sh(f"truncate -s -{free_kb}K /small/fill", ok=None)
            r = m.site("adopt /small/root --yes", ok=None)
            a.judge(m.out("/small/root"), 1)
            if not r.returncode:
                break
        m.sh("rm -f /small/fill")
        if r.returncode:
            m.site("adopt /small/root --yes")
        a.judge(m.out("/small/root"), 1)
        m.site("verify")
        m.site("verify --points")
    finally:
        m.close()


def hook(a, fn):
    """`fn(path)` sees each upstream request first; True means answer 404."""
    base = a.up.server.RequestHandlerClass

    class H(base.func):
        def do_GET(self):
            if fn(self.path):
                self.send_error(404)
            else:
                super().do_GET()
    a.up.server.RequestHandlerClass = functools.partial(H, **base.keywords)

    def undo():
        a.up.server.RequestHandlerClass = base
    return undo


@scenario("G1 republished between two components")
def g1(base, a):
    c2 = lambda v: {("noble", "main"): [("tool", v, "amd64")], ("noble", "universe"): [("extra", v, "amd64")]}  # noqa: E731
    comps = ("main", "universe")
    a.publish(1, c2("1.0"))
    c = Connected(base / "conn", a.up, comps=comps)
    c.sync()
    c.publish()
    d = archive_dir(c.pub)
    a.judge(d, 1, comps=comps)
    a.publish(2, c2("2.0"))
    once, lock = [], threading.Lock()

    def move(path):
        with lock:
            if "/universe/" in path and "/by-hash/" not in path and not once or \
                    "/universe/" in path and not once:
                once.append(path)
                a.publish(3, c2("3.0"))
        return False
    undo = hook(a, move)
    r = c.sync(ok=None)
    undo()
    if not once:
        raise RuntimeError("the hook never fired")
    c.publish(ok=None)
    errs = []
    for n in (1, 2, 3):
        try:
            a.judge(d, n, comps=comps)
            break
        except Failed as e:
            errs.append(str(e)[:900])
    else:
        raise Failed("a mix of two days was published:\n" + "\n".join(errs) + r.stdout)
    c.sync()
    c.publish()
    a.judge(d, 3, comps=comps)
    far, root = Machine(base / "far"), base / "far/root"
    far.mmw("site", "apply", c.bundle(), "--root", f"*={root}")
    served_right(far, a, root, 3, comps=comps)


@scenario("G2 one architecture fails then recovers", arches=("amd64", "arm64"))
def g2(base, a):
    both = lambda v: {("noble", "main"): [("tool", v, "amd64"), ("armtool", v, "arm64")]}  # noqa: E731
    a.publish(1, both("1.0"))
    c = Connected(base / "conn", a.up)
    c.sync()
    c.publish()
    d = archive_dir(c.pub)
    a.publish(2, both("2.0"))
    undo = hook(a, lambda p: "arm64" in p)
    c.sync(ok=False)
    c.publish(ok=None)
    for arch in ("amd64", "arm64"):
        errs = []
        for n in (2, 1):
            try:
                a.judge(d, n, arch=arch)
                break
            except Failed as e:
                errs.append(str(e)[:900])
        else:
            raise Failed(f"{arch} broken after the other architecture failed:\n" + "\n".join(errs))
    undo()
    c.sync()
    c.publish()
    far, root = Machine(base / "far"), base / "far/root"
    far.mmw("site", "apply", c.bundle(), "--root", f"*={root}")
    for arch in ("amd64", "arm64"):
        a.judge(d, 2, arch=arch)
        a.judge(archive_dir(root), 2, arch=arch)


# ── H: upstream as it really is ──────────────────────────────────────────────

@scenario("H1 a Debian-shaped suite, day after day")
def h1(base, a):
    """Debian lists indexes naming files no client asks for (udebs, arch:all
    packages amd64 lacks). 1.5.7-1.5.13 froze every such suite."""
    import apt_upstream
    real = apt_upstream.release_text

    def debian(fields, files):
        extra = {}
        for rel, name in (("main/debian-installer/binary-amd64/Packages", "x_1_amd64.udeb"),
                          ("main/binary-all/Packages", "docs_1_all.deb")):
            body = (f"Package: x\nVersion: 1\nArchitecture: all\nFilename: pool/{name}\nSize: 1\n"
                    f"SHA256: {'0' * 64}\n\n").encode()
            path = a.up.root / "ubuntu/dists" / fields["Suite"] / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(body)
            extra[rel] = body
        return real({**fields, "Architectures": "all amd64", "No-Support-for-Architecture-all": "Packages"},
                    {**files, **extra})
    apt_upstream.release_text = debian
    try:
        a.publish(1, two("1.0"))
        c = Connected(base / "conn", a.up)
        far, root = Machine(base / "far"), base / "far/root"
        for n in (1, 2, 3):
            if n > 1:
                a.publish(n, two(f"{n}.0"))
            c.sync()
            c.publish()
            a.judge(archive_dir(c.pub), n)
            far.mmw("site", "apply", c.bundle(), *(["--root", f"*={root}"] if n == 1 else []))
            served_right(far, a, root, n, kept=range(1, n))
        dates = c.mmw("history").stdout
        if any(iso(n) not in dates for n in (1, 2, 3)):
            raise Failed(f"a day is missing from history:\n{dates}")
    finally:
        apt_upstream.release_text = real


@scenario("H2 a Release somebody else signed, then an older one")
def h2(base, a):
    a.publish(1, two("1.0"))
    c = Connected(base / "conn", a.up)
    c.sync()
    a.publish(3, two("3.0"))
    a.up.keyring.generate("mallory")
    d = a.up.root / "ubuntu/dists/noble"
    body = (d / "Release").read_bytes()
    (d / "InRelease").write_bytes(a.up.keyring.clearsign("mallory", body))
    (d / "Release.gpg").write_bytes(a.up.keyring.detach_sign("mallory", body))
    said = c.sync().stdout + c.mmw("history").stdout
    if said.count("signature doesn't verify") != 2:
        raise Failed(f"a stranger's signature wasn't said and marked:\n{said}")
    a.publish(4, two("4.0"))
    c.sync()
    a.publish(2, two("2.0"))
    if "older Release" not in c.sync().stdout:
        raise Failed(c.log[-1])
    c.publish()
    a.judge(archive_dir(c.pub), 4)
    far, root = Machine(base / "far"), base / "far/root"
    far.mmw("site", "apply", c.bundle(), "--root", f"*={root}")
    served_right(far, a, root, 4)


_ = (Archive, sha)
