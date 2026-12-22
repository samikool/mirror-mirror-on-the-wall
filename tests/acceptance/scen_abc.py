"""A: an empty far side. B: upgrades. C: version skew."""
import shutil

from lab import OLD, Archive, Connected, Failed, Machine, archive_dir, far_net, iso, served_right, two

SCENARIOS = {}


def scenario(name, *args, arches=("amd64",), into=None):
    def deco(fn):
        def run(base):
            a = Archive(base / "up", arches)
            try:
                fn(base, a, *args)
                if a.notes:
                    raise Failed("; ".join(sorted(set(a.notes))))
            finally:
                a.up.close()
        (SCENARIOS if into is None else into)[name] = run
        return fn
    return deco


def each(name, versions=OLD):
    def deco(fn):
        for v in versions:
            scenario(f"{name} {v}", v)(fn)
        return fn
    return deco


@scenario("A1 first bundle")
def a1(base, a):
    a.publish(1, two("1.0"))
    c = Connected(base / "conn", a.up)
    c.extra_env = {}
    c.sync()
    far, root = Machine(base / "far"), base / "far/root"
    far.mmw("site", "apply", c.bundle(), "--root", f"*={root}")
    served_right(far, a, root, 1, [1])
    a.publish(2, two("2.0"))
    c.sync()
    far.mmw("site", "apply", c.bundle())
    served_right(far, a, root, 2, [1, 2])


def foreign(a, root):
    """Today's upstream, as apt-mirror or rsync would leave it."""
    host = root / a.up.url.split("//")[1].split("/")[0].replace(":", "_")
    shutil.copytree(a.up.root / "ubuntu", host / "ubuntu", dirs_exist_ok=False)
    return host / "ubuntu"


def key_file(a, base):
    p = base / "up.asc"
    p.write_text(a.up.key_armor)
    return p


@scenario("A2 adopt in place, then bundle claims (A3)")
def a2(base, a):
    a.publish(1, two("1.0"))
    far, root = Machine(base / "far"), base / "far/root"
    tree = foreign(a, root)
    far.mmw("site", "adopt", root, "--key", key_file(a, base), "--yes")
    a.judge(tree, 1)
    far.mmw("site", "verify")
    far.mmw("site", "verify", "--points")
    a.publish(2, two("2.0"))
    c = Connected(base / "conn", a.up)
    c.sync()
    far.mmw("site", "apply", c.bundle())
    served_right(far, a, root, 2, [1], at=tree, repo="Ubuntu")


@scenario("A2b adopt a second folder, roll back")
def a2b(base, a):
    a.publish(1, two("1.0"))
    far, root = Machine(base / "far"), base / "far/root"
    tree = foreign(a, root)
    far.mmw("site", "adopt", root, "--key", key_file(a, base), "--yes")
    a.publish(2, two("2.0"))
    foreign(a, base / "newer")
    host = a.up.url.split("//")[1].split("/")[0]
    far.mmw("site", "adopt", base / "newer", "--key", key_file(a, base), "--as", f"{host}/ubuntu", "--yes")
    a.judge(tree, 2)
    far.mmw("site", "verify", "--points")


def old_connected(base, a, v):
    c = Connected(base / "conn", a.up, v, extra_net=far_net(v))
    a.publish(1, two("1.0"))
    c.sync()
    c.publish()
    b1 = c.bundle()
    a.publish(2, two("2.0"))
    c.sync()
    c.publish()
    return c, b1, c.bundle()


@each("B1 far side upgraded")
def b1(base, a, v):
    c, one, two_ = old_connected(base, a, v)
    far, root = Machine(base / "far", v), base / "far/root"
    far.mmw("site", "apply", one, "--root", f"*={root}")
    far.mmw("site", "apply", two_)
    a.judge(archive_dir(root), 2)
    far.version = "dev"
    far.mmw("site", "status")
    served_right(far, a, root, 2, [1, 2])
    a.publish(3, two("3.0"))
    c.version = "dev"
    c.sync()
    far.mmw("site", "apply", c.bundle())
    served_right(far, a, root, 3, [1, 2, 3])


