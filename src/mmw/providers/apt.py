import hashlib
import re
from dataclasses import replace
from pathlib import PurePosixPath
from urllib.parse import quote

import httpx

from mmw.core import disk_io
from mmw.core.compress import decompress as _decompress
from mmw.core.config import KNOWN_ARCHES
from mmw.core.http import is_web_page, network_error
from mmw.providers.base import BaseProvider, Dimension, MetadataFile, PackageInfo, SourceDescription


def _parse_release_files(text: str) -> list[tuple[str, str, int]]:
    """
    Parse the SHA256 block from a Release/InRelease file.
    Returns list of (checksum, path, size).
    """
    results = []
    in_sha256 = False
    for line in text.splitlines():
        if line.startswith("SHA256:"):
            in_sha256 = True
            continue
        if in_sha256:
            if not line.startswith(" "):
                break
            parts = line.strip().split()
            if len(parts) == 3:
                checksum, size, path = parts
                results.append((checksum, path, int(size)))
    return results


def _url_of(base_url: str, path: str) -> str:
    """The URL of a file an index names, quoted as apt quotes it: S3 reads a
    raw `+` as a space, and `%`, `#` or `?` in a name would mean something else."""
    return f"{base_url.rstrip('/')}/{quote(path, safe=_URL_SAFE)}"


_URL_SAFE = "/~:@!$&'()*,;="
_DIGESTS = (("SHA512", "sha512"), ("SHA1", "sha1"), ("MD5sum", "md5"))


def _package(name: str, base_url: str, path: str, size: str, sha256: str, digests) -> PackageInfo:
    """A file an index names. One it gives no SHA256 for is fetched and
    checked by the strongest hash it does give (`digests`: (algorithm, hex)):
    dropping it here would leave the index naming a file nobody has."""
    digest = None if sha256 else next(((a, d) for a, d in digests if d), None)
    url = _url_of(base_url, path)
    if digest:
        url += f"#{digest[0]}={digest[1]}"         # never sent; a new digest at one path is a new file
    return PackageInfo(name=name, url=url, checksum=sha256, checksum_type="sha256", size=int(size or 0),
                       repo_path=path, filename=PurePosixPath(path).name,
                       checksum_known=bool(sha256), digest=digest)


def _parse_packages(text: str, base_url: str) -> list[PackageInfo]:
    packages = []
    block: dict[str, str] = {}

    def _flush():
        if filename := block.get("Filename", ""):
            packages.append(_package(block.get("Package", ""), base_url, filename, block.get("Size", ""),
                                     block.get("SHA256", ""),
                                     [(a, block.get(field)) for field, a in _DIGESTS]))

    for line in text.splitlines():
        if line == "":
            _flush()
            block = {}
        elif line.startswith((" ", "\t")):
            continue  # continuation line — never a field, and may contain ": "
        elif ": " in line:
            key, _, value = line.partition(": ")
            block[key.strip()] = value.strip()
    _flush()
    return packages


_SOURCE_SUMS = {"Checksums-Sha256": "sha256", "Checksums-Sha512": "sha512", "Checksums-Sha1": "sha1", "Files": "md5"}


def _parse_sources(text: str, base_url: str) -> list[PackageInfo]:
    """Parse a Sources file and return one PackageInfo per source file listed."""
    packages = []
    block: dict[str, str] = {}
    sums: dict[str, dict[str, tuple[str, str]]] = {}      # file → algorithm → (digest, size)
    reading = None

    def _flush():
        for filename, given in sums.items():
            size = next(iter(given.values()))[1]
            packages.append(_package(
                block.get("Package", ""), base_url, f"{block.get('Directory', '')}/{filename}", size,
                given.get("sha256", ("",))[0], [(a, given.get(a, (None,))[0]) for a in ("sha512", "sha1", "md5")]))

    for line in text.splitlines():
        if line == "":
            _flush()
            block, sums, reading = {}, {}, None
        elif line.startswith((" ", "\t")):
            parts = line.split()
            if reading and len(parts) == 3:
                sums.setdefault(parts[2], {})[reading] = (parts[0], parts[1])
        else:
            reading = _SOURCE_SUMS.get(line.partition(":")[0])
            if ": " in line:
                key, _, value = line.partition(": ")
                block[key.strip()] = value.strip()
    _flush()
    return packages


def _fetch_sources_file(url: str, base_url: str, client: httpx.Client) -> list[PackageInfo]:
    for fmt in (".xz", ".gz", ""):
        try:
            resp = client.get(url + fmt)
            if resp.status_code == 200:
                text = _decompress(resp.content, url + fmt).decode("utf-8", errors="replace")
                return _parse_sources(text, base_url)
        except Exception:
            continue
    return []  # sources are optional — don't raise if missing


