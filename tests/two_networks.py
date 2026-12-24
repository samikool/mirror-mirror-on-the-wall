"""One far side fed by two networks, each with its own part of an APT suite,
of PyPI or of VS Code: bundles of any day, by hand, and what clients then see."""
import gzip
import hashlib
import json
import re

from site_format3 import write_format3

from mmw.core.config import normalize_url
from mmw.providers.pypi.records import Record
from mmw.providers.pypi.simple import point_pages
from mmw.providers.vscode.provider import MALICIOUS_URL, asset_repo_path
from mmw.site.apply import apply_to_set
from mmw.site.mset import open_set
from mmw.site.tracks import PointDraft, content_ident, split_tracks

URL = "https://u.test/debian"
KEY = normalize_url(URL)
BASE = "u.test/debian"


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def at(n: int, hour: int = 0) -> str:
    return f"202611{n:02d}T{hour:02d}0000Z"


def apt(n: int, arches, comps=("main",), *, every=("amd64", "arm64"), every_comps=("main", "universe"), hour=0,
        suite="noble"):
    """Upstream's day `n` as a network that takes `arches` and `comps` of it holds it."""
    files, blobs, listed = {}, {}, []

    def put(rel, body):
        files[f"{BASE}/{rel}"] = sha(body)
        blobs[sha(body)] = body
    for comp in every_comps:
        for arch in every:
            deb = f"{comp} {arch} {n} {hour}".encode() * 5
            pool = f"pool/{comp}/tool_{n}.{hour}_{arch}.deb"
            text = (f"Package: tool-{comp}\nVersion: {n}.{hour}\nArchitecture: {arch}\nFilename: {pool}\n"
                    f"Size: {len(deb)}\nSHA256: {sha(deb)}\n\n").encode()
            mine = [(f"{comp}/binary-{arch}/Packages.gz", gzip.compress(text, mtime=0)),
                    (f"{comp}/Contents-{arch}.gz", gzip.compress(f"{arch} {n}.{hour}".encode(), mtime=0))]
            listed += mine
            if arch in arches and comp in comps:
                put(pool, deb)
                for rel, body in mine:
                    put(f"dists/{suite}/{rel}", body)
        tr = (f"{comp}/i18n/Translation-en.gz", gzip.compress(f"{comp} {n}.{hour}".encode(), mtime=0))
        listed.append(tr)
        if comp in comps:
            put(f"dists/{suite}/{tr[0]}", tr[1])
    release = (f"Origin: U\nLabel: U\nSuite: {suite}\nCodename: {suite}\nDate: {n:02d} Nov 2026 {hour:02d}:00:00 UTC\n"
               f"Architectures: {' '.join(every)}\nComponents: {' '.join(every_comps)}\nAcquire-By-Hash: yes\nSHA256:\n"
               + "".join(f" {sha(b)} {len(b)} {rel}\n" for rel, b in listed)).encode()
    put(f"dists/{suite}/Release", release)
    (draft,) = split_tracks(files, [BASE], lambda p: blobs.get(files.get(p)), at(n))
    return draft, blobs


def apt_bundle(folder, network, n, arches, comps=("main",), *, made=None, **kw):
    draft, blobs = apt(n, arches, comps, **kw)
    created = made or at(n, 6)
    return write_format3(folder / f"{network}-{created}.tar", network, {KEY: ("U", [BASE], [(draft, created, None)])},
                         blobs, created=created, selection=True)


def record(name, version, *, body=None, tag="py3-none-any", **kw) -> tuple[Record, bytes]:
    body = body or f"{name} {version} {tag}".encode()
    fn = f"{name}-{version}-{tag}.whl"
    h = hashlib.blake2b(body, digest_size=32).hexdigest()
    return Record(project=name, version=version, filename=fn, sha256=sha(body), size=len(body),
                  url=f"https://files.pythonhosted.org/packages/{h[:2]}/{h[2:4]}/{h[4:]}/{fn}",
                  requires_python=kw.get("requires_python"), yanked=kw.get("yanked", False),
                  metadata_sha256=sha(b"meta " + body), upload_time=None), body


def pypi_bundle(folder, network, n, records, *, made=None):
    files, blobs, recs = {}, {}, {}
    for rec, body in records:
        path = rec.url.split("://")[1]
        recs[path] = rec
        for p, b in ((path, body), (path + ".metadata", b"meta " + body)):
            files[p], blobs[sha(b)] = sha(b), b
    for p, b in point_pages(set(files), recs).items():
        files[p], blobs[sha(b)] = sha(b), b
    created = made or at(n)
    draft = PointDraft("", content_ident(files), created, {}, files)
    return write_format3(folder / f"{network}-{created}.tar", network, {"pypi": ("PyPI", ["files.pythonhosted.org"], [
        (draft, created, None)])}, blobs, created=created, selection=True)


