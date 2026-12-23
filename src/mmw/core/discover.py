"""Probing an apt repository over HTTP.

Everything here is keyed on a **repository URI** (host + path), never on a
distro catalog. Nothing in this module
holds state between calls: what a repository publishes is re-read every time it
is asked for, so a suite or architecture appearing upstream simply shows up.
"""
import contextlib
import contextvars
import re
import threading
from dataclasses import dataclass, field

import httpx  # noqa: F401 — retained for callers/tests injecting HTTP clients

from mmw.core import net
from mmw.core.http import network_error, request_scope, retrying_client

from mmw.core.config import KNOWN_ARCHES

# `binary-all` is Debian's arch-independent index, not an architecture.
_APT_ARCH_DIR = re.compile(r"^binary-(?!all$)([a-z0-9][a-z0-9-]*)$")


# Why something couldn't be asked just now, for `watching`: an empty answer
# from here means "upstream has none" only when nothing is in it.
_unanswered: contextvars.ContextVar[list | None] = contextvars.ContextVar("discover_unanswered", default=None)


@contextlib.contextmanager
def watching():
    """The questions asked in here that got no answer (a host that is down,
    an http 503), as (what was asked, why). A 404 is an answer."""
    missed: list[tuple[str, str]] = []
    token = _unanswered.set(missed)
    try:
        yield missed
    finally:
        _unanswered.reset(token)


def _missed(what: str, why: str) -> None:
    if (missed := _unanswered.get()) is not None:
        missed.append((what, why))


def _no_answer(response) -> str | None:
    """Why a response is no answer to go by: the server's trouble, not ours."""
    code = response.status_code
    return f"http {code}" if code >= 500 or code in (408, 429) else None


@dataclass
class DetectResult:
    provider: str | None  # "apt" | "apt-flat"; None = unreachable or not a repo
    suite: str | None = None
    components: list[str] = field(default_factory=list)
    arches: list[str] = field(default_factory=list)
    suites: list[str] = field(default_factory=list)
    # Subdirectories to browse into when the URL is a host root rather than a
    # repository: archive.ubuntu.com/ holds ubuntu/, packages.microsoft.com/
    # holds a few dozen. Offered, never followed automatically.
    candidates: list[str] = field(default_factory=list)
    signal: str = ""  # human-readable description shown in the TUI
    error: str = ""   # why detection failed (provider is None)
    unanswered: bool = False  # …because it couldn't be asked: it may well be a repository


_SUITES_TRIED = 12       # listed directories asked for a Release before giving up


def detect_repository(url: str) -> DetectResult:
    """Probe a URL and classify the repository.

    Only apt shapes are recognised. Anything else returns provider=None; if the
    URL turns out to be a host root or an intermediate directory, its listable
    subdirectories come back in `candidates` so the caller can offer them.
    Browsing is one level at a time and user-driven — an unrecognised URL is
    never followed automatically into a crawl.
    """
    base = url.rstrip("/")
    last_error = ""

    def unreachable(why):
        return DetectResult(provider=None, error=why, unanswered=True)
    try:
        with retrying_client(timeout=8, follow_redirects=True) as client:
            # Flat repository: a release file — or, unsigned, just the index —
            # at the root, no dists/ tree. InRelease alone used to be checked,
            # so a flat repository with only `Release`, or an unsigned one
            # (`deb [trusted=yes] … ./`), read as "not an apt repository".
            for name in ("InRelease", "Release", "Packages.xz", "Packages.gz", "Packages"):
                try:
                    r = client.get(f"{base}/{name}")
                except Exception as e:
                    return unreachable(network_error(e))    # the next names are, too
                if why := _no_answer(r):
                    return unreachable(why)
                if r.status_code == 200 and _looks_like(name, r.content):
                    result = DetectResult(provider="apt-flat",
                                          signal=f"APT flat  ({name} at root)")
                    if name in ("InRelease", "Release"):
                        _parse_release_headers(r.text, result)
                    return result

            # Standard repository: a dists/ directory.
            try:
                r = client.get(f"{base}/dists/")
                if why := _no_answer(r):
                    return unreachable(why)
                suites = _listed_dirs(r.text) if r.status_code == 200 else []
                # A page with links isn't an archive (a login page has them
                # too): one of what it lists has to be a suite.
                first, release = None, ""
                for suite in suites[:_SUITES_TRIED]:
                    for name in ("InRelease", "Release"):
                        rel = client.get(f"{base}/dists/{suite}/{name}")
                        if why := _no_answer(rel):
                            return unreachable(why)
                        if rel.status_code == 200 and _looks_like(name, rel.content):
                            first, release = suite, rel.text
                            break
                    if first is not None:
                        break
                if first is not None:
                    tail = ", ".join(suites[:4]) + ("…" if len(suites) > 4 else "")
                    result = DetectResult(
                        provider="apt",
                        suite=first,
                        suites=suites,
                        signal=f"APT  (dists/ — {len(suites)} suite(s): {tail})",
                    )
                    _parse_release_headers(release, result)
                    return result
                if suites:
                    last_error = "nothing it lists under dists/ has a Release file"
                last_error = last_error or f"no dists/ (HTTP {r.status_code})"
            except Exception as e:
                return unreachable(network_error(e))
    except Exception as e:
        return unreachable(network_error(e))

    # Not a repository — but it may be the directory holding several.
    candidates = [d for d in _list_dirs(base + "/") if d not in ("dists", "pool")]
    return DetectResult(
        provider=None,
        candidates=candidates,
        error=last_error or "not an apt repository",
    )