def _fetch_dist_upgrader_files(dist_base: str, component: str, suite: str, client: httpx.Client,
                               history=None, say=None) -> list[MetadataFile]:
    """
    Walk dist-upgrader-all/current/ via HTTP directory listing and return MetadataFile
    entries for every file found there.  These files are NOT listed in the Release SHA256
    block so they can only be discovered this way.  [] when upstream has none.

    A listing that can't be read isn't one without files: those the last sync
    had are asked for by name. They go together (a tarball and its
    signature), so when one can't be had they all stay as they were.
    """
    dir_url = f"{dist_base}/{component}/dist-upgrader-all/current/"
    folder = f"dists/{suite}/{component}/dist-upgrader-all/current/"
    names, why, broken = [], None, False
    try:
        resp = client.get(dir_url)
        if resp.status_code == 200:
            names = [n for m in re.finditer(r'href="([^"?#][^"]*)"', resp.text)
                     if (n := m.group(1).rstrip("/")) and "/" not in n and not n.startswith((".", "?"))]
            if not any(".tar" in n for n in names):
                names, why = [], "the answer isn't its listing"
        elif resp.status_code >= 500 or resp.status_code in (408, 429):
            why, broken = f"http {resp.status_code}", True
    except httpx.HTTPError as e:
        why, broken = network_error(e), True
    if why:
        names = [p[len(folder):] for p in history.paths(folder)] if history is not None else []
        if not names and broken:
            raise RuntimeError(f"couldn't list the release upgrader's files at {dir_url}: {why}")
        if say:
            say(f"⚠ {suite}: the release upgrader's files couldn't be listed ({why})"
                + ("; the ones known are asked for" if names else ", so none are mirrored"))
    return [MetadataFile(url=f"{dir_url}{name}", repo_path=f"{folder}{name}", keeps_last=True, group=folder)
            for name in names]


def _fetch_packages_file(url: str, base_url: str, client: httpx.Client) -> list[PackageInfo]:
    for fmt in (".xz", ".gz", ""):
        try:
            resp = client.get(url + fmt)
            if resp.status_code == 200:
                text = _decompress(resp.content, url + fmt).decode("utf-8", errors="replace")
                return _parse_packages(text, base_url)
        except Exception:
            continue
    raise ValueError(f"Could not fetch Packages file from {url}")


def _parse_packages_flat(text: str, base_url: str) -> list[PackageInfo]:
    """Like _parse_packages but strips leading ./ from Filename fields (flat repo convention)."""
    packages = []
    for p in _parse_packages(text, ""):
        # `removeprefix`, not `lstrip("./")`: lstrip strips a character SET,
        # so `.hidden/x.deb` lost its leading dot and `../x.deb` its `..` —
        # the second silently turning a traversal into a plausible path
        # instead of leaving it for `is_safe_repo_path` to refuse.
        path, fragment = p.repo_path, p.url.partition("#")[2]
        while path.startswith("./"):
            path = path[2:]
        if path:
            packages.append(replace(p, repo_path=path, filename=PurePosixPath(path).name,
                                    url=_url_of(base_url, path) + (f"#{fragment}" if fragment else "")))
    return packages


_ARCHES = Dimension("arches", "arch", "Architectures", absent_matches=True)
_APT_DIMENSIONS = (
    Dimension("suites", "suite", "Suites"),
    Dimension("components", "component", "Components", short="comps"),
    _ARCHES,
)


