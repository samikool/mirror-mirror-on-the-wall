# Configuration

`mmw` reads **`mmw.toml` from the current working directory**, or from the
directory `mmw --config DIR` names. There is no system-wide config and no
`~/.config` lookup: the directory *is* the selector, so two mirrors on one
machine are two directories.

> **Generated file — do not hand-edit.** The key tables below are built from the
> pydantic models in `src/mmw/core/config.py`:
> `uv run python docs/tools/gen_config_docs.py`

**Unknown keys are a hard error.** Every model is `extra="forbid"`, so a typo
(`arch = ` instead of `arches = `) fails the load with a message instead of
being silently ignored — and by the same token an *undocumented* key is
undiscoverable, which is why this file is generated from the models rather than
written by hand. The pre-1.0 `[[mirrors]]` format is explicitly rejected; use
`[[sources]]`.

**What you write in it stays.** `mmw` changes this file too (`mmw add`, the TUI).
It then writes only the entries that changed, and in those only the keys that
changed: your comments, order and layout stay. A list that changed is written
anew, without the comments inside it, and a source's or network's own comments
go with it when it is removed.

**Empty means all.** An empty or omitted `suites` / `components` / `arches` list
means "everything upstream serves", resolved by listing the repository at sync
time. It never means "nothing". Read
[Sizing](../README.md#sizing) before leaving `suites` blank on a
distribution archive.

## A complete example

```toml
[settings]
mirror_dir = "/data/repos"
# database = "/fast/mmw/mmw.db"   # default {mirror_dir}/.pool/mmw.db
max_connections = 16

# Ubuntu's amd64/i386 archive.
[[sources]]
url = "http://archive.ubuntu.com/ubuntu"
provider = "apt"
suites = ["noble", "noble-updates", "noble-security"]
components = ["main", "universe"]
arches = ["amd64"]
dist_upgrade = true               # mirror changelogs.ubuntu.com meta-release too

  [[sources.suite_overrides]]     # -updates: main only
  suite = "noble-updates"
  components = ["main"]

# The other five architectures live on a different host, so they are a
# different repository — identity is the URI.
[[sources]]
url = "http://ports.ubuntu.com/ubuntu-ports"
suites = ["noble", "noble-updates"]
components = ["main"]
arches = ["arm64"]

# A vendor repository with a key we can fetch now and carry across later.
[[sources]]
url = "https://packages.microsoft.com/repos/code"
suites = ["stable"]
components = ["main"]
arches = ["amd64"]
gpg_key_url = "https://packages.microsoft.com/keys/microsoft.asc"

# A flat repository: Packages at the root, architecture baked into the URL.
[[sources]]
url = "https://developer.download.nvidia.com/compute/cuda/repos/ubuntu2404/sbsa"
provider = "apt-flat"

[[networks]]
name = "lab"
root = "/srv/lab"                 # publish's destination
bundle_dir = "/media/transfer"    # bundle's destination — independent of root
prune = true
dist_upgrade = true
# certs = false                   # default true: TLS key and CSR (HTTPS)
# nginx = false                   # default true: nginx image, config and Compose setup

  # amd64 only for this site, every component we mirrored.
  [[networks.select]]
  source = "http://archive.ubuntu.com/ubuntu"
  suites = ["noble", "noble-updates"]
  arches = ["amd64"]

  # No select entry for a repository means it is not published to this
  # network at all — unless there is no `select` block anywhere, in which
  # case every mirrored repository is published.
  [[networks.select]]
  source = "https://packages.microsoft.com/repos/code"
```

## `[settings]`

| Key | Type | Default | Meaning |
|-----|------|---------|---------|
| `mirror_dir` | path | **required** | Where everything lands: `.pool/` (blobs + the SQLite index), `keys/`, and `certs/` for networks with `certs = true`. **No browsable mirror tree is created here** — trees exist only at publish destinations. Needs to be on a filesystem that supports hardlinks, and ideally the same filesystem as your publish roots, or publishing copies instead of linking. |
| `keep_points` | int or string | `'all'` | Repository history kept per suite: `all` (the default — pruning history is manual), a count, or an age such as `90d` (counted from when a point stopped being current). Override per source. Written to `mmw.toml` only when it isn't `all`, so a config saved with the old default of 3 now keeps everything. Set with `mmw keep VALUE` or Settings. |
| `max_connections` | int | `os.cpu_count()`, or `10` if that is unavailable | Global cap on simultaneous HTTP downloads — across *all* mirrors, not per mirror. Also the size of the single thread pool every network operation (metadata, packages, GPG keys) runs on. Raise it for a fast link and many small files; lower it if you are being rate-limited or the disk is the bottleneck. |
| `update_check` | bool | `true` | Check PyPI for a newer mmw on connected-side commands and in the connected TUI. Help and `mmw site` skip the check. `MMW_NO_UPDATE_CHECK=1` also turns it off. |
| `disk_write_threads` | int | `8` | How many links, unlinks and renames run at once on a cold cache (publish, prune). `1` is the old serial behaviour. |
| `disk_read_threads` | int | `16` | How many stats, opens and small reads run at once on a cold cache (verify, bundle pre-flight). `1` is the old serial behaviour. |
| `disk_readahead` | int | `16` | How many files a stream (a bundle being written) opens ahead of the one it is writing. `0` turns read-ahead off. |
| `theme` | string | `'mmw'` | Colour theme for the TUI: `mmw`, `mmw-light`, any built-in Textual theme (`nord`, `gruvbox`, `tokyo-night`, `catppuccin-mocha`, …), or the name of a custom theme file in `themes/` beside `mmw.toml`. Changed from the Settings page or the command palette (Ctrl+P); an unknown name falls back to `mmw` with a warning. See [themes.md](themes.md). |
| `database` | path | `{mirror_dir}/.pool/mmw.db` | The pool's SQLite database. Publish, bundle and verify read it heavily, so on a spinning pool disk put it on a fast disk; the pool's `packages/` and `tmp/` stay under `mirror_dir`. Always written on save. Move it with Settings → **Move…** or `mmw move-database PATH`; if you edit this key by hand, move the file (and its `-wal`/`-shm`) yourself — mmw refuses to start over an existing pool whose database is not where this says. |

HTTP reads, including initial Release/index fetches, use up to four attempts
for connection failures, HTTP 408/429, and 5xx responses, with exponential
backoff and jitter. `Retry-After` accepts seconds or an HTTP date; on an answer
that did work it is ignored. A 429 without a valid header pauses for at least 60
seconds. Cooldowns apply to every client and worker requesting that hostname
within the running mmw process; other hosts continue, and files of a paused
host step aside for theirs.

A host is given up for the moment, so that what needs it fails at once and
the rest of the sync goes on:

- when it asks for a pause of more than five minutes: sync says until when
- when it has answered nothing for two minutes (20 seconds if it never answered
  at all), or its certificate isn't trusted

One request a minute checks whether it is back. The next sync asks it afresh.

A connection has 15 seconds to come about, with IPv6 and IPv4 tried side by
side. A server that sends nothing for a minute, or less than 6 KB in one, is
asked again. A package download goes on where it broke off as long as each
connection brings something, however many it takes. What has arrived of a large
package with a known checksum is kept for the next sync, for up to 14 days.

Ctrl-C, and Stop in the TUI, end a sync within a few seconds, also while it
waits for a server. Ctrl-C a second time ends mmw at once. Nothing is lost
either way: the next sync goes on from there.


## `[[sources]]`

One table per upstream repository. The only required key is `url`.

| Key | Type | Default | Meaning |
|-----|------|---------|---------|
| `url` | string | **required** | **The identity of the repository** — host plus path, the thing you would put after `deb ` in a sources.list. Everything else about a source is optional. Normalized before comparison (host lowercased, trailing slash and a default port folded), so `HTTPS://Deb.Debian.org/debian/` and `https://deb.debian.org/debian` are one repository, not two. The *path* is compared as written — a webserver may serve `/Ubuntu` and `/ubuntu` differently. Two entries with the same identity are merged, never duplicated. |
| `provider` | `apt` \| `apt-flat` | `'apt'` | `apt` for a normal repository with a `dists/` hierarchy; `apt-flat` for one that serves `Packages` at its root (suite `/`). VS Code, PyPI and folders of your own packages are `[[sources]]` too, with keys of their own (below). A flat repository is never arch-expanded — its architecture is baked into the URL. |
| `name` | string | derived from the URL | Cosmetic handle used in the TUI, in log lines and as the `refs` key. Derived from the URL when absent (`archive.ubuntu.com/ubuntu` → `ubuntu-archive`) and omitted from a saved file when it equals what would be derived. Changing it renames the mirror's rows; it is **not** identity. |
| `label` | string | derived from the URL | Grouping for GPG keys only: keys land in `{mirror_dir}/keys/{label}/`. Derived from the host's domain, so `us.archive.ubuntu.com` and `archive.ubuntu.com` both give `ubuntu` and a country mirror's keys sit beside the primary's. Never identity. |
| `arches` | list of string | `[]` — *all* | One sync unit per architecture, with the arch in the mirror name. **Empty means every architecture this host actually serves**, discovered by listing `binary-*` directories at sync time (not by trusting the `Architectures:` field in `Release`, which Ubuntu ships identically on archive and ports while each host serves only some of them). Each architecture multiplies the download. One that a suite doesn't have (riscv64 in Debian bookworm) is left out of that suite, and every sync says so. |
| `suites` | list of string | `[]` — *all* | Which releases to mirror (`noble`, `noble-updates`, `bookworm-security`, …). **Empty means every suite the repository publishes** — `archive.ubuntu.com` publishes 55 of them, so leaving this blank there is a multi-terabyte instruction. See [Sizing](../README.md#sizing). |
| `components` | list of string | `[]` — *all* | `main`, `universe`, `contrib`, … **Empty means every component the repository publishes.** Overridable per suite with `suite_overrides`. |
| `suite_overrides` | table array | *(unset)* | A list of `{suite, components}` tables replacing `components` for one suite — for `main` only on `-updates` while taking everything on the base suite. Mirroring adds to these, never narrows them. |
| `include_sources` | bool | `false` | Also mirror `deb-src` source indexes and the `source/` index files. Off by default because source packages roughly double a suite's size and almost no airgapped client wants them. Set automatically when an imported apt config carried a `deb-src` line. |
| `gpg_key_url` | string | *(unset)* | Fetched during sync and written to `{mirror_dir}/keys/{label}/` in both encodings (`.asc` armour and `.gpg` keyring), served at `/mmw-keys/` — unless `gpg_key` is set, which fills that instead. Like an `extra_files` entry, the exact bytes are also published at the URL's own path. There is no built-in catalog of well-known key locations — if you do not state one, no key is fetched. A file with several keys gives all of them. A fetch failure, or an answer that isn't a key, is reported, and the last good key is kept. |
| `gpg_key` | string | *(unset)* | The armoured key itself, inline. This is what an imported deb822 stanza with an inline `Signed-By:` block becomes. It is kept in `mmw.toml` rather than only on disk on purpose: an airgapped network is exactly where a key *URL* cannot be reached, so the config alone has to be able to reproduce the mirror, and `keys/` is an output directory that gets rebuilt. |
| `gpg_key_name` | string | *(unset)* | Filename stem for the emitted key files — `nvidia-spark-repo` gives `keys/nvidia/nvidia-spark-repo.asc` and `.gpg`. Taken from the basename of a `Signed-By:` *path* when a config named a keyring file mmw does not have, which is also the handle `mmw add --keys-dir` matches against to supply it later. |
| `extra_files` | list of string | `[]` | Any other upstream URLs a vendor's install instructions fetch — a sources `.list`, a key on another path or host, a keyring `.deb`. Each is fetched every sync and published byte-for-byte at its own path (`https://nvidia.github.io/libnvidia-container/stable/deb/nvidia-container-toolkit.list` → `{root}/nvidia.github.io/libnvidia-container/stable/deb/nvidia-container-toolkit.list`), so the vendor's commands work unchanged once DNS points at the mirror. A host that only serves such a file gets a server block and a certificate name. A failed fetch keeps the last good copy; removing a URL removes its copy. Must name a file, with no query string; 64 MiB at most. |
| `keep_points` | int or string | *(unset)* | Repository history per suite: a count, `all`, or an age such as `90d`. Omitted uses `[settings] keep_points`. Set with `mmw keep VALUE --repo NAME`, or edit the source's History fields. |
| `keep_suites` | string or int or string | `{}` | Per-suite repository retention overrides, for example `{ bookworm = "all", sid = 1 }`. Same values as `keep_points`. Set with `mmw keep VALUE --repo NAME --suite SUITE`. |
| `dist_upgrade` | bool | `false` | Ubuntu only. Also mirror `changelogs.ubuntu.com/meta-release*`, which `do-release-upgrade` reads to discover releases, and the upgrade tool tarballs under `main/dist-upgrader-all/`. A **declared** opt-in — it is never inferred from a distro name. Pair it with `dist_upgrade` on the network that should publish those files. |


### `[[sources.suite_overrides]]`

| Key | Type | Default | Meaning |
|-----|------|---------|---------|
| `suite` | string | **required** | The suite this override applies to. Must be one of the source's `suites`. |
| `components` | list of string | **required** | Components for that suite, replacing the source-level `components` entirely. |


### What a source expands into

Each source becomes one **sync unit** per suite × component × architecture, named
`{name}-{suite}-{component}-{arch}`. That is why the architecture is part of
the name: two sync units sharing a name would share a `refs` key, and the second
one's index reconcile would silently delete the first one's. Duplicate source
*and* mirror names are rejected at load time.

A flat (`apt-flat`) source is a single sync unit and is never arch-expanded.

### VS Code: `provider = "vscode"`

The Microsoft Marketplace — extensions, desktop builds and server builds — as
one source. Units are `{name}-extensions-{platform}` and
`{name}-{desktop|server}-{platform}-{quality}`.

```toml
[[sources]]
provider  = "vscode"
kinds     = ["extensions", "server"]
platforms = ["linux-x64"]

[sources.extensions]
top_n = 200
ids   = ["golang.go", "ms-python.python"]
```

| Key | Type | Default | Meaning |
|-----|------|---------|---------|
| `provider` | `vscode` | **required** | `"vscode"` — the Microsoft Marketplace. At most one per config. |
| `name` | string | `'vscode'` | Prefix of the sync-unit names (`vscode-extensions-linux-x64`, …). |
| `label` | string | `'vscode'` | Grouping label. Rarely worth changing. |
| `url` | string | `'https://marketplace.visualstudio.com'` | Fixed to `https://marketplace.visualstudio.com`; any other value is refused (Open VSX would be its own provider). |
| `kinds` | list of string | `[]` — *all* | `extensions` (VSIX and their assets), `desktop` (installers, archives, .deb/.rpm), `server` (VS Code Server + CLI builds Remote-SSH installs; the latest and the two previous commits are kept so clients a release behind can still connect). |
| `platforms` | list of string | `[]` — *all* | Target platforms: `linux-x64`, `linux-arm64`, `linux-armhf`, `alpine-x64`, `alpine-arm64`, `win32-x64`, `win32-arm64`, `darwin-x64`, `darwin-arm64`, `web`. Platform-neutral (universal) extensions are always included. |
| `qualities` | list of string | `[]` — *all* | `stable`, `insider` — for desktop and server builds. |
| `extensions` | table | nothing selected | The `[sources.extensions]` table — which extensions to mirror. |


#### `[sources.extensions]`

| Key | Type | Default | Meaning |
|-----|------|---------|---------|
| `top_n` | int | *(unset)* | The N most-installed extensions, re-evaluated every sync. |
| `ids` | list of string | `[]` | Extension ids, `publisher.name` (case-insensitive). Their dependencies and extension-pack members are added automatically; an id that does not exist is reported, not fatal. |
| `all` | bool | `false` | Every extension on the marketplace — over 100,000. Very large; check `mmw dry-run` first. |
| `prerelease` | bool | `false` | Mirror a newer prerelease beside the newest release. Off: the newest release per platform, even when the newest build is a prerelease. |


### PyPI: `provider = "pypi"`

pypi.org, filtered to targets (Python × platform × arch). Units are
`{name}-all-universal` (pure wheels and sdists) and
`{name}-all-{python}-{platform}-{arch}`. Each keeps every project's
latest installable release plus the older releases its dependencies need;
what cannot be guaranteed is listed in the unit's report.

```toml
[[sources]]
provider  = "pypi"
pythons   = ["3.12"]
platforms = ["linux-glibc"]
arches    = ["amd64"]
all       = true
```

| Key | Type | Default | Meaning |
|-----|------|---------|---------|
| `provider` | `pypi` | **required** | `"pypi"` — pypi.org. At most one per config. |
| `name` | string | `'pypi'` | Prefix of the sync-unit names (`pypi-all-universal`, `pypi-all-3.12-linux-glibc-amd64`, …). |
| `label` | string | `'pypi'` | Grouping label. Rarely worth changing. |
| `url` | string | `'https://pypi.org/simple/'` | Fixed to `https://pypi.org/simple/`; any other value is refused. |
| `pythons` | list of string | `[]` — *all* | CPython versions: `3.9` … `3.14`. |
| `platforms` | list of string | `[]` — *all* | `linux-glibc` (manylinux wheels), `linux-musl` (musllinux: Alpine), `windows`, `macos`. glibc and musl wheels do not install on each other. |
| `arches` | list of string | `[]` — *all* | `amd64`, `arm64`. |
| `glibc` | string | `'2.31'` | Oldest glibc on the far side (`2.31` = Ubuntu 20.04; at least `2.17`). A release counts as installable only if a client this old can install one of its wheels. |
| `musl` | string | `'1.2'` | Oldest musl on the far side (`1.2` = Alpine 3.13+). |
| `macos` | string | `'11.0'` | Oldest macOS on the far side. |
| `sdists` | bool | `false` | Also mirror the sdist of every kept release. Off, an sdist is still mirrored when a dependency has no compatible wheel. |
| `all` | bool | `false` | The straight mirror: every project's latest installable release per target, plus the older releases its dependencies require. Very large — run `mmw dry-run` first. |
| `requirements` | list of string | `[]` | Packages that must install **together**, requirements.txt style (names, versions, extras, markers; no options, URLs, paths or hashes). Resolved per target by uv against PyPI; the solution and the build tools of anything built from source are mirrored, in `{name}-req-*` units. Like `pip download -r`, resolving may build an sdist to read its metadata, which runs that package's build backend on the mirror host. Build requirements are static only: what a backend asks for at build time (`get_requires_for_build_wheel`) is not mirrored. |
| `requirements_file` | string | none | A requirements.txt-style file of the same, relative to `mmw.toml`; re-read every sync and unioned with `requirements`. |


### Your own packages: `provider = "apt-local"`

A folder of `.deb` files that mmw serves as a signed apt repository at the
address you give it. Syncing scans the folder (unchanged debs are not read
again), builds the indexes and signs them with an mmw signing key
(`mmw signing-key`, or Settings → Signing keys); from the pool on it is
published and bundled like any other repository. One unit, named `{name}`.
`mmw sources-file NAME` prints what a client puts in
`/etc/apt/sources.list.d/`, and the same file is published beside the
repository.

Debian 13's apt refuses some keys older ones take: RSA below 2048 bits, DSA,
brainpool and secp256k1 curves, and any key whose own signature uses SHA-1. RSA
below 3072 bits it takes until 2030-02-01. `mmw signing-key import`, `list` and
the Signing keys page say so of a key you bring; the ones mmw generates
(ed25519) are fine. They also say when a key ends, or has ended: from then on it
can't sign, and clients refuse what it signed. A key renewed elsewhere imports
again under its name.

```toml
[[sources]]
provider = "apt-local"
url      = "https://tools.example.lan/apt"
folder   = "debs"
key      = "tools"
```

| Key | Type | Default | Meaning |
|-----|------|---------|---------|
| `provider` | `apt-local` | **required** | A folder of your own `.deb` files. |
| `url` | string | **required** | The address clients use — `http(s)://host/path`. It is the identity, and decides the published path (`{host}/{path}`) exactly as an upstream's URL does. |
| `folder` | string | **required** | The folder of `.deb` files, searched recursively; relative to `mmw.toml`. Never modified. Two debs with the same package, version and architecture but different contents are refused. |
| `key` | string | **required** | The mmw signing key that signs it. Clients trust its public half, published at `/mmw-keys/{label}/{key}.gpg` on every host the network serves. |
| `name` | string | derived from the URL | The unit's name. |
| `label` | string | derived from the URL | Key grouping directory (`keys/{label}/`). |
| `structured` | bool | `false` | Off: a flat repository (`deb URL ./`). On: `dists/{suite}/{component}/binary-{arch}/`, debs under `pool/{component}/`; `Architecture: all` debs appear in every architecture's index. |
| `suite` | string | `'stable'` | The suite, when `structured`. |
| `component` | string | `'main'` | The component, when `structured`. |
| `contents` | bool | `false` | Also write `Contents-{arch}` files, so `apt-file` finds these packages. It reads every deb's file list (once; unchanged debs are cached), so syncing and signing can take significantly longer. |


## `[[networks]]`

A network is a named downselect of the mirror — what one site gets. `publish`
and `bundle` are verbs over it, each with its own optional destination. A
network with neither `root` nor `bundle_dir` is a valid config; the verb whose
destination is unset says so rather than inventing one.

| Key | Type | Default | Meaning |
|-----|------|---------|---------|
| `name` | string | **required** | Identifies the network in `-n` flags, in `{mirror_dir}/certs/{name}/`, in the bundle ledger at `{mirror_dir}/bundles/{name}/`, and in bundle filenames. Removing a network clears its bundle ledger, so reusing a name later starts clean rather than inheriting delta history the far side never received. |
| `root` | path | *(unset)* | The `publish` verb's destination. Trees are materialized at `{root}/{hostname}/{upstream_path}/` as hardlinks into the pool. Publishing all networks skips one without a `root` with a message. Selecting it explicitly with `mmw publish -n NAME` exits 1. A pruning publish removes what it does not publish under `root`, so it may not be (or hold) `mirror_dir`, nor overlap another network's `root` — such a config is refused at load. |
| `bundle_dir` | path | *(unset)* | The `bundle` verb's destination. Independent of `root`: a network may have neither, one, or both. `mmw bundle --out` overrides it for one run. Never inside a publish `root`: the tarballs would be served, then pruned. |
| `select` | table array | `[]` — every mirrored repository | A list of `[[networks.select]]` tables — what this network publishes, **by dimension, never by mirror name**. Omitting `select` entirely publishes every mirrored repository. See the table below. |
| `prune` | bool | `true` | Delete files at the destination that the current refs set no longer wants. **This is what makes a published tree exactly match the mirror**, and it is why a network that selects one architecture of a shared-base repository removes the other architecture's files from *that tree* (the pool keeps them). `by-hash/` is swept separately, keeping the newest two stale generations for clients that are mid-`apt update`. |
| `dist_upgrade` | bool | `false` | Publish `changelogs.ubuntu.com/meta-release*` to the network root and write an `UPGRADE.md` with the DNS entries this network actually needs (derived from its own mirrors) and the LTS upgrade paths parsed out of the mirrored meta-release file. Needs `dist_upgrade = true` on the Ubuntu source too, or there is nothing to publish. |
| `certs` | bool | `true` | Generate a 4096-bit TLS key and CSR for the network in `{mirror_dir}/certs/{name}/`. A published tree carries the key, request, OpenSSL config and the signed certificate when there is one under private `{root}/.mmw/tls/` (key 0600; directory 0700; outside the generated web roots); sign it with `mmw certs --ca CA.crt --ca-key CA.key`, then publish again. A bundle never carries a private key: the far side makes its own and signs it with `mmw site certs`. On by default — PyPI and VS Code clients speak only HTTPS, and an unsigned network still serves plain HTTP. The retired `bundle_tls` field is ignored. |
| `nginx` | bool | `true` | Include the official `nginx:latest` Linux amd64 image tar, `nginx/compose.yaml`, setup instructions, and `nginx/mirror.conf` with a server block per mirrored hostname. Config roots always use `/srv/mmw` inside the container; replace the host-side `/path/to/<network>` placeholders in its simple bind mounts. Mounts are read-only; bridge networking maps editable host ports to container ports 80/443. VS Code networks include an internal gallery service. Compose never pulls on the serving host. Signed networks can serve HTTPS. Set `false` to omit nginx artifacts; a VS Code network then has nothing that starts its gallery. The retired `gallery_port` field is ignored. See [Serving it](../README.md#serving-it). |
| `retention` | string | `'90d'` | How long a release that left a provider's keep set stays published (PyPI): `current`, `forever` or a number of days like `30d`. The widest window of the networks selecting a source decides what the pool keeps; widening is not retroactive. |
| `runtime_arches` | list of `x86_64` \| `aarch64` | `['x86_64']` | the far-side machine architectures mmw's shipped runtime is built for — `x86_64`, `aarch64` or both. Each adds an interpreter and a set of wheels (~100 MB) to the bundles that carry it. See [far-side.md](far-side.md#installing-mmw). |
| `runtime_python` | string | `'3.12'` | the Python version shipped in that runtime (a python-build-standalone build). |
| `layers` | table array | `[]` | The `[[networks.layers]]` tables — custom packages this network adds to an upstream repository (below). |
| `carry_keys` | list of string | `[]` | mmw signing keys whose **private** parts ride every bundle, so the far side can re-sign with them (`mmw site packages`). Anyone holding a bundle can then sign as you — opt-in per key. |
| `history` | bool | `false` | `true`: a bundle lists every point synced since the last bundle, so the far side can serve any of them; `false`: each suite's newest point. Either way only files the network was never sent travel. `mmw bundle --history` / `--newest` override it for one bundle. |


Networks have no retention of their own: history is kept per repository
(`[settings] keep_points`, or a source's `keep_points` / `keep_suites`). A
network's retired `keep_points` / `keep_suites` are ignored with one warning
and go the next time the config is saved.

### `[[networks.layers]]`

Custom packages this network adds to an upstream mirror it publishes. The
source stays pure upstream in the pool; only what *this* network serves
changes, so another network publishing the same source is untouched. The debs
themselves live in `{mirror_dir}/layers/{network}/{repo name}/{suite}/{component}/`
— put them there with `mmw packages add … --into REPO --network NAME`, or
Networks → `k`.

```toml
[[networks.layers]]
source  = "http://archive.ubuntu.com/ubuntu"
signing = "resign"
key     = "tools"
```

| Key | Type | Default | Meaning |
|-----|------|---------|---------|
| `source` | string | **required** | The upstream repository's URL, as in `[[sources]]`. One layer per repository. |
| `signing` | `upstream` \| `resign` \| `unsigned` | `'upstream'` | Adding packages changes the index, so upstream's signature cannot survive. `resign` signs every suite this network publishes with an mmw key — clients trust that key for this repository instead of upstream's (`mmw sources-file REPO -n NAME` writes their entry). `unsigned` drops the signatures where the index changed: **unsafe**, clients need `[trusted=yes]`; every publish warns. `upstream` refuses custom packages. |
| `key` | string | none | The mmw signing key, for `resign`. It is published at `/mmw-keys/{label}/{key}.gpg`. |
| `drop_valid_until` | bool | `false` | Remove `Valid-Until` from the rewritten `Release`, so an airgapped copy never expires. A security trade-off: a client can no longer tell a stale mirror from a fresh one. |
| `contents` | bool | `false` | Rewrite `Contents-{arch}` so `apt-file` finds the custom packages. Upstream's Contents files are large, so this can make signing take significantly longer. |


A rewritten `Release` keeps upstream's `Date` and `Valid-Until`; only the
changed index files' hash lines change. A rebuild with unchanged inputs (the
same upstream release, debs and settings) is skipped. A custom deb with the
same version as upstream's but different contents, or older than upstream's,
is a **clash**: `mmw packages add` asks (or `--on-clash keep|drop`), and the
answer is remembered.

### `[[networks.select]]`

Selection is **by dimension, never by mirror name**. A frozen list of names
silently stops publishing a new architecture the moment one appears upstream;
a dimension filter keeps following the repository.

| Key | Type | Default | Meaning |
|-----|------|---------|---------|
| `source` | string | **required** | The repository URI this selection applies to — must match a `[[sources]]` `url`. Normalized before comparison, so a trailing slash or an upper-case host still matches. |
| `dims` | string or list of string | every dimension *all* | Not a key itself: write one list per dimension of that source's provider, as flat keys — apt: `suites`, `components`, `arches`; apt-flat: `arches`; vscode: `kinds`, `platforms`, `qualities`; pypi: `pythons`, `platforms`, `arches`. Empty = everything mirrored for it on that dimension, **and it keeps meaning that** as new suites or architectures appear upstream — the reason selection is by dimension rather than by a frozen list of mirror names. A key that is not a dimension of the source's provider is a load error. A flat repository whose URL names no architecture matches any `arches` filter; a VS Code extensions unit (no quality) matches any `qualities` filter; the PyPI universal unit (pure wheels and sdists) matches every filter. |


## Where things live

| Path | What |
|------|------|
| `{mirror_dir}/.pool/packages/{xx}/{sha256}-{name}` | Every blob — packages *and* index files — stored once |
| `{mirror_dir}/.pool/mmw.db` | SQLite (WAL): what each mirror's index wants, and what the pool holds |
| `{mirror_dir}/keys/{label}/` | Collected GPG keys, `.asc` and `.gpg`, plus `IMPORT.md` |
| `{mirror_dir}/certs/{network}/` | Source TLS key + CSR; portable deployment copies live in private `{root}/.mmw/tls/` |
| `{mirror_dir}/bundles/{network}/` | Bundle ledger: one manifest per bundle ever written |
| `{network.root}/{hostname}/{upstream_path}/` | The published tree — hardlinks into the pool |
| `{network.root}/nginx/` | Generated site configuration |
| `{network.root}/keys/` | The same keys, published for clients |

`mirror_dir` deliberately holds **no browsable mirror tree**. Trees exist only
at publish destinations.

## See also

- [CLI reference](cli.md)
- [Getting started](getting-started.md)
- [Airgapped operation](airgap.md)