def _looks_like(name: str, body: bytes) -> bool:
    """Is `body` plausibly the file `name` says? Some hosts answer 200 with an
    HTML page for any path (deb.debian.org's CDN landing page), which must not
    read as a flat repository."""
    if name.endswith(".xz"):
        return body.startswith(b"\xfd7zXZ\x00")
    if name.endswith(".gz"):
        return body.startswith(b"\x1f\x8b")
    head = body[:4096].lstrip()
    if name == "Packages":
        return head.startswith(b"Package:")
    return head.startswith(b"-----BEGIN PGP SIGNED MESSAGE-----") or any(
        f"\n{k}:".encode() in b"\n" + head
        for k in ("Origin", "Label", "Suite", "Codename", "SHA256", "Date"))


def _parse_release_headers(text: str, result: DetectResult) -> None:
    """Read Components/Codename out of a Release file.

    `Architectures:` is deliberately NOT trusted — Ubuntu ships a byte-identical
    InRelease on archive.ubuntu.com and ports.ubuntu.com advertising every arch,
    while each host serves only a subset. Architectures come from listing
    `binary-*` directories (`list_arches`); this is the fallback only.
    """
    for line in text.splitlines():
        if line.startswith("Components:"):
            result.components = line.split(":", 1)[1].strip().split()
        elif line.startswith("Architectures:") and not result.arches:
            result.arches = line.split(":", 1)[1].strip().split()
        elif line.startswith(("Codename:", "Suite:")) and not result.suite:
            result.suite = line.split(":", 1)[1].strip()


# ── Listing what a repository publishes ──────────────────────────────────────

def list_suites(url: str) -> list[str]:
    """Suite directories under dists/."""
    return _list_dirs(f"{url.rstrip('/')}/dists/")


def list_components(url: str, suite: str) -> list[str]:
    """Component directories under dists/{suite}/."""
    dirs = _list_dirs(f"{url.rstrip('/')}/dists/{suite}/")
    components = [d for d in dirs if not _APT_ARCH_DIR.match(d) and d != "by-hash"]
    if not components:
        return components
    # A directory can be an alias to the suite itself (Debian security's
    # updates -> .). Headers may advertise legacy names, so use the index
    # paths and prove an alias by comparing the actual Release bytes.
    from mmw.providers.apt import _parse_release_files
    try:
        with retrying_client(timeout=10, follow_redirects=True) as client:
            for name in ("InRelease", "Release"):
                response = client.get(f"{url.rstrip('/')}/dists/{suite}/{name}")
                if response.status_code != 200 or not _looks_like(name, response.content):
                    continue
                entries = _parse_release_files(response.text)
                if entries:
                    return [c for c in components
                            if any(path.startswith(c + "/") for _, path, _ in entries)
                            or not is_suite_alias(client, url, suite, c, name, response.content)]
                break
    except InterruptedError:
        raise
    except Exception:
        pass  # An unavailable Release must not hide genuine components.
    return components


def is_suite_alias(client, url: str, suite: str, component: str,
                   release_name: str, release: bytes) -> bool:
    """Prove a listed directory serves the suite's own Release unchanged."""
    try:
        response = client.get(
            f"{url.rstrip('/')}/dists/{suite}/{component}/{release_name}")
        return response.status_code == 200 and response.content == release
    except Exception:
        return False


def list_arches(url: str, suite: str, component: str) -> list[str]:
    """Architectures actually served, by listing binary-* directories.

    Never derived from the Release file's `Architectures:` field — see
    `_parse_release_headers`.
    """
    arches = []
    for d in _list_dirs(f"{url.rstrip('/')}/dists/{suite}/{component}/"):
        m = _APT_ARCH_DIR.match(d)
        if m:
            arches.append(m.group(1))
    return sorted(set(arches))


def release_dimensions(url: str, suite: str) -> tuple[list[str], list[str]]:
    """(components, arches) from a suite's Release file. Returns ([], []) if absent.

    The **fallback** for repositories that serve no directory listing at all —
    S3- and CDN-backed vendor repos answer every `dists/` request with 404 while
    serving the files themselves fine. Listing stays authoritative wherever it
    works, because Ubuntu's archive and ports hosts ship a byte-identical
    InRelease advertising architectures neither of them fully serves.
    """
    base = url.rstrip("/")
    for name in ("InRelease", "Release"):
        try:
            with retrying_client(timeout=10, follow_redirects=True) as client:
                r = client.get(f"{base}/dists/{suite}/{name}")
                if r.status_code != 200:
                    if why := _no_answer(r):
                        _missed(f"{base}/dists/{suite}/{name}", why)
                    continue
        except InterruptedError:
            raise
        except Exception as e:
            _missed(f"{base}/dists/{suite}/{name}", network_error(e))
            continue
        result = DetectResult(provider="apt")
        _parse_release_headers(r.text, result)
        if result.components or result.arches:
            return result.components, result.arches
    return [], []


