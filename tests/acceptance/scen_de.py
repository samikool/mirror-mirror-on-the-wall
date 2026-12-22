"""A4: a wheelhouse. D: messy adopted trees. E: two networks, one site."""
import functools
import lzma
import shutil
import subprocess

import lab
from bandersnatch_tree import make_tree as bandersnatch
from debs import make_deb
from dists import make_wheel, wheel_bytes
from lab import Archive, Connected, Failed, Machine, archive_dir, iso, pip_judge, served_right, sha, two
from scen_abc import foreign, key_file, scenario as _scenario

SCENARIOS = {}
scenario = functools.partial(_scenario, into=SCENARIOS)
NAME = lab.REPO_NAME


def host_of(a):
    return a.up.url.split("//")[1].split("/")[0].replace(":", "_")


@scenario("A4 wheelhouse with no bundle")
def a4(base, a):
    a.publish(1, two("1.0"))
    far, root = Machine(base / "far"), base / "far/root"
    tree = foreign(a, root)
    far.mmw("site", "adopt", root, "--key", key_file(a, base), "--yes")
    w1 = make_wheel(base / "wh", "Foo_Bar", "1.0")
    far.mmw("site", "packages", "add", base / "wh")
    pip_judge(root, base, {"foo-bar": ("1.0", sha(w1))})
    w2 = make_wheel(base / "wh2", "Foo_Bar", "2.0")
    far.mmw("site", "packages", "add", base / "wh2")
    pip_judge(root, base, {"foo-bar": ("1.0", sha(w1)), "Foo.Bar": ("2.0", sha(w2))})
    a.judge(tree, 1)
    lab.verify(far, a)


@scenario("A4b wheelhouse on a machine with no mirror")
def a4b(base, a):
    far, root = Machine(base / "far"), base / "far/root"
    w = make_wheel(base / "wh", "foo", "1.0")
    r = far.mmw("site", "packages", "add", base / "wh", ok=False)
    if "--root PATH" not in r.stdout:
        raise Failed(f"doesn't say where a mirror can be made:\n{r.stdout}")
    far.mmw("site", "packages", "add", base / "wh", "--root", root)
    foo = {"foo": ("1.0", sha(w))}
    pip_judge(root, base, foo)
    lab.verify(far, a)
    # An APT-only bundle claims the mirror: pypi.org stays served, and in nginx.
    a.publish(1, two("1.0"))
    c = Connected(base / "conn", a.up)
    c.sync()
    far.mmw("site", "apply", c.bundle(), "--root", f"*={root}")
    a.judge(archive_dir(root), 1)
    pip_judge(root, base, foo)
    conf = (root / "nginx/mirror.conf").read_text()
    for h in ("pypi.org", "files.pythonhosted.org", "127.0.0.1"):
        if not lab.re.search(rf"server_name [^;]*{lab.re.escape(h)}", conf):
            raise Failed(f"nginx lost {h} after an APT-only bundle")
    w2 = make_wheel(base / "wh2", "bar", "2.0")
    far.mmw("site", "packages", "add", base / "wh2")
    pip_judge(root, base, {**foo, "bar": ("2.0", sha(w2))})
    served_right(far, a, root, 1, [1])


@scenario("D1 three copies of one suite")
def d1(base, a):
    for n in (1, 2, 3):
        a.publish(n, two(f"{n}.0"))
        foreign(a, base / f"copies/c{n}")
    far, root = Machine(base / "far"), base / "far/root"
    root.mkdir()
    far.mmw("site", "adopt", base / "copies", "--root", root, "--as",
            f"{host_of(a).replace('_', ':')}/ubuntu", "--key", key_file(a, base), "--yes")
    a.judge(archive_dir(root), 3)
    served_right(far, a, root, 3, [1, 2, 3], repo="Ubuntu")
    a.publish(4, two("4.0"))
    c = Connected(base / "conn", a.up)
    c.sync()
    far.mmw("site", "apply", c.bundle())
    served_right(far, a, root, 4, [1, 3], repo="Ubuntu")