class _AptCommon(BaseProvider):
    """What both apt shapes share: by-hash publishing, and a source model
    (`SourceConfig`) that already knows how to expand and cover itself."""

    by_hash = True

    def expand(self, source) -> list:
        return source.to_mirrors()

    def covers(self, source, unit) -> bool:
        return source.covers(unit)

    def check_source(self, source, *, config_dir, cache_dir, say, progress) -> bool:
        from mmw.core import discover
        from mmw.core.draft import DIMENSIONS, SourceDraft
        if source.provider == "apt-flat":
            say("A flat repository has no suites, components or architectures to list.")
            return True
        draft = SourceDraft.from_source(source)
        draft.probe()
        if draft.error:
            say(f"{source.url}: {draft.error}")
            return False
        for dim in DIMENSIONS:
            say(f"{dim}: {', '.join(draft.available[dim]) or 'none listed'}")
            say(f"  mirrored: {', '.join(getattr(source, dim)) or 'all'}")
        served = discover.list_suites(source.url)
        gone = [s for s in source.suites if served and s not in served]
        if gone:
            say(f"  suites not there: {', '.join(gone)}")
        return not gone

    def merge(self, existing, new):
        from mmw.core.config import _merge_apt_into
        _merge_apt_into(existing, new)
        return existing

    def to_toml(self, source) -> dict:
        from mmw.core.config import _apt_source_to_dict
        return _apt_source_to_dict(source)

    def _describe_fields(self, source) -> list:
        return [("Provider", source.provider), ("Label", source.label),
                ("Arches", list(source.arches))]

    def describe(self, source) -> SourceDescription:
        flags = [label for label, on in (("deb-src", source.include_sources),
                                         ("dist-upgrade", source.dist_upgrade)) if on]
        return SourceDescription(fields=self._describe_fields(source), flags=flags,
                                 location_label="Repository", location=source.url)

    def unit_describe(self, unit) -> list[tuple[str, str]]:
        rows = [("Arch", unit.arch or "")]
        if unit.suite:
            rows.append(("Suite", unit.suite))
        if unit.component:
            rows.append(("Component", unit.component))
        return rows

    def _index_base(self, dst_root, unit):
        raise NotImplementedError

    def published_index(self, dst_root, unit):
        base = self._index_base(dst_root, unit)
        for suffix in (".xz", ".gz", ""):
            p = base.with_name(base.name + suffix)
            if disk_io.ops.exists(p):
                return p
        return None

    def _parse_index(self, text: str) -> list[PackageInfo]:
        raise NotImplementedError

    def published_packages(self, index) -> list[PackageInfo]:
        try:
            text = _decompress(disk_io.ops.read_bytes(index), index.name).decode("utf-8", errors="replace")
            return self._parse_index(text)
        except Exception:
            return []


