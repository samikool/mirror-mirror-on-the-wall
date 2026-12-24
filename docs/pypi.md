# PyPI

mmw mirrors pypi.org and serves it offline at PyPI's own hostnames. On the far
side, `pip install` and `uv add` work with stock settings: no `--index-url`,
no `--find-links`. Every package the mirror lists installs, dependencies
included.

---

## What it mirrors

One `pypi` source, two ways to choose what goes in. They can be used
together, and they publish into one index.

| | What | Guarantee |
|---|---|---|
| `all = true` | Every project's latest release a client can install, plus the older releases its dependencies require ("latest + closure") | `pip install <pkg>` works for every package listed |
| `requirements` | Your list, resolved **together** by uv, like `pip download -r`, but for every target at once, plus the build tools for anything built from source | `pip install -r <the list>` works |

Everything is per **target**: a Python version × platform × arch.

- **Platforms:** `linux-glibc` (most distros), `linux-musl` (Alpine), `windows`, `macos`.
- **Arches:** `amd64`, `arm64`.
- **OS floors** (`glibc`, `musl`, `macos`; defaults `2.31` = Ubuntu 20.04,
  `1.2`, `11.0`) name the oldest far-side systems. A release only counts as
  installable if a machine that old can install it.
- **Python patch releases:** a release counts for 3.9 if any 3.9.x can install
  it, so one that excludes only 3.9.0 is mirrored. Dependencies that only early
  or only late patch releases need both come.

Anything that can't be guaranteed is listed in each unit's report, never
dropped silently. That includes a dependency with no compatible file, or an
extra that pulls in something unmirrored.

## Add it

```bash
mmw add pypi --python 3.12 --platform linux-glibc --arch amd64 --all           # all of PyPI
mmw add pypi --python 3.12 --req "django>=5" --req numpy --requirements-file reqs.txt    # or a list
```

There is one PyPI source: adding it again replaces what it selects. For both, give
`--all` and `--req` in one command. `mmw source edit pypi` changes only what you name.

or in `mmw.toml`:

```toml
[[sources]]
provider     = "pypi"
pythons      = ["3.12"]
platforms    = ["linux-glibc", "windows"]
arches       = ["amd64"]
all          = true
requirements = ["django>=5"]
requirements_file = "reqs.txt"     # next to mmw.toml; re-read every sync
```

In `mmw manage`, open **Sources → Add → PyPI** (also offered during first-run
setup), or **Edit** on the existing PyPI source. Every key above is on that
form. **Check requirements** resolves the list for each target with uv
without saving anything, and shows ✓ with the package count, or ✗ with uv's
reason (usually the conflict), per target.

`mmw dry-run` shows the exact size first. The straight mirror of all of PyPI
for one target is roughly 0.7–1.3 TB.

Requirements lines take names, versions, extras and markers. Options (`-r`,
`-e`), URLs, local paths and `--hash` are refused.

> Like `pip download -r`, resolving the list may build an sdist to read its
> metadata, which runs that package's build backend on the mirror host. Build
> requirements are static only: what a backend asks for at build time is not
> mirrored.

## Retention

When a newer release replaces one, the old one leaves the keep set. Each
network decides how long it stays published, so lock files and pinned
requirements keep working:

```toml
[[networks]]
name = "lab"
retention = "90d"   # current | forever | <N>d   (default 90d)
```

The window is counted back from the day of the point being published, not
from today: publishing or transferring a point lays out what its own day's
window held, the same tree every time. The pool keeps a file while a kept
point holds it (history is kept in full unless `keep_points` says otherwise).

A sync is recorded as a point only when every part of the source synced: a
wheel that couldn't be fetched may be what another one needs. Until then sync
says so and exits 1, and publish and bundle stay on the last complete point.
Sync again, or `mmw retry-failed` for the missing files alone.

What PyPI itself doesn't have, or has wrong, doesn't hold the rest back for good:

- A file PyPI lists but answers with 404 fails that sync. If the next sync gets
  the same answer, the file is left out, sync names it (⚠) and the newest
  release that does exist is taken instead. Every sync asks for it again.
- The same goes for a file whose bytes don't match the checksum PyPI states. The
  wrong bytes are never stored. To see whether the file has been put right, sync
  reads it whole only when its ETag, date or size changes, or after a week. If
  more than 200 files are missing or wrong at once, or a web page comes instead
  of a file, a server or proxy is broken: nothing is left out, and sync goes on
  failing until that is mended.
- Core metadata (`.metadata`) that doesn't match its checksum is left off and
  named; the release comes all the same, and pip reads the wheel instead.
- A release whose dependencies can't be read is left for the next sync, and a
  project page that can't be read stays as it was. Both are said, and sync
  exits 1.
- A project page older than PyPI's own listing is said and read again next time.

## The far side

Publishing writes `pypi.org/…` (generated PEP 503/691 pages and
`/pypi/<name>/json`) and `files.pythonhosted.org/…` (the files at their real
paths, with PEP 658 metadata), plus the nginx sites and certificate names for
both hosts. The pages are the published point's: they travel with it in a
bundle, so a far side serving an earlier date lists exactly the files it
serves. Each network gets a `PYPI.md` with:

- DNS or hosts entries for `pypi.org` and `files.pythonhosted.org`;
- trusting the mmw CA:
  - pip ≥ 24.2 on Python ≥ 3.10 uses the system store; older pip uses `PIP_CERT`;
  - uv uses `UV_NATIVE_TLS=1` or `SSL_CERT_FILE`;
  - requests-based tools use `REQUESTS_CA_BUNDLE`.

A far side that several networks send PyPI to serves the newest bundle's
packages, or all of them together with `mmw site combine pypi`: see
[PyPI and VS Code from several networks](far-side.md#pypi-and-vs-code-from-several-networks).

## Tested with

Every change runs a real-client test (`tests/test_pypi_client_e2e.py`, see
`tests/e2e/README.md`). Stock **pip** from `python:3.13-slim` and mmw's
bundled **uv**, in an offline container, install through the generated nginx
with TLS at `pypi.org` and `files.pythonhosted.org`. The test covers:

- a dependency pinned below the newest release;
- an sdist built with mirrored build tools;
- `--require-hashes`;
- a `uv.lock` round-trip;
- the same again on a far side that rendered its own pages from a bundle.
