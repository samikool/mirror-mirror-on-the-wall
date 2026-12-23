"""Run-scoped APT trust roots, shared across component/architecture workers."""
import contextlib
import threading
from dataclasses import replace
from urllib.parse import urlsplit

from mmw.core.http import HostUnavailable, is_web_page, lending, network_error
from mmw.providers.base import MetadataFile


def _not_there(response) -> bool:
    """Whether upstream says it has no such file. Only that is a reason to
    mirror a suite without it. S3 (and its likes) answer 403 AccessDenied for
    a file that isn't there when the bucket can't be listed."""
    return response.status_code in (404, 410) or (
        response.status_code == 403 and b'<Code>AccessDenied</Code>' in response.content[:2048])


def fetch_release_files(client, dist_base: str) -> list[MetadataFile]:
    """Read a suite's trust roots together; never cache an unusable Release."""
    suite_path = urlsplit(dist_base).path.rsplit('/dists/', 1)[-1]
    return read_release_files(client, dist_base, f'dists/{suite_path}/')


def _no_release(name: str, body: bytes) -> str | None:
    """Why `body` can't be the release file `name`: a login page answers
    for any of them."""
    if not body.strip():
        return "an empty answer came"
    return "a web page came instead" if is_web_page(body) else None


def read_release_files(client, base: str, repo_dir: str, *, required: bool = True, known: bool = False) -> list[MetadataFile]:
    """`InRelease`, `Release` and `Release.gpg` at `base`: those upstream has.
    One that can't be read is a failed fetch, not a missing file: without it
    the suite would go out unsigned (apt refuses it) or half signed, so it
    raises and the suite stays as it was. `required`: a Release must be there
    (a flat repository may have none). `known`: the last sync had one."""
    files, failures, absent, pages = [], [], [], []
    for name in ('InRelease', 'Release', 'Release.gpg'):
        url = f'{base}/{name}'
        try:
            response = client.get(url)
        except Exception as e:
            if isinstance(e, InterruptedError):
                raise
            if isinstance(e, HostUnavailable):      # nor will it say anything of the others
                failures = [str(e)]
                break
            failures.append(f'{name}: {network_error(e)}')
            continue
        if _not_there(response):
            absent.append(f'{name}: http {response.status_code}')
            continue
        if response.status_code != 200:
            failures.append(f'{name}: http {response.status_code}')
            continue
        if (why := _no_release(name, response.content)) is not None:
            pages.append(f'{name}: {why}')
            continue
        files.append(MetadataFile(url=url, repo_path=f'{repo_dir}{name}',
                                  content=response.content, is_release=True))
    if files or required or known:
        failures += pages           # (a flat repository without any, on a host with a page for everything: none)
    if required and not release_content(files):
        raise RuntimeError(f'no usable Release file at {base} — ' + ('; '.join(failures + absent) or 'nothing served'))
    if failures:
        raise RuntimeError(f"couldn't read {base}/{'; '.join(failures)} — nothing was changed; try again")
    return files


def release_content(files: list[MetadataFile]) -> bytes:
    return next((f.content for f in files
                 if f.is_release and not f.repo_path.endswith('.gpg') and f.content), b'')


class ReleaseSnapshots:
    """Fetch once per suite, with at most one stale-index refresh per run.

    Returned records are private copies: providers attach fetched index bytes
    to metadata, so mutable records must never be shared between workers.
    """
    def __init__(self):
        self._guard = threading.Lock()
        self._locks: dict[str, threading.Lock] = {}
        self._files: dict[str, list[MetadataFile]] = {}
        self._refreshed: set[str] = set()
        self._failed: dict[str, str] = {}

    @contextlib.contextmanager
    def _lock(self, key):
        with self._guard:
            lock = self._locks.setdefault(key, threading.Lock())
        if not lock.acquire(blocking=False):
            with lending():                 # another unit is asking: only waiting
                lock.acquire()
        try:
            yield
        finally:
            lock.release()

    def _fetch(self, client, key):
        """A suite whose Release can't be read isn't asked for again by each
        of its components: that is one failure, not many."""
        if key in self._failed:
            raise RuntimeError(self._failed[key])
        try:
            return fetch_release_files(client, key)
        except InterruptedError:
            raise
        except Exception as e:
            self._failed[key] = str(e)
            raise

    def get(self, client, dist_base: str) -> list[MetadataFile]:
        key = dist_base.rstrip('/')
        with self._lock(key):
            if key not in self._files:
                self._files[key] = self._fetch(client, key)
            return [replace(f) for f in self._files[key]]

    def refresh(self, client, dist_base: str, seen: bytes) -> list[MetadataFile]:
        key = dist_base.rstrip('/')
        with self._lock(key):
            cached = self._files.get(key)
            if cached is None or (release_content(cached) == seen and key not in self._refreshed):
                # Mark the attempt before I/O: a failing upstream must not send
                # each waiting unit through another round of GETs.
                self._refreshed.add(key)
                self._files[key] = self._fetch(client, key)
            return [replace(f) for f in self._files[key]]