class AptFlatProvider(_AptCommon):
    """APT flat/trivial repository: Packages file at the root, no dists/ hierarchy.

    Used for repos whose sources.list entry has suite '/' — e.g.:
      deb https://nvidia.github.io/libnvidia-container/stable/deb/amd64 /
    Set source_url to the full per-arch URL including arch component.
    """

    name = "apt-flat"
    label = "APT flat repository"
    description = "A Packages file at the repository root, no dists/ tree"
    dimensions = (_ARCHES,)

    def resolve(self, source, *, progress=None, context=None):
        from mmw.providers.apt_resolve import resolve_apt_flat
        return resolve_apt_flat(source, progress=progress)

    def expansion_known(self, source) -> bool:
        return bool(source.arches)

    def _index_base(self, dst_root, unit):
        return dst_root / "Packages"

    def _parse_index(self, text: str) -> list[PackageInfo]:
        return _parse_packages_flat(text, "")

    def verify_witness(self, unit, pool, say=None, stop_event=None):
        from mmw.core.verify import VerifyResult, _resolve_first, check_index
        result = VerifyResult(unit.name, unit.provider)
        pkg_file = _resolve_first(pool, unit.name, ["Packages.xz", "Packages.gz", "Packages"])
        if pkg_file is None:
            result.error = "Packages index not in pool — has this mirror been synced?"
            return result
        try:
            packages = self._parse_index(_decompress(disk_io.ops.read_bytes(pkg_file), pkg_file.name)
                                         .decode("utf-8", errors="replace"))
        except Exception as e:
            result.error = f"failed to parse Packages file: {e}"
            return result
        return check_index(pool, result, unit.name, packages)

    def fetch_all(self, mirror_config, client: httpx.Client, status_callback=None, history=None, releases=None):
        """One fetch of the index, handed to both halves: the packages listed
        and the files stored are of the same bytes."""
        base = mirror_config.fetch_url().rstrip("/")
        files = self.fetch_metadata(mirror_config, client, history=history)
        mf = next((f for suffix in (".xz", ".gz", "") for f in files if f.repo_path == f"Packages{suffix}"), None)
        if mf is None:
            raise ValueError(f"Could not fetch Packages from {base}/Packages[.xz/.gz]")
        if mf.content is not None:
            packages = _parse_packages_flat(_index_text(mf.content, mf.repo_path), base)
            before = sum(1 for p in history.paths("") if p.endswith((".deb", ".udeb"))) if history is not None else 0
            if before and not packages:
                # Nothing vouches for this index, so an empty one is an answer that went wrong.
                raise ValueError(f"{mf.url} names no packages now, and named {before:,} before — nothing was changed. "
                                 "If the repository really is empty, take it out of the sources")
            return packages, files
        # Listed in the Release, with its hash.
        failure = None
        for suffix in (".xz", ".gz", ""):
            mf = next((f for f in files if f.repo_path == f"Packages{suffix}"), None)
            if mf is None:
                continue
            try:
                resp = client.get(mf.url)
            except httpx.HTTPError as e:
                failure = f"{mf.url}: {network_error(e)}"
                continue
            if resp.status_code != 200:
                failure = f"{mf.url}: http {resp.status_code}"
                continue
            if mf.expected_sha256 and hashlib.sha256(resp.content).hexdigest() != mf.expected_sha256:
                # The Release read a moment ago names different bytes: the
                # repository is mid-republish. Publishing either half would
                # pair a Release with an index it does not describe.
                why = _not_an_index(mf.repo_path, resp)
                raise ValueError(f"{mf.url}: {why}" if why else
                                 f"{mf.url} does not match the hash its Release gives — the "
                                 "repository is being updated; sync again shortly")
            mf.content = resp.content
            return _parse_packages_flat(_index_text(resp.content, mf.repo_path), base), files
        raise ValueError(f"Could not fetch Packages from {base}/Packages[.xz/.gz] — {failure}")

    def fetch_packages(self, mirror_config, client: httpx.Client, status_callback=None) -> list[PackageInfo]:
        return self.fetch_all(mirror_config, client, status_callback)[0]

    def fetch_metadata(self, mirror_config, client: httpx.Client, releases=None, history=None) -> list[MetadataFile]:
        """Release files and every index variant, tied to the hash the
        Release gives it.

        A flat repository that signs itself has the same consistency problem
        as a `dists/` one: a republish between the two reads would publish a
        Release whose `Packages.xz` hash matches nothing in the tree. Reading
        the Release now and verifying each index against it keeps the pair
        from one snapshot.

        An index no Release vouches for is read here, once, and has to look
        like one: a login page parses as an index without packages, which
        would empty the mirror.
        """
        base = mirror_config.fetch_url().rstrip("/")
        from mmw.core.release_snapshots import read_release_files
        known = (lambda name: history.checksum(name) is not None) if history is not None else (lambda _name: False)
        files = read_release_files(client, base, "", required=False, known=known("InRelease") or known("Release"))
        listed: dict[str, str] = {}
        for mf in files:
            if mf.repo_path != "Release.gpg" and not listed:
                listed = {path: cs for cs, path, _ in _parse_release_files(
                    mf.content.decode("utf-8", errors="replace"))}
        indexes, odd = [], {}
        for suffix in (".xz", ".gz", ""):
            name = f"Packages{suffix}"
            url = f"{base}/{name}"
            if name in listed:
                indexes.append(MetadataFile(url=url, repo_path=name, expected_sha256=listed[name]))
                continue
            try:
                resp = client.get(url)
            except httpx.HTTPError as e:
                raise ValueError(f"couldn't read {url}: {network_error(e)} — nothing was changed; try again") from e
            if resp.status_code >= 500 or resp.status_code in (408, 429):
                raise ValueError(f"couldn't read {url}: http {resp.status_code} — nothing was changed; try again")
            if resp.status_code != 200:
                continue
            why = _not_an_index(name, resp)
            if why is None:
                indexes.append(MetadataFile(url=url, repo_path=name, content=resp.content))
            else:
                odd[name] = why
        # (Some hosts have a page for any file they don't have.)
        if wrong := [n for n in odd if known(n) or not indexes]:
            raise ValueError(f"{base}/{wrong[0]}: {odd[wrong[0]]} — nothing was changed; try again")
        return files + indexes


def _index_text(body: bytes, name: str) -> str:
    return _decompress(body, name).decode("utf-8", errors="replace")


def _not_an_index(name: str, resp) -> str | None:
    """Why an answer can't be the package index `name`, whole."""
    if is_web_page(resp.content):
        return "a web page came instead of the index"
    try:
        text = _index_text(resp.content, name)
    except Exception:  # noqa: BLE001 — each decompressor has its own
        return "what came can't be unpacked"
    stanzas = [s for s in re.split(r"\n\s*\n", text.strip()) if s.strip()]
    if not all(re.search(r"^Package:", s, re.M) for s in (stanzas[:1] + stanzas[-1:])):
        return "what came isn't a package index"
    # An answer that doesn't say how long it is may have been cut anywhere.
    stated = any(h in resp.headers for h in ("content-length", "transfer-encoding"))
    if stanzas and not stated and not (text.endswith("\n") and re.search(r"^Filename:", stanzas[-1], re.M)):
        return "it came cut short"
    return None