def damage(kind, tree):
    if kind == "missing deb":
        next(tree.glob("pool/**/tool_*.deb")).unlink()
    elif kind == "changed deb":
        p = next(tree.glob("pool/**/tool_*.deb"))
        b = bytearray(p.read_bytes())
        b[-30] ^= 1
        p.write_bytes(b)
    elif kind == "truncated Packages":
        for p in tree.glob("dists/noble/main/binary-amd64/Packages*"):
            p.write_bytes(p.read_bytes()[:40])
        shutil.rmtree(tree / "dists/noble/main/binary-amd64/by-hash")
    elif kind == "no signatures":
        (tree / "dists/noble/Release.gpg").unlink()
        (tree / "dists/noble/InRelease").unlink()
    elif kind == "no by-hash":
        shutil.rmtree(tree / "dists/noble/main/binary-amd64/by-hash")
    elif kind == "stale xz":
        (tree / "dists/noble/main/binary-amd64/Packages.xz").write_bytes(lzma.compress(b"Package: old\n"))


for _kind in ("missing deb", "changed deb", "truncated Packages", "no signatures", "no by-hash", "stale xz"):
    @scenario(f"D2 {_kind}", _kind)
    def d2(base, a, kind):
        a.publish(1, two("1.0"))
        far, root = Machine(base / "far"), base / "far/root"
        tree = foreign(a, root)
        damage(kind, tree)
        far.mmw("site", "adopt", root, "--key", key_file(a, base), "--yes")
        st = far.mmw("site", "status", ok=None)
        far.mmw("site", "verify", "--points", ok=None)
        # The same Release arrives clean: the point is repaired and serves.
        c = Connected(base / "conn", a.up)
        c.sync()
        b1 = c.bundle()
        far.mmw("site", "apply", b1)
        try:
            a.judge(tree, 1)
        except Failed as e:
            raise Failed(f"not repaired by the clean bundle: {e}\n{st.stdout}") from None
        far.mmw("site", "verify", "--points")
        a.publish(2, two("2.0"))
        c.sync()
        far.mmw("site", "apply", c.bundle())
        served_right(far, a, root, 2, [1], at=tree, repo="Ubuntu")


@scenario("D3a symlinked top folder")
def d3a(base, a):
    a.publish(1, two("1.0"))
    far, root = Machine(base / "far"), base / "far/root"
    host = foreign(a, base / "disk2").parent
    root.mkdir()
    (root / host.name).symlink_to(host)
    r = far.mmw("site", "adopt", root, "--key", key_file(a, base), "--yes", ok=False)
    told = lab.re.search(r"mmw site adopt (\S+/disk2)$", r.stdout, lab.re.M)
    if not told:
        raise Failed(f"doesn't say the link was skipped, nor what to adopt:\n{r.stdout}")
    disk2 = lab.Path(told[1])
    far.mmw("site", "adopt", disk2, "--key", key_file(a, base), "--yes")
    served_right(far, a, disk2, 1, [1], at=disk2 / host.name / "ubuntu", repo="Ubuntu")


@scenario("D3b two hostnames of one archive, merged")
def d3b(base, a):
    far, root = Machine(base / "far"), base / "far/root"
    a.publish(1, two("1.0"))
    old = root / "old.example.org/ubuntu"
    shutil.copytree(a.up.root / "ubuntu", old)
    a.publish(2, two("2.0"))
    new = root / "new.example.org/ubuntu"
    shutil.copytree(a.up.root / "ubuntu", new)
    far.mmw("site", "adopt", root, "--key", key_file(a, base), "--yes")
    a.judge(new, 2)
    a.judge(old, 1)                                      # not served any more, and not touched
    served_right(far, a, root, 2, [1, 2], at=new, repo="Ubuntu")


@scenario("D3c the in-place copy is the older one")
def d3c(base, a):
    far, root = Machine(base / "far"), base / "far/root"
    a.publish(1, two("1.0"))
    tree = foreign(a, root)
    a.publish(2, two("2.0"))
    shutil.copytree(a.up.root / "ubuntu", root / "incoming/ubuntu")
    far.mmw("site", "adopt", root, "--as", f"{host_of(a)}/ubuntu", "--key", key_file(a, base), "--yes")
    served_right(far, a, root, 2, [1, 2], at=tree, repo="Ubuntu")


