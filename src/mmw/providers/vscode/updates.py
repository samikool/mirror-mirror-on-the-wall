"""The VS Code update API: the latest build per identity, and which server
commits to keep.

`GET /api/update/{identity}/{quality}/{commit}` answers 204 when `commit` is
current and otherwise the latest build's JSON (url, version = commit,
sha256hash, timestamp, …). Asking with a long-gone commit always yields the
latest — vscodeoffline's trick.
"""
import json
import random

import httpx

from mmw.core.http import HostUnavailable, json_answer, network_error, pause

UPDATE_URL = "https://update.code.visualstudio.com/api/update/{ident}/{quality}/{commit}"
OLD_COMMIT = "7c4205b5c6e52a53b81c69d2b2dc8a627abaa0ba"
RETAIN_PREVIOUS = 2
LATEST = ".vscode-meta/latest/"
PREVIOUS = ".vscode-meta/previous/"
ATTEMPTS = 6
BACKOFF = 1.0                      # seconds, doubled per retry; tests set 0
_REQUIRED = ("url", "version", "sha256hash")


def meta_path(ident: str, quality: str, commit: str) -> str:
    return f".vscode-meta/update/{ident}/{quality}/{commit}.json"


def latest(client, ident: str, quality: str, *, on_wait=None) -> dict | None:
    """The latest build's JSON, or None when the API serves no such build.

    429, 5xx and transport failures are retried with jittered backoff (each
    wait reported through `on_wait`); persistent failure raises RuntimeError."""
    url = UPDATE_URL.format(ident=ident, quality=quality, commit=OLD_COMMIT)
    delay = BACKOFF
    last = ""
    for attempt in range(ATTEMPTS):
        try:
            resp = client.get(url)
        except HostUnavailable as e:
            raise RuntimeError(f"update API: {e}") from None
        except httpx.HTTPError as e:
            last = network_error(e)
        else:
            if resp.status_code in (204, 404):
                return None
            if resp.status_code == 200:
                break
            last = f"HTTP {resp.status_code}"
            if resp.status_code != 429 and resp.status_code < 500:
                raise RuntimeError(f"update API answered {last} for {ident}/{quality}")
        if attempt < ATTEMPTS - 1:
            wait = delay * (1 + random.random() / 2)
            if on_wait:
                on_wait(f"update API: {last} for {ident} — retrying in {wait:.0f}s")
            pause(wait)
            delay *= 2
    else:
        raise RuntimeError(f"update API still failing ({last}) for {ident}/{quality} "
                           f"after {ATTEMPTS} attempts")
    try:
        data = json_answer(resp.content)
    except ValueError as e:
        raise RuntimeError(f"update API for {ident}/{quality}: {e}") from None
    missing = [k for k in _REQUIRED if not data.get(k)]
    if missing:
        raise ValueError(f"update API answer for {ident}/{quality} lacks {', '.join(missing)}")
    return data


def latest_path(ident: str, quality: str) -> str:
    """{"version": commit}: the build upstream names the latest, stored only
    while that isn't the newest one kept (upstream pulled a newer one)."""
    return f"{LATEST}{ident}/{quality}.json"


def previous_path(ident: str, quality: str) -> str:
    """The builds held before one that hasn't been fetched yet: should it turn
    out not to exist, they are what there is."""
    return f"{PREVIOUS}{ident}/{quality}.json"


def _read(history, path):
    raw = history.read(path)
    try:
        return json.loads(raw) if raw else None
    except ValueError:
        return None


def _age(build: dict):
    return build.get("timestamp") or 0


def held(history, ident: str, quality: str) -> list[dict]:
    """The builds of this unit whose file the pool has, newest first. (Its
    refs also name what it wanted and never got.)"""
    known = [_read(history, path) for path in history.paths(f".vscode-meta/update/{ident}/{quality}/")]
    known += _read(history, previous_path(ident, quality)) or []
    builds = {b["version"]: b for b in known if isinstance(b, dict) and all(b.get(k) for k in _REQUIRED)}
    pooled = history.pooled({b["sha256hash"] for b in builds.values()})
    return sorted((b for b in builds.values() if b["sha256hash"] in pooled), key=_age, reverse=True)


def last_named(history, builds: list[dict], ident: str, quality: str) -> dict:
    """Of `builds`, the one upstream last named the latest."""
    named = (_read(history, latest_path(ident, quality)) or {}).get("version")
    return next((b for b in builds if b["version"] == named), builds[0])


def newest(builds) -> dict:
    return max(builds, key=_age)