def _wanted_index_file(path: str, component: str, other_arches: set[str], include_sources: bool) -> bool:
    """Decide whether a Release-listed index file belongs to this mirror.

    Includes everything in our component subtree (Packages, Translation-*,
    cnf/Commands-*, dep11/*, Contents-*, debian-installer, …) plus suite
    top-level files, excluding other-arch variants and — unless include_sources
    — the source/ index. Matching is segment based: substring matching
    would let component "free" match "non-free" and arch "mips" match "mipsel".

    A segment names an arch when it IS one or ends in `-{arch}`, taking the
    longest match — `binary-hurd-i386` is hurd-i386, not i386. Splitting on
    every `-` instead read it as i386, so an i386 mirror took hurd-i386's
    indexes and a hurd-i386 mirror refused its own.
    """
    segs = path.split("/")
    in_component = segs[0] == component
    is_top_level = len(segs) == 1
    if not (is_top_level or in_component):
        return False
    if in_component and len(segs) > 1 and segs[1] == "source" and not include_sources:
        return False
    return not any(_segment_arch(seg) in other_arches for seg in re.split(r"[/.]", path))


def _segment_arch(seg: str) -> str | None:
    """The architecture a path segment names (`binary-amd64`, `Contents-udeb-arm64`,
    `amd64`), or None. The longest known arch wins."""
    best = None
    for a in KNOWN_ARCHES:
        if (seg == a or seg.endswith("-" + a)) and (best is None or len(a) > len(best)):
            best = a
    return best


def _suite_lacks(paths, arch: str | None) -> bool:
    """Is `arch` one this suite doesn't have: its Release names indexes, for
    other architectures and none for this one? (riscv64 is in trixie, not in
    bookworm.) An `arch` nobody knows is a typing error, never that."""
    named = {_segment_arch(seg) for path in paths for seg in path.split("/") if seg.startswith("binary-")} - {None}
    return arch in KNOWN_ARCHES and bool(named - {"all"}) and arch not in named


def _lacks_said(suite: str | None, arch: str | None) -> str:
    return f"⚠ {suite} has no {arch} — left out of that suite"


class StaleReleaseIndex(ValueError):
    """Enumeration could not read an index named by its Release."""
    def __init__(self, message, seen):
        super().__init__(message)
        self.seen = seen


def _fetch_verified_index(mf: MetadataFile, client: httpx.Client) -> bytes:
    """Fetch one Release-listed index file and check it against its own hash.

    Tries the by-hash URL first — its path *is* the checksum, so it keeps
    serving the snapshot we read even after upstream republishes — and falls
    back to the canonical URL once. Deliberately not the five-retry backoff
    `downloader._fetch_by_hash` runs: that exists for the metadata phase, which
    happens hours later and may be racing a republish. Here the Release was
    read moments ago, so a by-hash miss means CDN propagation lag and the
    canonical answer settles it immediately.
    """
    attempts: list[str] = []
    for url in (mf.url, mf.fallback_url):
        if not url:
            continue
        try:
            resp = client.get(url)
        except Exception as e:
            attempts.append(f"{url}: {network_error(e)}")
            continue
        if resp.status_code != 200:
            attempts.append(f"{url}: http {resp.status_code}")
            continue
        content = resp.content
        if mf.expected_sha256 and hashlib.sha256(content).hexdigest() != mf.expected_sha256:
            attempts.append(f"{url}: checksum mismatch")
            continue
        return content
    raise ValueError(f"could not fetch {mf.repo_path} — " + "; ".join(attempts))


def _pick_index(files: list[MetadataFile], suffix_path: str) -> MetadataFile | None:
    """The best compressed variant of one index, by repo_path.

    `.xz` then `.gz` then uncompressed: Ubuntu *lists* the uncompressed
    `Packages` in its Release block but does not serve it, so preferring it
    would 404 every time.
    """
    for ext in (".xz", ".gz", ""):
        for mf in files:
            if mf.repo_path.endswith(suffix_path + ext):
                return mf
    return None