@scenario("D3d another folder adopted onto a tree never adopted")
def d3d(base, a):
    far, root = Machine(base / "far"), base / "far/root"
    a.publish(1, two("1.0", "jammy"))
    far.mmw("site", "adopt", foreign(a, base / "far/x").parents[1], "--root", root, "--as", "first.example.org/ubuntu",
            "--key", key_file(a, base), "--yes")
    a.publish(2, two("2.0"))
    tree = foreign(a, root)                              # put there by hand since
    a.publish(1, two("1.0"))
    foreign(a, base / "older")
    args = ("site", "adopt", base / "older", "--as", f"{host_of(a)}/ubuntu", "--key", key_file(a, base), "--yes")
    far.mmw(*args, ok=False)
    a.judge(tree, 2)
    far.mmw("site", "adopt", tree, "--as", f"{host_of(a)}/ubuntu", "--key", key_file(a, base), "--yes")
    far.mmw(*args)
    a.judge(tree, 2)
    lab.verify(far, a)


@scenario("D4 apt and PyPI in one folder")
def d4(base, a):
    from vscodeoffline_tree import extension, make_tree as vsc, version
    a.publish(1, two("1.0"))
    far, root = Machine(base / "far"), base / "far/root"
    tree = foreign(a, root)
    whl = wheel_bytes("foo", "1.0")
    bandersnatch(root / "bandersnatch", {"foo": [("foo-1.0-py3-none-any.whl", whl)]}, metadata=False)
    ext = extension("acme", "tool", [version("acme", "tool", "1.0.0")])
    vsc(root / "vscodeoffline", [ext], [], updated=None)
    far.mmw("site", "adopt", root, "--key", key_file(a, base), "--yes")
    a.judge(tree, 1)
    import hashlib
    pip_judge(root, base, {"foo": ("1.0", hashlib.sha256(whl).hexdigest())})
    far.mmw("site", "status")
    lab.verify(far, a)


def both(ver, suites=("noble",)):
    return {(s, "main"): [("tool", ver, "amd64"), ("armtool", ver, "arm64"), ("doc", ver, "all")] for s in suites}


ARM = ("amd64", "arm64")


def two_nets(base, a, **kw2):
    x = Connected(base / "a", a.up, network="oak", arches=("amd64",))
    y = Connected(base / "b", a.up, network="elm", **{"arches": ("arm64",), **kw2})
    return x, y, Machine(base / "far"), base / "far/root"


@scenario("E1 different architectures, both served", arches=ARM)
def e1(base, a):
    a.publish(1, both("1.0"))
    x, y, far, root = two_nets(base, a)
    x.sync()
    y.sync()
    far.mmw("site", "apply", x.bundle(), "--root", f"*={root}")
    far.mmw("site", "apply", y.bundle())
    d = archive_dir(root)
    for arch in ARM:
        a.judge(d, 1, arch=arch)
    a.publish(2, both("2.0"))
    x.sync()
    y.sync()
    far.mmw("site", "apply", y.bundle())
    a.judge(d, 2, arch="arm64")
    far.mmw("site", "verify", "--points", ok=None)
    far.mmw("site", "apply", x.bundle())
    for arch in ARM:
        a.judge(d, 2, arch=arch)
    far.mmw("site", "serve", NAME, iso(1), "--yes")
    for arch in ARM:
        a.judge(d, 1, arch=arch)
    far.mmw("site", "forward", NAME)
    lab.verify(far, a)


@scenario("E2 one network drops a suite")
def e2(base, a):
    suites = ("noble", "jammy")
    c = lambda v: {**two(v), **two(v, "jammy")}  # noqa: E731
    a.publish(1, c("1.0"))
    x = Connected(base / "a", a.up, network="oak", suites=suites)
    y = Connected(base / "b", a.up, network="elm", suites=suites)
    far, root = Machine(base / "far"), base / "far/root"
    x.sync()
    y.sync()
    far.mmw("site", "apply", x.bundle(), "--root", f"*={root}")
    far.mmw("site", "apply", y.bundle())
    x.toml = x.toml.replace('["noble", "jammy"]', '["noble"]')
    x.write()
    a.publish(2, c("2.0"))
    x.sync()
    y.sync()
    far.mmw("site", "apply", x.bundle())
    d = archive_dir(root)
    a.judge(d, 2)
    a.judge(d, 1, "jammy")
    far.mmw("site", "apply", y.bundle())
    a.judge(d, 2)
    a.judge(d, 2, "jammy")
    lab.verify(far, a)