@each("B1h held far side upgraded")
def b1h(base, a, v):
    c, one, two_ = old_connected(base, a, v)
    far, root = Machine(base / "far", v), base / "far/root"
    far.mmw("site", "apply", one, "--root", f"*={root}")
    far.mmw("site", "hold", "0-127")
    far.mmw("site", "apply", two_)
    a.judge(archive_dir(root), 1)
    far.version = "dev"
    far.mmw("site", "status")
    a.judge(archive_dir(root), 1)
    a.publish(3, two("3.0"))
    c.version = "dev"
    c.sync()
    far.mmw("site", "apply", c.bundle())
    a.judge(archive_dir(root), 1)
    far.mmw("site", "forward", "0-127")
    served_right(far, a, root, 3, [1, 2])


@each("B2 connected side upgraded")
def b2(base, a, v):
    c, one, two_ = old_connected(base, a, v)
    far, root = Machine(base / "far"), base / "far/root"
    far.mmw("site", "apply", one, "--root", f"*={root}")
    far.mmw("site", "apply", two_)
    c.version = "dev"
    c.mmw("history")
    for n in (1, 2):
        c.publish("-n", "lab", "--as-of", iso(n))
        a.judge(archive_dir(c.pub), n)
    a.publish(3, two("3.0"))
    c.sync()
    c.publish()
    a.judge(archive_dir(c.pub), 3)
    c.mmw("verify")
    far.mmw("site", "apply", c.bundle())
    served_right(far, a, root, 3, [1, 2])


@each("B3 published tree adopted")
def b3(base, a, v):
    c = Connected(base / "conn", a.up, v)
    a.publish(1, two("1.0"))
    c.sync()
    c.publish()
    far, root = Machine(base / "far"), base / "far/root"
    shutil.copytree(c.pub, root)
    far.mmw("site", "adopt", root, "--yes")
    a.judge(archive_dir(root), 1)
    c.version = "dev"
    a.publish(2, two("2.0"))
    c.sync()
    far.mmw("site", "apply", c.bundle())
    served_right(far, a, root, 2, [1])


@each("C1 old bundle, new far side")
def c1(base, a, v):
    _, one, two_ = old_connected(base, a, v)
    far, root = Machine(base / "far"), base / "far/root"
    far.mmw("site", "apply", one, "--root", f"*={root}")
    served_right(far, a, root, 1, [1])
    far.mmw("site", "apply", two_)
    served_right(far, a, root, 2, [1, 2])


@each("C1o old bundles out of order")
def c1o(base, a, v):
    c, one, two_ = old_connected(base, a, v)
    a.publish(3, two("3.0"))
    c.sync()
    three = c.bundle()
    far, root = Machine(base / "far"), base / "far/root"
    r = far.mmw("site", "apply", two_, "--root", f"*={root}", ok=None)
    if r.returncode and "--from" in r.stdout:
        a.notes.append("F2: advice names the retired --from")
    far.mmw("site", "apply", one, "--root", f"*={root}")
    far.mmw("site", "apply", three)
    a.judge(archive_dir(root), 3)
    far.mmw("site", "apply", two_)
    served_right(far, a, root, 3, [1, 2, 3])


def tree_state(root):
    return {str(p.relative_to(root)): (p.stat().st_size, p.stat().st_ino) for p in sorted(root.rglob("*"))
            if p.is_file() and not p.is_symlink() and "lock" not in p.name}


@each("C2 new bundle, old far side (C3 update)")
def c2(base, a, v):
    c = Connected(base / "conn", a.up, v, extra_net=far_net(v))
    a.publish(1, two("1.0"))
    c.sync()
    far, root = Machine(base / "far", v), base / "far/root"
    far.mmw("site", "apply", c.bundle(), "--root", f"*={root}")
    c.version = "dev"
    a.publish(2, two("2.0"))
    c.sync()
    b = c.bundle()
    before = tree_state(root)
    try:
        r = far.mmw("site", "apply", b, ok=None)
    except Failed as e:
        if v not in ("1.3.0", "1.4.0") or "argument 'points'" not in str(e):
            raise
        r = None                         # F3: released code's traceback; update there first (upgrading.md)
    if r is None:
        if tree_state(root) != before:
            raise Failed(f"{v} crashed and changed the root")
        far.version = "dev"
        far.mmw("site", "apply", b)
    elif r.returncode:
        if tree_state(root) != before:
            raise Failed(f"{v} refused but changed the root:\n{r.stdout}")
        a.judge(archive_dir(root), 1)
        if "mmw" not in r.stdout or not any(w in r.stdout.lower() for w in ("update", "newer", "install")):
            raise Failed(f"{v}'s refusal doesn't say to update mmw:\n{r.stdout}")
        (base / "refused.txt").write_text(r.stdout)
        far.version = "dev"
        far.mmw("site", "apply", b)
    else:
        a.judge(archive_dir(root), 2)
        far.mmw("site", "verify")
        far.version = "dev"
    served_right(far, a, root, 2, [1])