class AptProvider(_AptCommon):

    name = "apt"
    label = "APT repository"
    description = "Debian, Ubuntu or vendor apt repository (dists/ tree)"
    dimensions = _APT_DIMENSIONS

    def preview(self, network, cfg, pool, mirror_dir, result) -> None:
        if not network.dist_upgrade:
            return
        from mmw.core.publisher import dist_upgrade
        result.dist_upgrade_paths, result.dist_upgrade_warnings = \
            dist_upgrade.dist_upgrade_info(network, cfg, pool, mirror_dir)

    def needs_resolving(self, source) -> bool:
        return not source.suites or not source.components or not source.arches

    def resolve(self, source, *, progress=None, context=None):
        from mmw.providers.apt_resolve import resolve_apt
        return resolve_apt(source, progress=progress)

    def _describe_fields(self, source) -> list:
        return super()._describe_fields(source) + [
            ("Suites", list(source.suites)), ("Components", list(source.components))]

    def unit_label(self, unit) -> tuple[str, str] | None:
        if unit.suite and unit.component:
            # Arch matters: a multi-arch source lists suite/component once per arch.
            return f"{unit.suite} / {unit.component}", unit.arch or ""
        return None

    def expansion_known(self, source) -> bool:
        if not source.arches:
            return False
        return not (source.suites and not source.components)

    def _index_base(self, dst_root, unit):
        return (dst_root / "dists" / (unit.suite or "") / (unit.component or "main")
                / f"binary-{unit.arch}" / "Packages")

    def _parse_index(self, text: str) -> list[PackageInfo]:
        return _parse_packages(text, "")

    def extra_hosts(self, network, units) -> list[str]:
        # changelogs.ubuntu.com is published beside the mirrors by a
        # dist-upgrade network; no unit's URL names it.
        from mmw.core.certs import CHANGELOGS_HOST
        return [CHANGELOGS_HOST] if network.dist_upgrade else []

    def contribute(self, ctx) -> None:
        if not ctx.network.dist_upgrade:
            return
        from mmw.core.publisher.dist_upgrade import (
            dist_upgrade_info, publish_changelogs, write_upgrade_md,
        )
        paths, warnings = dist_upgrade_info(ctx.network, ctx.cfg, ctx.pool, ctx.mirror_dir)
        ctx.result.dist_upgrade_paths = paths
        ctx.result.dist_upgrade_warnings = warnings
        publish_changelogs(ctx.sink, ctx.pool, ctx.result)
        write_upgrade_md(ctx.sink, ctx.network, ctx.pool, paths,
                         ctx.result.dist_upgrade_warnings, mirrors=ctx.units)

    def verify_witness(self, unit, pool, say=None, stop_event=None):
        from mmw.core.verify import VerifyResult, _resolve_first, check_index
        result = VerifyResult(unit.name, unit.provider)
        suite = unit.suite or ""
        component = unit.component or ""
        # No `or "amd64"`. An arch-less `apt` mirror is a bug upstream of here,
        # and inventing one sent verify at `binary-amd64/Packages`, which does
        # not exist. The rule is "never invent an architecture".
        if not unit.arch:
            result.error = (
                "mirror has no architecture — an apt mirror is one arch per sync unit, "
                "so this row cannot be verified (re-sync to repopulate it)"
            )
            return result
        base = f"dists/{suite}/{component}/binary-{unit.arch}/Packages"
        pkg_file = _resolve_first(pool, unit.name, [base + ".xz", base + ".gz", base])
        if pkg_file is None:
            release = _resolve_first(pool, unit.name, [f"dists/{suite}/InRelease", f"dists/{suite}/Release"])
            if release is not None:
                entries = _parse_release_files(disk_io.ops.read_text(release))
                if entries and not any(path.startswith(component + "/") for _, path, _ in entries):
                    return result  # successfully synced metadata-only skeleton
                if _suite_lacks((path for _, path, _ in entries), unit.arch):
                    return result  # an architecture this suite doesn't have
            result.error = "Packages index not in pool — has this mirror been synced?"
            return result
        try:
            packages = self._parse_index(_decompress(disk_io.ops.read_bytes(pkg_file), pkg_file.name)
                                         .decode("utf-8", errors="replace"))
        except Exception as e:
            result.error = f"failed to parse Packages file: {e}"
            return result
        return check_index(pool, result, unit.name, packages)

    def probe(self, url: str):
        """The "Detect from URL" door. Looked up through the module at call
        time so tests (and callers) can monkeypatch `discover.detect_repository`."""
        from mmw.core import discover
        return discover.detect_repository(url)

    def fetch_all(self, mirror_config, client: httpx.Client, status_callback=None, history=None, releases=None):
        """Packages and metadata from ONE upstream snapshot, and one fetch.

        The inherited default calls `fetch_packages()` then `fetch_metadata()`,
        which is wrong here in two separate ways:

        **Two snapshots.** `fetch_packages` GETs the canonical
        `…/binary-{arch}/Packages.xz` directly while `fetch_metadata` reads
        `InRelease` and verifies indexes against *that*. Ubuntu republishes
        `-updates`/`-security` several times a day and `-proposed` constantly,
        so the two GETs can straddle a republish — and then the index we
        *publish* (verified against InRelease) lists packages that were never
        enumerated into refs, never downloaded, and 404 for every client. The
        stale-snapshot re-fetch in `download_mirror` does not save this: it
        re-verifies *metadata* against the current snapshot, while package refs
        still come from the original enumeration.

        **Two downloads of the same file.** The Packages index is the largest
        metadata file in a mirror, and it was fetched once to enumerate and
        again to pool.

        Both go away by reading the Release once, fetching the index it
        *names* (by hash), and handing the same bytes to both halves.

        The bytes are held on `MetadataFile.content` until the metadata phase,
        which runs after the package downloads — so for a long sync they stay
        resident. That is a few MB per mirror (Ubuntu noble `main` is ~1.6 MB
        compressed, `universe` ~9 MB), against a package list for the same
        mirror that is already far larger, so it is the cheaper half of what a
        sync holds.
        """
        from mmw.core.release_snapshots import release_content
        try:
            return self._fetch_all_snapshot(mirror_config, client, status_callback, releases, history)
        except StaleReleaseIndex as error:
            if releases is None:
                raise
            dist_base = f"{mirror_config.fetch_url().rstrip('/')}/dists/{mirror_config.suite}"
            refreshed = releases.refresh(client, dist_base, error.seen)
            if release_content(refreshed) == error.seen:
                raise
            return self._fetch_all_snapshot(mirror_config, client, status_callback, releases, history)

    def _fetch_all_snapshot(self, mirror_config, client, status_callback, releases, history=None):
        base = mirror_config.fetch_url().rstrip("/")
        component = mirror_config.component or "main"
        arch = mirror_config.arch

        # Raises RuntimeError naming the reason when the Release is unreadable.
        # Called first so that failure is what the caller sees, rather than a
        # generic "Could not fetch Packages file" from a package fetch that was
        # only ever going to fail for the same underlying reason.
        files = self.fetch_metadata(mirror_config, client, releases=releases, history=history, say=status_callback)

        packages: list[PackageInfo] = []
        from mmw.core.apt_index import apt_reads_arch_all, release_body
        from mmw.core.release_snapshots import release_content
        wanted = [(f"{component}/binary-{arch}/Packages", _parse_packages)]
        optional = set()                # indexes whose absence is not an error
        if arch != "all" and apt_reads_arch_all(release_body(release_content(files)).decode("utf-8", "replace")):
            # apt reads this one too, and it may name packages binary-{arch} doesn't.
            optional.add(f"{component}/binary-all/Packages")
        if getattr(mirror_config, "include_sources", False):
            optional.add(f"{component}/source/Sources")
        wanted += [(suffix, _parse_sources if suffix.endswith("Sources") else _parse_packages)
                   for suffix in sorted(optional)]

        for suffix, parse in wanted:
            mf = _pick_index(files, suffix)
            if mf is None:
                if suffix in optional:
                    continue
                # A suite listing can include a genuine empty skeleton. Only accept it when the Release names no files
                # in that subtree AND the parent listing confirms it exists.
                # A missing index in a populated component still fails.
                releases = [f for f in files if f.is_release and f.content and not f.repo_path.endswith(".gpg")]
                entries = _parse_release_files(releases[0].content.decode()) if releases else []
                if entries and not any(path.startswith(component + "/") for _, path, _ in entries):
                    from mmw.core.discover import _listed_dirs, _listed_links, is_suite_alias
                    parent, _, name = component.rpartition("/")
                    listing_url = f"{base}/dists/{mirror_config.suite}/" + (parent + "/" if parent else "")
                    listing = client.get(listing_url)
                    listed_empty = listing.status_code == 200 and name in _listed_dirs(listing.text)
                    # Older pools can contain a suite alias. Snapshot's index
                    # renders symlinks without '/', so require both a listed
                    # link and byte-identical suite metadata before accepting it.
                    listed_alias = (not listed_empty and listing.status_code == 200
                                    and name in _listed_links(listing.text)
                                    and is_suite_alias(
                                        client, base, mirror_config.suite, component,
                                        releases[0].repo_path.rsplit("/", 1)[-1], releases[0].content))
                    if listed_empty or listed_alias:
                        if status_callback:
                            status_callback(f"{component}: empty skeleton (metadata only)")
                        return [], files
                if _suite_lacks((path for _, path, _ in entries), arch):
                    if status_callback:
                        status_callback(_lacks_said(mirror_config.suite, arch))
                    return [], files
                raise ValueError(
                    f"{base}: the Release file for suite '{mirror_config.suite}' "
                    f"lists no {suffix} — is component '{component}' or arch "
                    f"'{arch}' served by this repository?"
                )
            if status_callback:
                status_callback(f"Reading {mf.repo_path}...")
            try:
                content = _fetch_verified_index(mf, client)
            except ValueError as error:
                from mmw.core.release_snapshots import release_content
                raise StaleReleaseIndex(str(error), release_content(files)) from error
            # Handed to the metadata phase as-is: `_fetch_metadata_content`
            # takes pre-fetched content and re-verifies it against
            # `expected_sha256`, so this saves the GET without skipping a check.
            mf.content = content
            text = _decompress(content, mf.repo_path).decode("utf-8", errors="replace")
            named = {p.repo_path for p in packages}
            packages += [p for p in parse(text, base) if p.repo_path not in named]

        return packages, files

    def fetch_packages(self, mirror_config, client: httpx.Client, status_callback=None) -> list[PackageInfo]:
        base = mirror_config.fetch_url().rstrip("/")
        suite = mirror_config.suite
        component = mirror_config.component or "main"
        arch = mirror_config.arch

        packages_base = f"{base}/dists/{suite}/{component}/binary-{arch}/Packages"
        try:
            packages = _fetch_packages_file(packages_base, base, client)
        except ValueError:
            from mmw.core.release_snapshots import fetch_release_files, release_content
            release = release_content(fetch_release_files(client, f"{base}/dists/{suite}"))
            if not _suite_lacks((path for _, path, _ in _parse_release_files(release.decode("utf-8", "replace"))), arch):
                raise
            if status_callback:
                status_callback(_lacks_said(suite, arch))
            return []

        if getattr(mirror_config, "include_sources", False):
            sources_base = f"{base}/dists/{suite}/{component}/source/Sources"
            packages += _fetch_sources_file(sources_base, base, client)

        return packages

    def fetch_metadata(self, mirror_config, client: httpx.Client, releases=None, history=None,
                       say=None) -> list[MetadataFile]:
        base = mirror_config.fetch_url().rstrip("/")
        suite = mirror_config.suite
        component = mirror_config.component or "main"
        arch = mirror_config.arch
        dist_base = f"{base}/dists/{suite}"

        from mmw.core.release_snapshots import fetch_release_files, release_content
        files = (releases.get(client, dist_base) if releases is not None
                 else fetch_release_files(client, dist_base))
        release_text = release_content(files).decode("utf-8", errors="replace")
        release_checksums = {path: cs for cs, path, _ in _parse_release_files(release_text)}

        other_arches = KNOWN_ARCHES - {arch}
        include_sources = getattr(mirror_config, "include_sources", False)
        if release_text:
            for _checksum, path, _size in _parse_release_files(release_text):
                if not _wanted_index_file(path, component, other_arches, include_sources):
                    continue
                sha256 = release_checksums.get(path)
                canonical_url = _url_of(dist_base, path)
                # Fetch via by-hash so CDN propagation lag can't cause a mismatch.
                # by-hash dir sits alongside the file: parent/by-hash/SHA256/<hash>
                file_parent = PurePosixPath(path).parent
                hash_base = _url_of(dist_base, str(file_parent)) if str(file_parent) != "." else dist_base
                by_hash_url = f"{hash_base}/by-hash/SHA256/{sha256}"
                files.append(MetadataFile(
                    url=by_hash_url,
                    repo_path=f"dists/{suite}/{path}",
                    expected_sha256=sha256,
                    fallback_url=canonical_url,
                ))

        # Release-upgrade support — declared on the source (`dist_upgrade =
        # true`), never inferred from a distro name, and the one flag for all
        # of it. dist-upgrader-all/ (the upgrade tool tarballs) used to be
        # walked for every `main` component regardless, so every Ubuntu mirror
        # carried and published them whether or not it was meant to upgrade.
        if component == "main" and getattr(mirror_config, "dist_upgrade", False):
            # Not in the Release SHA256 block; walked directly. Only present
            # under "main". The changelogs.ubuntu.com files below are
            # identical regardless of suite, so last-write-wins across mirrors.
            files += _fetch_dist_upgrader_files(dist_base, component, suite, client, history, say)
            for name in ("meta-release", "meta-release-lts"):
                # repo_path prefix marks these as network-root-relative for publish
                files.append(MetadataFile(
                    url=f"https://changelogs.ubuntu.com/{name}",
                    repo_path=f"changelogs.ubuntu.com/{name}",
                    keeps_last=True,
                ))

        return files
