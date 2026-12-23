"""Run-scoped APT trust roots, shared across component/architecture workers."""
import threading
from dataclasses import replace
from urllib.parse import urlsplit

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


def read_release_files(client, base: str, repo_dir: str, *, required: bool = True) -> list[MetadataFile]:
    """`InRelease`, `Release` and `Release.gpg` at `base`: those upstream has.
    One that can't be read is a failed fetch, not a missing file: without it
    the suite would go out unsigned (apt refuses it) or half signed, so it
    raises and the suite stays as it was. `required`: a Release must be there
    (a flat repository may have none)."""
    files, failures, absent = [], [], []
    for name in ('InRelease', 'Release', 'Release.gpg'):
        url = f'{base}/{name}'
        try:
            response = client.get(url)
        except Exception as e:
            failures.append(f'{name}: {type(e).__name__}')
            continue
        if _not_there(response):
            absent.append(f'{name}: http {response.status_code}')
            continue
        if response.status_code != 200:
            failures.append(f'{name}: http {response.status_code}')
            continue
        files.append(MetadataFile(url=url, repo_path=f'{repo_dir}{name}',
                                  content=response.content, is_release=True))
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

    def _lock(self, key):
        with self._guard:
            return self._locks.setdefault(key, threading.Lock())

    def get(self, client, dist_base: str) -> list[MetadataFile]:
        key = dist_base.rstrip('/')
        with self._lock(key):
            if key not in self._files:
                self._files[key] = fetch_release_files(client, key)
            return [replace(f) for f in self._files[key]]

    def refresh(self, client, dist_base: str, seen: bytes) -> list[MetadataFile]:
        key = dist_base.rstrip('/')
        with self._lock(key):
            cached = self._files.get(key)
            if cached is None or (release_content(cached) == seen and key not in self._refreshed):
                # Mark the attempt before I/O: a failing upstream must not send
                # each waiting unit through another round of GETs.
                self._refreshed.add(key)
                self._files[key] = fetch_release_files(client, key)
            return [replace(f) for f in self._files[key]]