@scenario("C3 updated by the real installer")
def c3(base, a):
    """An old far side, updated with install.sh as the refusal says (needs the network once, for uv and Python)."""
    import subprocess

    import lab
    a.publish(1, two("1.0"))
    c = Connected(base / "conn", a.up, "1.4.0", extra_net=far_net("1.4.0"))
    c.sync()
    far, root = Machine(base / "far", "1.4.0"), base / "far/root"
    far.mmw("site", "apply", c.bundle(), "--root", f"*={root}")
    c.version = "dev"
    a.publish(2, two("2.0"))
    c.sync()
    b = c.bundle()
    [wheel] = (lab.WORK / "dist").glob("*.whl")
    c.mmw("installer", "--runtime-wheel", wheel, "--out", base / "carry", timeout=600)
    [tar] = (base / "carry").glob("mmw-*.tar")
    far.version = "dev"
    env = {**far.env(), "PATH": "/usr/bin:/bin"}
    subprocess.run(["tar", "-xf", str(tar), "-C", str(far.base)], check=True)
    [sh] = far.base.glob("mmw-*/install.sh")
    r = subprocess.run(["sh", str(sh)], env=env, capture_output=True, text=True, timeout=300)
    exe = far.base / "home/.local/bin/mmw"
    if r.returncode or not exe.exists():
        raise Failed(f"install.sh: {r.stdout}{r.stderr}")
    for args in (("apply", str(b)), ("verify",), ("verify", "--points")):
        r = subprocess.run([str(exe), "site", *args], env=env, capture_output=True, text=True, timeout=300)
        if r.returncode:
            raise Failed(f"installed mmw site {args}: {r.stdout}{r.stderr}")
    served_right(far, a, root, 2, [1])


@scenario("A3b bundle claims one of two adopted repositories")
def a3b(base, a):
    """nginx must still serve the adopted host the bundle knows nothing of."""
    a.publish(1, two("1.0", "jammy"))
    far, root = Machine(base / "far"), base / "far/root"
    other = root / "other.example.org/ubuntu"
    shutil.copytree(a.up.root / "ubuntu", other)
    a.publish(2, two("2.0"))
    tree = foreign(a, root)
    far.mmw("site", "adopt", root, "--key", key_file(a, base), "--yes")
    conf = root / "nginx/mirror.conf"
    hosts = ("server_name other.example.org", "server_name 127.0.0.1")
    if missing := [h for h in hosts if h not in conf.read_text()]:
        raise Failed(f"after adopt, nginx lacks {missing}")
    c = Connected(base / "conn", a.up)
    c.sync()
    far.mmw("site", "apply", c.bundle())
    a.judge(tree, 2)
    a.judge(other, 1, "jammy")
    if missing := [h for h in hosts if h not in conf.read_text()]:
        raise Failed(f"after the bundle, nginx no longer serves {missing}: adopted, still listed, unreachable\n"
                     + far.mmw("site", "status").stdout)


@scenario("A5 bundle applied onto a mirror never adopted")
def a5(base, a):
    """It must not replace files mmw has no copy of; the refusal's advice must lead to a served mirror."""
    a.publish(2, two("2.0"))
    far, root = Machine(base / "far"), base / "far/root"
    tree = foreign(a, root)
    before = {p: p.read_bytes() for p in tree.rglob("*") if p.is_file()}
    a.publish(1, two("1.0"))                              # the bundle is of an older day than the tree
    c = Connected(base / "conn", a.up)
    c.sync()
    b = c.bundle()
    r = far.mmw("site", "apply", b, "--root", f"*={root}", ok=None)
    if lost := [str(p.relative_to(root)) for p, data in before.items() if not p.exists() or p.read_bytes() != data]:
        raise Failed(f"apply replaced {len(lost)} file(s) of a mirror it never adopted: {lost[:4]}\n{r.stdout}")
    if "mmw site adopt" not in r.stdout:
        raise Failed(f"doesn't say to adopt it:\n{r.stdout}")
    far.mmw("site", "adopt", root, "--key", key_file(a, base), "--yes")
    far.mmw("site", "apply", b)
    a.judge(tree, 2)
    served_right(far, a, root, 2, [1], at=tree, repo="Ubuntu")