def list_repositories(host_url: str) -> list[str]:
    """Directories under a host root, for browsing.

    Only a convenience: some hosts serve no listing at all (deb.debian.org
    returns a CDN landing page), so pasting a full repository URI must stay a
    first-class path.
    """
    return _list_dirs(host_url if host_url.endswith("/") else host_url + "/")


def _list_dirs(url: str) -> list[str]:
    try:
        with retrying_client(timeout=10, follow_redirects=True) as client:
            r = client.get(url)
            if r.status_code != 200:
                if why := _no_answer(r):
                    _missed(url, why)
                return []
            return _listed_dirs(r.text)
    except InterruptedError:
        raise
    except Exception as e:
        _missed(url, network_error(e))
        return []


def _listed_dirs(html: str) -> list[str]:
    """Relative subdirectory names from an autoindex page.

    Absolute hrefs are dropped: archive.kernel.org's index mixes real
    subdirectories with off-site links, and offering `kernel.org` as a
    directory would be nonsense.

    Matches both quote styles: most autoindexes emit `href="..."`, but
    developer.download.nvidia.com's emits `href='...'`. A double-quote-only
    regex silently matches nothing there, so `candidates` came back empty at
    every directory above a flat repository's actual root — a dead end
    with no error, since an empty listing looks identical to "not a
    repository" (`detect_repository`'s `candidates` field, above).
    """
    names = []
    for href in _listed_links(html):
        if not href.endswith("/"):
            continue
        name = href.rstrip("/")
        if name and name not in names:
            names.append(name)
    return names


def _listed_links(html: str) -> list[str]:
    """Local relative links, including snapshot autoindex symlinks without /."""
    return [href for href in re.findall(r'''href=["']([^"']+)["']''', html)
            if "://" not in href and not href.startswith(("/", "?", "#", ".."))]


def probe_arch_placeholder(url_template: str, placeholder: str) -> list[tuple[str, DetectResult]]:
    """Every (architecture, DetectResult) pair a `$(ARCH)`/`$ARCH` templated
    URL actually resolves to.

    apt fills this token in from the *local* machine's dpkg architecture at
    update time — mmw has no such machine, and the repository's own root
    typically has nothing at it to list (see `apt_sources._parse_one_line_body`
    for why guessing one arch here silently drops the others). There is
    usually no directory to crawl either (GitHub Pages and similar static
    hosts serve no index), so this checks each known architecture directly,
    reusing the same InRelease/dists probe every other repository goes
    through — no new HTTP logic, just more of it.

    Returns the full `DetectResult` per arch, not just the arch name, so a
    caller that also needs the repository's shape (suites, provider — the
    TUI's URL-probe path) never has to probe the same candidate twice.
    """
    # Concurrently: one probe per known arch, each up to a few requests with
    # 8 s timeouts, took minutes one after another against a slow host.
    from concurrent.futures import ThreadPoolExecutor
    arches = sorted(KNOWN_ARCHES)

    interrupted = threading.Event()

    def detect(arch):
        _unanswered.set(None)           # said once, by architecture, below
        with request_scope(interrupted if net.stop_signal.get() is None else None):
            return detect_repository(url_template.replace(placeholder, arch))
    with ThreadPoolExecutor(max_workers=8) as pool:
        try:
            results = [f.result() for f in [pool.submit(contextvars.copy_context().run, detect, a) for a in arches]]
        except BaseException:           # Ctrl-C: the threads are waited for, so end their requests
            interrupted.set()
            raise
    for arch, result in zip(arches, results):
        if result.unanswered:
            _missed(arch, result.error)
    return [(a, r) for a, r in zip(arches, results) if r.provider is not None]


def unasked_arches(missed: list[tuple[str, str]]) -> str:
    """What `watching` heard while a placeholder was resolved, for a person."""
    from mmw.providers.absent import some
    return f"{some(arch for arch, _why in missed)} couldn't be asked about ({missed[0][1]})" if missed else ""


def expand_arch_placeholder(url_template: str, placeholder: str) -> list[str]:
    """Which architectures a `$(ARCH)`/`$ARCH` templated URL actually serves.

    A thin wrapper over `probe_arch_placeholder` for callers (headless `mmw
    add`, config-paste drafts) that only need the architecture names.
    """
    return [arch for arch, _ in probe_arch_placeholder(url_template, placeholder)]


__all__ = [
    "KNOWN_ARCHES",
    "DetectResult",
    "detect_repository",
    "expand_arch_placeholder",
    "probe_arch_placeholder",
    "list_arches",
    "list_components",
    "list_repositories",
    "list_suites",
    "release_dimensions",
    "unasked_arches",
    "watching",
]