def extension(ident, version, platform=None, *, body=None) -> tuple[dict, dict[str, bytes]]:
    pub, name = ident.split(".")
    base = f"https://{pub}.gallerycdn.vsassets.io/extensions/{pub}/{name}/{version}/{platform or 'any'}"
    src = f"{base}/Microsoft.VisualStudio.Services.VSIXPackage"
    v = {"version": version, "assetUri": base, "files": [
        {"assetType": "Microsoft.VisualStudio.Services.VSIXPackage", "source": src}]}
    if platform:
        v["targetPlatform"] = platform
    return ({"publisher": {"publisherName": pub}, "extensionName": name, "displayName": f"{ident} {version}",
             "versions": [v]}, {asset_repo_path(src): body or f"{ident} {version} {platform}".encode()})


def vscode_bundle(folder, network, n, extensions, *, builds=(), malicious=None, made=None):
    """`builds`: (identity, commit) — the last of an identity is its latest."""
    bodies, catalog, updates = {}, {}, {}
    for ext, assets in extensions:
        ident = f"{ext['publisher']['publisherName']}.{ext['extensionName']}"
        have = catalog.setdefault(ident, {**ext, "versions": []})
        have["versions"] = have["versions"] + ext["versions"]
        bodies.update(assets)
    for ident, commit in builds:
        path = f"vscode.download.prss.microsoft.com/dbazure/download/stable/{commit}/{ident}.tgz"
        bodies[path] = f"{ident} {commit}".encode()
        entry = updates.setdefault(ident, {}).setdefault("stable", {"latest": "", "builds": {}})
        entry["builds"][commit] = {"version": commit, "url": f"https://{path}"}
        entry["latest"] = commit
    if malicious is not None:
        bodies[asset_repo_path(MALICIOUS_URL)] = json.dumps({"malicious": malicious, "deprecated": {"day": n}}).encode()
    bodies["vscode-gallery/catalog.json"] = json.dumps([catalog[i] for i in sorted(catalog)], sort_keys=True).encode()
    bodies["vscode-gallery/updates.json"] = json.dumps(updates, sort_keys=True).encode()
    created = made or at(n)
    files = {p: sha(b) for p, b in bodies.items()}
    draft = PointDraft("", content_ident(files), created, {}, files)
    bases = sorted({p.split("/")[0] for p in files if p.split("/")[0] != "vscode-gallery"})
    return write_format3(folder / f"{network}-{created}.tar", network, {"vscode": ("VS Code", bases, [
        (draft, created, None)])}, {sha(b): b for b in bodies.values()}, created=created, selection=True)


def apply(root, bundle) -> list[str]:
    mset = open_set([str(root)])
    result = apply_to_set(mset, bundle, place={"*": mset.roots[0]}, say=lambda _line: None)
    return [line.strip() for line in result.lines]


# ── what clients see ─────────────────────────────────────────────────────────

def apt_sees(root, suite="noble") -> dict[str, str]:
    """{"main/arm64": the version an apt of that architecture installs}, each
    index checked against the Release and each package against its index."""
    base = root / BASE
    dists = base / "dists" / suite
    text = (dists / "Release").read_text()
    listed = {m[3]: (m[1], int(m[2])) for m in re.finditer(r"^ ([0-9a-f]{64}) +(\d+) (\S+)$", text, re.M)}
    out = {}
    for f in sorted(dists.rglob("*.gz")):
        rel = f.relative_to(dists).as_posix()
        if "by-hash" not in rel:
            assert listed[rel] == (sha(f.read_bytes()), f.stat().st_size), rel
    for f in sorted(dists.glob("*/binary-*/Packages.gz")):
        fields = dict(ln.split(": ", 1) for ln in gzip.decompress(f.read_bytes()).decode().splitlines() if ln)
        assert sha((base / fields["Filename"]).read_bytes()) == fields["SHA256"]
        comp, arch = f.parent.parent.name, f.parent.name.removeprefix("binary-")
        assert arch in re.search(r"^Architectures: (.*)$", text, re.M)[1].split()
        out[f"{comp}/{arch}"] = fields["Version"].removesuffix(".0")
    return out


def pypi_sees(root) -> dict[str, list]:
    """{file name: [its bytes, yanked, requires-python]} off the served pages, each file checked."""
    out = {}
    for page in sorted((root / "pypi.org/simple").glob("*/index.html")):
        for m in re.finditer(r"<a ([^>]*)>([^<]+)</a>", page.read_text()):
            href = re.search(r'href="https://([^"#]+)#sha256=([0-9a-f]+)"', m[1])
            body = (root / href[1]).read_bytes()
            assert sha(body) == href[2]
            needs = re.search(r'data-requires-python="([^"]*)"', m[1])
            out[m[2]] = [body, "data-yanked" in m[1], needs and needs[1].replace("&gt;", ">")]
    return out


def vscode_sees(root) -> dict:
    """{id: ["version platform", …]} and {identity: latest}, each file there."""
    found = {}
    for e in json.loads((root / "vscode-gallery/catalog.json").read_bytes()):
        ident = f"{e['publisher']['publisherName']}.{e['extensionName']}"
        for v in e["versions"]:
            assert (root / asset_repo_path(v["files"][0]["source"])).exists()
            found.setdefault(ident, []).append(f"{v['version']} {v.get('targetPlatform', 'any')}")
    for ident, q in json.loads((root / "vscode-gallery/updates.json").read_bytes()).items():
        found[ident] = q["stable"]["latest"]
        assert all((root / b["url"].split("://")[1]).exists() for b in q["stable"]["builds"].values())
    return found