@scenario("E3 interleaved bundles, one older")
def e3(base, a):
    x, y, far, root = two_nets(base, a, arches=("amd64",))
    bx, by = {}, {}
    for n in range(1, 5):
        a.publish(n, two(f"{n}.0"))
        m, b = ((x, bx) if n % 2 else (y, by))
        m.sync()
        b[n] = m.bundle()
    far.mmw("site", "apply", bx[1], "--root", f"*={root}")
    d = archive_dir(root)
    for b, newest in ((bx[3], 3), (by[2], 3), (by[4], 4), (bx[1], 4), (by[2], 4)):
        far.mmw("site", "apply", b)
        a.judge(d, newest)
    served_right(far, a, root, 4, [1, 2, 3, 4])


@scenario("E4 two URLs merged, then a bundle for each")
def e4(base, a):
    a.publish(1, two("1.0"))
    port = a.up.url.split(":")[2].split("/")[0]
    x = Connected(base / "a", a.up, network="oak")
    y = Connected(base / "b", a.up, network="oak", url=f"http://localhost:{port}/ubuntu")
    far, root = Machine(base / "far"), base / "far/root"
    x.sync()
    far.mmw("site", "apply", x.bundle(), "--root", f"*={root}")
    a.publish(2, two("2.0"))
    y.sync()
    far.mmw("site", "apply", y.bundle(), "--root", f"*={root}")
    old, new = root / f"127.0.0.1_{port}/ubuntu", root / f"localhost_{port}/ubuntu"
    far.mmw("site", "status")
    far.mmw("site", "merge", NAME, "localhost", "--yes")
    a.judge(new, 2)
    a.publish(3, two("3.0"))
    y.sync()
    far.mmw("site", "apply", y.bundle())
    a.judge(new, 3)
    a.publish(4, two("4.0"))
    x.sync()
    r = far.mmw("site", "apply", x.bundle(), ok=None)
    if r.returncode:                         # said, not half-done: the merged one still serves
        (base / "refused.txt").write_text(r.stdout)
        a.judge(new, 3)
    else:
        (base / "applied.txt").write_text(r.stdout)
        if (old / "dists").exists():
            a.judge(old, 4)
        a.judge(new, 4 if "→" in r.stdout and not (old / "dists").exists() else 3)
    lab.verify(far, a)


@scenario("E5 a site layer on a repository two networks bring", arches=ARM)
def e5(base, a):
    a.publish(1, both("1.0"))
    x, y, far, root = two_nets(base, a)
    x.sync()
    y.sync()
    far.mmw("site", "apply", x.bundle(), "--root", f"*={root}")
    far.mmw("site", "apply", y.bundle())
    far.mmw("site", "signing-key", "generate", "site")
    key = far.mmw("site", "signing-key", "export", "site").stdout
    key = key[key.index("-----BEGIN"):]
    ours = make_deb(base / "ours", "ours", "1.0")
    far.mmw("site", "packages", "add", ours, "--repo", NAME, "--resign", "site")
    d, plus = archive_dir(root), {"ours": ("1.0", sha(ours))}
    a.judge(d, 1, key=key, plus=plus)
    a.judge(d, 1, arch="arm64", key=key)
    a.publish(2, both("2.0"))
    for m in (y, x):
        m.sync()
        far.mmw("site", "apply", m.bundle())
        if m is y:
            a.judge(d, 2, arch="arm64", key=key)
    a.judge(d, 2, key=key, plus=plus)
    a.judge(d, 2, arch="arm64", key=key)
    far.mmw("site", "serve", NAME, iso(1), "--yes")
    a.judge(d, 1, key=key, plus=plus)
    far.mmw("site", "forward", NAME)
    a.judge(d, 2, key=key, plus=plus)
    lab.verify(far, a)


_ = (Archive, subprocess)
