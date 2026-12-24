# CLI reference

Every command and option, generated from the typer app itself.

> **Generated file — do not hand-edit.** Regenerate after any CLI change:
> `uv run python docs/tools/gen_cli_docs.py`
>
> Run any command with `--help` for the same information in the terminal.

## Global options

These come before the command (`mmw --config /etc/mmw verify`):

| Option | What it does |
|--------|--------------|
| `--config DIR`, `-c` | Directory holding `mmw.toml`. Defaults to the working directory. |
| `--version`, `-V` | Print the version and exit. The far side of an airgap has no `git log`, so this is how a bug report identifies a build. |
| `--help` | Show help and exit. |

Without `--config`, commands that need the connected-side configuration
read `mmw.toml` from the **current working
directory** — so a cron entry either passes `--config` or `cd`s first.
Connected-side commands, including dry runs, can convert an older pool
before starting. `mmw site` uses its own settings.

## Exit codes

`mmw` is built to be run from cron, so the exit code is the contract — a
command that quietly did nothing is worse than one that fails.

| Code | Meaning |
|------|---------|
| `0` | Success. For `sync`, every mirror's packages *and* metadata landed. |
| `1` | Something failed: a download or metadata error, a repository that could not be listed, an incomplete mirror, an unwritable destination. |
| `2` | Usage error (bad flag, missing argument) — typer's own. |

`mmw site`, which runs on the far side of an airgap, has its own finer-grained
codes — see [far-side.md](far-side.md#exit-codes).

## Commands

| Command | What it does |
|---------|--------------|
| [`mmw add`](#mmw-add) | Add sources from a sources.list or deb822 .sources file — or the VS Code source |
| [`mmw bundle`](#mmw-bundle) | Transfer recorded points: from each repository's last transfer to its latest recorded points |
| [`mmw certs`](#mmw-certs) | Generate (or refresh) TLS key/CSR material for `certs = true` networks, and sign it with your CA |
| [`mmw dry-run`](#mmw-dry-run) | Show what would be downloaded without fetching anything |
| [`mmw history`](#mmw-history) | Repository history: list the points syncs recorded, compare two, name some or delete some |
| [`mmw init`](#mmw-init) | Setup wizard, or recover mmw.toml from kept bundles |
| [`mmw installer`](#mmw-installer) | Write mmw's installer on its own: `tar -xf mmw-….tar && sh mmw-…/install.sh` on the far side puts mmw on the path, offline |
| [`mmw keep`](#mmw-keep) | Set repository history retention, independently of networks |
| [`mmw manage`](#mmw-manage) | Manage configured mirrors (add, remove) |
| [`mmw merge`](#mmw-merge) | Make one repository of an archive configured under two URLs (http and https, or a renamed host): OLDER's points join NEWER's history, an identical Release kept once, and OLDER leaves the config |
| [`mmw move-database`](#mmw-move-database) | Move the pool database (settings.database) and point mmw.toml at it |
| [`mmw network`](#mmw-network) | The networks mmw publishes and transfers to: list, add, change or remove them |
| [`mmw packages`](#mmw-packages) | Your own .debs: into a folder repository, or into an upstream mirror as one network serves it |
| [`mmw prune`](#mmw-prune) | Remove orphaned pool packages not referenced by any mirror |
| [`mmw publish`](#mmw-publish) | Publish mirrors to network targets |
| [`mmw retry-failed`](#mmw-retry-failed) | Fetch the PyPI and VS Code files the last sync couldn't, without a full sync |
| [`mmw settings`](#mmw-settings) | Show mmw's settings, or change some |
| [`mmw signing-key`](#mmw-signing-key) | The keys mmw signs repositories with |
| [`mmw site`](#mmw-site) | mmw on the far side of the airgap: apply bundles to your mirror's roots, serve any kept version |
| [`mmw source`](#mmw-source) | The repositories mmw.toml mirrors: list, change, remove or check them (mmw add adds) |
| [`mmw sources-file`](#mmw-sources-file) | Print the sources file a client saves in /etc/apt/sources.list.d/ — for a folder repository, or (with --network) an upstream mirror a network adds packages to |
| [`mmw stage`](#mmw-stage) | Lay a bundle out as a directory of hardlinks to the pool — the same members as `mmw bundle`, almost no disk — to tar, rsync or inspect without mmw |
| [`mmw sync`](#mmw-sync) | Sync configured mirrors |
| [`mmw update`](#mmw-update) | Update mmw to the newest release, the way it was installed (uv tool, pipx, pip) |
| [`mmw verify`](#mmw-verify) | Check the pool holds every blob its mirrors' refs want |
| [`mmw wipe`](#mmw-wipe) | Delete the whole pool: every downloaded file and all history |

### `mmw add`

Add sources from a sources.list or deb822 .sources file — or the VS Code source.

Everything is taken from the file — no discovery, no prompts:

  mmw add -f /etc/apt/sources.list.d/ubuntu.sources
  cat ubuntu.sources | mmw add
  mmw add --url https://example.com/repo.list --dry-run
  mmw add -f /etc/apt/sources.list.d --keys-dir /path/to/keyrings
  mmw add vscode --kind extensions --top-n 200 --platform linux-x64
  mmw add pypi --python 3.12 --platform linux-glibc --arch amd64 --all
  mmw add local --folder ./debs --url https://tools.lan/apt

| Option | Default | Description |
|--------|---------|-------------|
| `WHAT` |  | `vscode` or `pypi` to add (or replace) that source, `local` for a folder of .debs; omit for apt files. |
| `--file`, `-f` |  | apt config file(s) or a directory of them ('-' for stdin). Repeatable; joined with blank lines so records never run together. Defaults to stdin. |
| `--url` |  | Fetch the config file from a URL. local: the address clients use, e.g. https://tools.lan/apt. |
| `--label` |  | Override the key-grouping label (default: the host's domain name). |
| `--arch` |  | apt: the architecture to use when the file does not state one (default: leave unset — every architecture upstream serves). pypi: amd64 or arm64 (repeatable; default both). |
| `--keys-dir` |  | Directory of keyrings (searched recursively). A `Signed-By:` path is matched by basename; .gpg and .asc are both accepted. |
| `--dry-run` |  | Print the resulting [[sources]] TOML without writing. |
| `--kind` |  | vscode: extensions, desktop, server (repeatable; default all). |
| `--platform` |  | vscode: target platform, e.g. linux-x64; pypi: linux-glibc, linux-musl, windows, macos (repeatable; default all). |
| `--quality` |  | vscode: stable or insider (repeatable; default both). |
| `--top-n` |  | vscode: the N most-installed extensions. |
| `--id` |  | vscode: an extension id, publisher.name (repeatable). |
| `--ids-file` |  | vscode: a file of extension ids, one per line. |
| `--all` |  | vscode: every extension on the marketplace; pypi: every project, latest + dependencies (both very large). |
| `--prerelease` |  | vscode: allow prerelease versions. |
| `--python` |  | pypi: a Python version, e.g. 3.12 (repeatable; default all). |
| `--glibc` |  | pypi: oldest far-side glibc (default 2.31). |
| `--musl` |  | pypi: oldest far-side musl (default 1.2). |
| `--macos` |  | pypi: oldest far-side macOS (default 11.0). |
| `--sdists` |  | pypi: also mirror every kept release's sdist. |
| `--req` |  | pypi: a requirement to resolve with the others, e.g. 'numpy<2' (repeatable). |
| `--requirements-file` |  | pypi: a requirements.txt-style file, relative to mmw.toml. |
| `--folder` |  | local: the folder of .deb files (relative to mmw.toml). |
| `--structured` |  | local: a dists/{suite}/{component}/ layout instead of flat. |
| `--suite` |  | local: the suite (with --structured; default stable). |
| `--component` |  | local: the component (with --structured; default main). |
| `--key` |  | local: the signing key's name (default: one is generated, named after the repository). apt: a file with the public key of the one repository added. |
| `--key-url` |  | apt: where the one repository added keeps its public key; each sync fetches it and serves it at its own path. |
| `--deb-src`, `--no-deb-src` |  | apt: source packages too, or not (default: as the file says). |
| `--check` |  | pypi: resolve the requirements for each target; vscode: look the ids up. Says what upstream has; writes nothing. |
| `--contents` |  | local: Contents files, so apt-file finds these packages (slower to sync and sign). |

### `mmw bundle`

Transfer recorded points: from each repository's last transfer to its
latest recorded points. Use --since / --until for earlier dates.

| Option | Default | Description |
|--------|---------|-------------|
| `--network`, `-n` |  | Bundle one network by name |
| `--out`, `-o` |  | Write here instead of the network's bundle_dir. '-' streams the tar to stdout (needs -n). |
| `--allow-incomplete` |  | Bundle even if the pool cannot serve everything the indexes promise. The gap is invisible in the bundle and surfaces as a 404 during `apt install` on the far side, so you are told exactly what is missing. |
| `--since` |  | Send what the far side lacks, as it was on DATE (a kept bundle's manifest, else this side's points) |
| `--dry-run` |  | Preview retained point ranges and payload without writing a transfer. |
| `--until` |  | Carry each suite's newest retained point at or before DATE; never requests a far-side rollback. |
| `--bundles` |  | Search kept bundles here too (repeatable) |
| `--repo` |  | Only this repository (URL or name; repeatable). Needs -n. |
| `--installer` |  | Include mmw installer: write mmw-<version>-<arch>.tar beside it, for a far side to install mmw from. |
| `--runtime-wheel` |  | The mmw wheel the installer ships (default: this checkout's own build, or PyPI's for a release). |
| `--history`, `--newest` |  | mmw far side: every point since the last bundle, or each suite's newest (default: the network's `history`). |
| `--whole` |  | Send this part in full whatever --since says — what the far side never had: [REPO:]DIMENSION=VALUE[,VALUE], DIMENSION one of arches, components, suites; e.g. ubuntu:arches=i386 (repeatable). |
| `--full` |  | Carry every file again, sent before or not. |

### `mmw certs`

Generate (or refresh) TLS key/CSR material for `certs = true` networks,
and sign it with your CA.

  mmw certs                                  # key + CSR, and check any signed cert
  mmw certs -n lab --ca ca.crt --ca-key ca.key

| Option | Default | Description |
|--------|---------|-------------|
| `--network`, `-n` |  | Generate certs for a specific network by name |
| `--dry-run` |  | Report what would be generated without writing any key material. |
| `--ca` |  | CA certificate to sign with (PEM). With --ca-key, writes mirror.crt; the next publish/bundle then serves HTTPS. |
| `--ca-key` |  | The CA's private key (PEM). Prompted for its passphrase if encrypted, or set MMW_CA_PASSPHRASE. |
| `--days` | `730` | Validity of the signed certificate. |

### `mmw dry-run`

Show what would be downloaded without fetching anything.

| Option | Default | Description |
|--------|---------|-------------|
| `--repo` |  | Only this repository (repeatable) |

### `mmw history`

Repository history: list the points syncs recorded, compare two, name some or delete some.

`mmw history` lists each repository's points, grouped by suite, newest
first: each one's date, size, and what it is — the latest sync, published at
a root, sent (or not yet sent) to a network, pruned next under `keep_points`,
labelled, or inconsistent (its Release disagrees with an index it keeps; see
`mmw verify --points`). Each repository's heading sums it up — each suite's
newest point, how many are kept, their size together and the keep rule, as
the TUI's Sources pane shows it; with `-n NETWORK` the listing starts with
what that network's far side has and what is newer here, as the Networks pane
shows it. `--json` prints the same rows for scripts. The TUI's
Repository history is the same table, with Publish as of this, Transfer to
this, Changes and Delete acting on the row's point, and Label… under More….

`mmw history label REPO WHEN NAME [--suite S]` names a kept point — each
suite's newest dated WHEN, or one suite's with `--suite` (TUI: Repository
history → More… → Label…). A name is a word such as `golden-q4` (letters,
digits and `. _ + -`), never a date, a version or a digest. A labelled point
is never pruned, whatever `keep_points` says, and deleting it by hand needs
`--yes`. A suite's name is on one point: naming another point the same moves
it there. `--clear` takes the name off. The name travels to the far side with
the next bundle — given or cleared, sent before or not — where
`mmw site serve REPO NAME` serves that point.

`mmw history diff REPO A [B] [--suite S]` lists the packages added (`+`),
upgraded (`~`), downgraded (`↓`) and removed (`−`) from point A to point B,
read from both points' Packages indexes (PyPI and VS Code: from the files
themselves, a VS Code build by its commit); B defaults to the next kept point
after A. A and B are dates or stamps, as for `delete`. Each suite's heading
sums the changes up (`+3 ~37 −1`). The TUI's Changes shows what the row's
point changed since the point before it; `mmw site diff REPO A [B] [--track S]`
does the same on the far side. A transfer's preview says what it brings each
suite ("brings 37 upgrades, 3 new packages") and the far side's apply review
repeats it.

`mmw history --package NAME` shows when each version of a package arrived:
a line per kept point where its version changed (`alpha  1.1  jammy-updates
2026-10-01`), by suite, and `removed` where it left. `--repo`, `-n` and
`--since` narrow it as they narrow the history; `--json` prints the same
lines for scripts. In the TUI, Find (`/`) above Repository history takes a
package name and narrows the table to those points, each with the version it
arrived at; Esc shows every point again. `mmw site history REPO --package
NAME` does the same on the far side.

`mmw history delete REPO WHEN [--suite S] [--before] [--dry-run] [--yes]`
deletes kept points by hand (TUI: Repository history → More… → Delete
points…). WHEN is a date (`2026-11-03`, `3nov`) or a point's stamp;
`--before` takes every kept point dated before it instead. It lists each
point with what it frees, then stubs them: their records stay in the history,
their files go unless another kept point or the latest sync uses them. The
latest sync, a published point, a labelled point, and a point a
`history = true` network has not been sent yet are protected: listed with the reason, and deleted only
with `--yes`. `--dry-run` lists without deleting.

| Option | Default | Description |
|--------|---------|-------------|
| `--network`, `-n` |  | Limit to this network's current selection |
| `--repo` |  | Repository name or URL (repeatable) |
| `--since` |  | Show points on or after DATE |
| `--json` |  | Print the rows as JSON, for scripts |
| `--package` |  | When each version of this package arrived (and left) |

### `mmw history delete`

Delete kept points by hand: their records stay, their files go unless something else keeps them.

| Option | Default | Description |
|--------|---------|-------------|
| `REPO` |  | Repository (URL or name) *(required)* |
| `WHEN` |  | A date (2026-11-03, 3nov) or a point's stamp *(required)* |
| `--suite` |  | Only this suite's points |
| `--before` |  | Every kept point dated before WHEN, not on it |
| `--yes` |  | Don't ask; also delete protected points (the latest sync, published, not yet sent) |
| `--dry-run` |  | List what would go and what it frees |

### `mmw history diff`

List the packages added, removed, upgraded and downgraded between two kept points.

| Option | Default | Description |
|--------|---------|-------------|
| `REPO` |  | Repository (URL or name) *(required)* |
| `A` |  | The older point: a date (2026-11-03, 3nov) or a stamp *(required)* |
| `B` |  | The newer point (default: the next kept point after A) |
| `--suite` |  | Only this suite |

### `mmw history label`

Name a kept point (each suite's newest that day): it is never pruned, and its
name travels to the far side, where `mmw site serve REPO NAME` serves it.

| Option | Default | Description |
|--------|---------|-------------|
| `REPO` |  | Repository (URL or name) *(required)* |
| `WHEN` |  | A date (2026-11-03, 3nov) or a point's stamp *(required)* |
| `NAME` |  | The name, e.g. golden-q4 |
| `--suite` |  | Only this suite's point |
| `--clear` |  | Clear the point's name instead |

### `mmw init`

Setup wizard, or recover mmw.toml from kept bundles.

Without --from-bundle, launches manage if config already exists.
Recovery never overwrites it; --dry-run prints the recovered TOML.
Sources are optional: cancel Add sources, finish Setup, and add them later.

| Option | Default | Description |
|--------|---------|-------------|
| `--mirror-dir` | `mirror` | Mirror storage directory |
| `--max-connections` | `10` | Concurrent download connections |
| `--from-bundle` |  | Recover mmw.toml from a kept bundle (repeatable) |
| `--dry-run` |  | Print recovered TOML without writing (--from-bundle) |
| `--force` |  | Re-initialize even if config exists |
| `--quiet`, `-q` |  | No TUI: write mmw.toml with these settings and no sources (then mmw add, mmw network add) |

### `mmw installer`

Write mmw's installer on its own: `tar -xf mmw-….tar && sh mmw-…/install.sh`
on the far side puts mmw on the path, offline.

| Option | Default | Description |
|--------|---------|-------------|
| `--out`, `-o` | `.` | Directory to write mmw-<version>-<arch>.tar into (default: here) |
| `--network`, `-n` |  | Take the architectures and Python from this network's runtime_arches and runtime_python |
| `--runtime-wheel` |  | The mmw wheel to ship (default: this checkout's own build, or PyPI's for a release). |

### `mmw keep`

Set repository history retention, independently of networks.

| Option | Default | Description |
|--------|---------|-------------|
| `VALUE` |  | Points to keep: a count, all, an age such as 90d, or default (--repo) *(required)* |
| `--repo` |  | Repository name or URL; omitted sets the global default |
| `--suite` |  | Override this suite of --repo |

### `mmw manage`

Manage configured mirrors (add, remove).

| Option | Default | Description |
|--------|---------|-------------|
| `--quiet`, `-q` |  | Print mirror list to stdout, no TUI |
| `--profile` |  | Sample every thread's stack and CPU use; write a report on exit. In-process, so it needs no ptrace/root. Covers the whole session (publish, bundle, sync-from-manage), not just one action. |

### `mmw merge`

Make one repository of an archive configured under two URLs (http and
https, or a renamed host): OLDER's points join NEWER's history, an
identical Release kept once, and OLDER leaves the config.

| Option | Default | Description |
|--------|---------|-------------|
| `OLDER` |  | The repository to fold in: its name, label or URL *(required)* |
| `NEWER` |  | The repository it is: its history goes here *(required)* |
| `--dry-run` |  | Say what would move; change nothing |
| `--yes`, `-y` |  | Merge without asking |

### `mmw move-database`

Move the pool database (settings.database) and point mmw.toml at it.

| Option | Default | Description |
|--------|---------|-------------|
| `PATH` |  | New path for the pool database file, e.g. on a fast disk *(required)* |

### `mmw network`

The networks mmw publishes and transfers to: list, add, change or remove them.

Takes no options.

### `mmw network add`

Add a network: `mmw network add lab --select ubuntu --root /srv/www/lab`.

| Option | Default | Description |
|--------|---------|-------------|
| `NAME` |  | Letters, digits, '.', '_' and '-' *(required)* |
| `--select` |  | Include this repository (name or URL), all of it or part: ubuntu:suites=noble,noble-updates:arches=amd64 (repeatable). 'all': every repository, ones added later too |
| `--root` |  | The directory it is published into ('none': it isn't) |
| `--bundle-dir` |  | Where its bundles and stages are written ('none': nowhere) |
| `--retention` |  | How long releases that left the mirror stay published (PyPI): current, forever or days like 90d |
| `--prune`, `--no-prune` |  | Publish removes files no longer in the mirror |
| `--dist-upgrade`, `--no-dist-upgrade` |  | Serve Ubuntu's release-upgrade files |
| `--history`, `--no-history` |  | Each transfer carries every point since the last, not only the newest |
| `--certs`, `--no-certs` |  | HTTPS for its hostnames |
| `--nginx`, `--no-nginx` |  | Its nginx setup |
| `--runtime-arch` |  | The far side's machines: x86_64, aarch64 (repeatable) |
| `--runtime-python` |  | The Python mmw's installer ships, like 3.12 |
| `--carry-key` |  | A signing key whose PRIVATE part rides every bundle (repeatable; 'none' clears them) |

### `mmw network edit`

Change a network: what you name is replaced, the rest stays.

| Option | Default | Description |
|--------|---------|-------------|
| `NAME` |  | The network *(required)* |
| `--name` |  | Rename it: its certificates and transfer records follow |
| `--select` |  | Include this repository (name or URL), all of it or part: ubuntu:suites=noble,noble-updates:arches=amd64 (repeatable). 'all': every repository, ones added later too |
| `--unselect` |  | Leave this repository out (repeatable) |
| `--root` |  | The directory it is published into ('none': it isn't) |
| `--bundle-dir` |  | Where its bundles and stages are written ('none': nowhere) |
| `--retention` |  | How long releases that left the mirror stay published (PyPI): current, forever or days like 90d |
| `--prune`, `--no-prune` |  | Publish removes files no longer in the mirror |
| `--dist-upgrade`, `--no-dist-upgrade` |  | Serve Ubuntu's release-upgrade files |
| `--history`, `--no-history` |  | Each transfer carries every point since the last, not only the newest |
| `--certs`, `--no-certs` |  | HTTPS for its hostnames |
| `--nginx`, `--no-nginx` |  | Its nginx setup |
| `--runtime-arch` |  | The far side's machines: x86_64, aarch64 (repeatable) |
| `--runtime-python` |  | The Python mmw's installer ships, like 3.12 |
| `--carry-key` |  | A signing key whose PRIVATE part rides every bundle (repeatable; 'none' clears them) |
| `--delete-files` |  | Also delete the published files nothing uses any more |
| `--yes`, `-y` |  | Don't ask |

### `mmw network list`

Every network: where it is published, what it includes, its options.

Takes no options.

### `mmw network remove`

Remove a network, its transfer records and its custom packages. Repository history stays.

| Option | Default | Description |
|--------|---------|-------------|
| `NAME` |  | The network *(required)* |
| `--delete-files` |  | Also delete the published files nothing uses any more |
| `--yes`, `-y` |  | Don't ask |

### `mmw packages`

Your own .debs: into a folder repository, or into an upstream mirror as one network serves it.

Takes no options.

### `mmw packages add`

Add .debs to a repository.

| Option | Default | Description |
|--------|---------|-------------|
| `PATHS` |  | .deb files or folders of them *(required)* |
| `--into` |  | The repository: a folder repository or an upstream mirror *(required)* |
| `--network`, `-n` |  | Upstream mirrors: the network that serves them |
| `--suite` |  | Upstream: the suite (default: the first it publishes) |
| `--component` |  | Upstream: the component (default main) |
| `--resign` |  | Upstream: re-sign it with this mmw key (clients trust that key instead) |
| `--unsigned` |  | Upstream: serve it unsigned — unsafe, clients need [trusted=yes] |
| `--on-clash` |  | keep or drop a deb that clashes with upstream's (default: ask on a terminal, else keep) |

### `mmw packages list`

Every custom .deb, by repository.

| Option | Default | Description |
|--------|---------|-------------|
| `--network`, `-n` |  | Only this network's |

### `mmw packages remove`

Remove a custom .deb (the next sync or publish drops it from the index).

| Option | Default | Description |
|--------|---------|-------------|
| `FILENAME` |  | The .deb's file name *(required)* |
| `--into` |  | The repository it is in *(required)* |
| `--network`, `-n` |  | Upstream mirrors: the network |

### `mmw packages signing`

How a network serves an upstream mirror it adds packages to.

| Option | Default | Description |
|--------|---------|-------------|
| `INTO` |  | The upstream mirror *(required)* |
| `--network`, `-n` |  |  *(required)* |
| `--resign` |  | Re-sign with this mmw key |
| `--unsigned` |  | Serve unsigned (unsafe: clients need trusted=yes) |
| `--upstream` |  | Keep upstream's signature (no custom packages) |
| `--contents`, `--no-contents` |  | Keep Contents files right for apt-file (can make signing much slower) |
| `--drop-valid-until`, `--keep-valid-until` |  | Re-signing: drop Valid-Until, so an airgapped copy never expires (a client can no longer tell it is stale) |

### `mmw prune`

Remove orphaned pool packages not referenced by any mirror.

| Option | Default | Description |
|--------|---------|-------------|
| `--dry-run` |  | Report what would be removed without deleting anything |
| `--yes`, `-y` |  | Skip the confirmation prompt (implied when not a TTY) |
| `--costs` |  | Preview what each keep_points choice would free, per repository (implies --dry-run; reads the pool once per choice) |

### `mmw publish`

Publish mirrors to network targets. Without --quiet opens the TUI, at -n's network
(--as-of / --root / --recheck / --allow-incomplete always run headless).

| Option | Default | Description |
|--------|---------|-------------|
| `--quiet`, `-q` |  | Headless publish — no TUI |
| `--network`, `-n` |  | Publish a specific network by name |
| `--dry-run` |  | Show what would be linked without writing |
| `--allow-incomplete` |  | Publish even if the pool cannot serve everything the indexes promise (you are still told what is missing). |
| `--root` |  | Publish into this directory instead of the network's root. Its nginx config points there with the same hostnames, so serve it on its own address. Needs -n. |
| `--recheck` |  | Ignore the record of the last publish and recheck every published file. |
| `--as-of` |  | Publish the network as it was recorded on this date (2026-11-03, 3nov, or a stamp): each repository as its last sync then had it. Needs -n. |

### `mmw retry-failed`

Fetch the PyPI and VS Code files the last sync couldn't, without a full sync.

Runs headless. Reads neither the index nor the marketplace again: it goes by
what the last sync wanted. Once nothing is missing, the result is recorded, so
publish and bundle ship it.

| Option | Default | Description |
|--------|---------|-------------|
| `--network`, `-n` |  | Limit recovery to this network |
| `--dry-run` |  | Count missing files without downloading |
| `--repo` |  | Only this repository (repeatable) |

### `mmw settings`

Show mmw's settings, or change some. The database moves with mmw move-database,
history with mmw keep.

| Option | Default | Description |
|--------|---------|-------------|
| `--mirror-dir` |  | The pool directory. Moves nothing: move it yourself |
| `--max-connections` |  | Parallel downloads |
| `--disk-write-threads` |  | Hardlinks and deletes in flight per job |
| `--disk-read-threads` |  | Stats and small reads in flight per job |
| `--disk-readahead` |  | Files opened ahead of a bundle or hash stream (0: off) |
| `--update-check`, `--no-update-check` |  | Look for a newer mmw at each start |
| `--theme` |  | The TUI's colours |

### `mmw signing-key`

The keys mmw signs repositories with.

Takes no options.

### `mmw signing-key export`

Print a key, armoured: the public half unless --private.

| Option | Default | Description |
|--------|---------|-------------|
| `NAME` |  |  *(required)* |
| `--private` |  | The private key (anyone holding it can sign as you) |

### `mmw signing-key generate`

Make a new signing key (ed25519, no expiry).

| Option | Default | Description |
|--------|---------|-------------|
| `NAME` |  | A short name, e.g. tools *(required)* |

### `mmw signing-key import`

Import an armoured private key to sign with.

| Option | Default | Description |
|--------|---------|-------------|
| `NAME` |  | The name mmw will know it by *(required)* |
| `--file`, `-f` |  | An armoured private key ('-' or omitted: stdin) |

### `mmw signing-key list`

The signing keys, and which repositories each signs.

Takes no options.

### `mmw signing-key remove`

Delete a key no repository signs with.

| Option | Default | Description |
|--------|---------|-------------|
| `NAME` |  |  *(required)* |

### `mmw site`

mmw on the far side of the airgap: apply bundles to your mirror's roots, serve any kept version.

Takes no options.

### `mmw site adopt`

Take over APT trees mmw didn't make: each found, checked against its
Release and indexes, and linked into the store as a point of its suite —
the newest served. The trees themselves are never changed. A folder on
another machine, or a root over ssh, is adopted there: mmw runs on that
host, over ssh.

| Option | Default | Description |
|--------|---------|-------------|
| `PATH` |  | A folder holding APT trees mmw didn't make (on another machine: [user@]host:/path) *(required)* |
| `--root` |  | A root of the mirror to adopt into |
| `--repo` |  | Adopt into this repository (label or key) |
| `--as` |  | HOST/PATH a new repository is served at (deb.debian.org/debian) |
| `--key` |  | Upstream's public key, to check signatures with (default: the keys this mirror serves) |
| `--unverified` |  | Ignored: adopting without a key always marks 'signature not checked' |
| `--dry-run` |  | Find and check; adopt nothing |
| `--yes` |  | Don't ask |
| `--break-lock` |  | Clear a lock a dead run left behind |

### `mmw site adopted`

The trees adopted from, each with what removing it frees; --remove one
once you're satisfied (what was adopted stays served).

| Option | Default | Description |
|--------|---------|-------------|
| `--root` |  | Any root of the mirror — a folder or [user@]host:/path (default: the one this machine has opened) |
| `--remove` |  | Delete this adopted tree (HOST:/PATH as listed, for one over ssh) |
| `--yes` |  | Don't ask |

### `mmw site apply`

Apply a bundle: each hostname goes to its root, everything is checked
before anything served changes, and held repositories keep serving what
they serve. The first apply makes the roots it names. Another network's
bundle merges its repositories' history; its network files stay out.
Ctrl-C stops before the next hostname, holding the rest (as the TUI's
Stop); Ctrl-C again stops at once.

| Option | Default | Description |
|--------|---------|-------------|
| `SRC` |  | A bundle .tar, a stage directory, or - for stdin *(required)* |
| `--root` |  | HOST=PATH: put a new hostname in the root at PATH ('*'=PATH: every new hostname). Known hostnames go where they are. |
| `--forward` |  | Also move this held repository forward |
| `--forward-all` |  | Move every held repository forward |
| `--dry-run` |  | Check it; change nothing |
| `--yes` |  | Apply even into a root that held a mirror and is empty now (else it asks: it may be an unmounted share), or over a mirror mmw didn't make, replacing its files |
| `--deploy` |  | Another network's bundle: also deploy this repository (its label), which this mirror doesn't hold yet |
| `--hold` |  | Store this repository's new points and hold it at what it serves (repeatable) |
| `--break-lock` |  | Clear a lock a dead run left behind |

### `mmw site bundle`

Send this mirror's repository history to another network: the points it
hasn't sent there before (or --since a day, or --all). The other side
applies it with `mmw site apply`; its own network files never change.

| Option | Default | Description |
|--------|---------|-------------|
| `--to` |  | The network it is for (a name you choose; what went there before is remembered under it) *(required)* |
| `--out` |  | The bundle to write (.tar), or - for stdout *(required)* |
| `--repo` |  | Only this repository (repeatable) |
| `--since` |  | Points dated after this day, sent before or not |
| `--all` |  | Every point again (the other side's store keeps one copy) |
| `--dry-run` |  | Say what it would send; write nothing |
| `--root` |  | Any root of the mirror — a folder or [user@]host:/path (default: the one this machine has opened) |
| `--break-lock` |  | Clear a lock a dead run left behind |
| `--yes` |  | Don't ask |

### `mmw site ca`

The certificate authority (its location is kept on this machine).

Takes no options.

### `mmw site ca load`

Use an existing CA. mmw records where it is — nothing more.

| Option | Default | Description |
|--------|---------|-------------|
| `--cert` |  | The CA certificate (PEM) *(required)* |
| `--key` |  | Its private key (PEM); never copied *(required)* |

### `mmw site ca make`

Make a new CA (never over an existing one) and use it.

| Option | Default | Description |
|--------|---------|-------------|
| `--out` |  | Directory for ca.crt and ca.key *(required)* |
| `--name` | `mmw mirror CA` | The CA's name |
| `--encrypt` |  | Protect ca.key with a passphrase |

### `mmw site ca show`

The CA: name, expiry, where it is.

Takes no options.

### `mmw site certs`

Sign every root's certificate with the CA and turn HTTPS on.

| Option | Default | Description |
|--------|---------|-------------|
| `--root` |  | Any root of the mirror — a folder or [user@]host:/path (default: the one this machine has opened) |
| `--days` | `730` | Validity of each certificate |
| `--force` |  | Re-sign even a certificate that is fine |
| `--out` |  | Also collect each root's NETWORK-ROOT.crt and .key, and ca.crt, here — for Nginx Proxy Manager |

### `mmw site check-signatures`

Check the signatures of points adopted without a key; each that
verifies stops saying 'signature not checked'. A root over ssh is
checked on its host. Exit 1 when one doesn't verify or can't be checked.

| Option | Default | Description |
|--------|---------|-------------|
| `--root` |  | Any root of the mirror — a folder or [user@]host:/path (default: the one this machine has opened) |
| `--key` |  | Upstream's public key (default: the keys this mirror serves) |
| `--break-lock` |  | Clear a lock a dead run left behind |

### `mmw site clean`

Clean up: delete the points past each suite's setting — never one served,
pinned or served before — saying what each frees. Their records stay.

| Option | Default | Description |
|--------|---------|-------------|
| `--root` |  | Any root of the mirror — a folder or [user@]host:/path (default: the one this machine has opened) |
| `--dry-run` |  | Say what would go; delete nothing |
| `--yes` |  | Don't ask |

### `mmw site combine`

Serve what several networks send of one repository together, and keep
it so with every bundle. An APT suite: each architecture and component
from the newest day that has it, re-signed with a site key — said first,
since clients then need that key. PyPI and VS Code: every package any
network sent.

| Option | Default | Description |
|--------|---------|-------------|
| `REPO` |  | Repository (URL or name) |
| `WHENS` |  | The points to start from: their dates (an APT suite: two or more; default: each network's newest) |
| `--track` |  | APT: the suite |
| `--key` |  | APT: the site signing key to re-sign with (mmw site signing-key) |
| `--arch` | `[]` | APT: an architecture to keep (repeatable; default: those the points have) |
| `--component` | `[]` | APT: a component to keep (repeatable) |
| `--block` | `[]` | PyPI, VS Code: leave this project or extension out, also when a bundle brings it (repeatable) |
| `--unblock` | `[]` | Let a blocked one in again (repeatable) |
| `--again` |  | Bring it up to date now, as every apply does |
| `--stop` |  | No longer: the newest point is served again |
| `--list` |  | What is kept combined, from which days, and how far each part is behind |
| `--yes` |  | Don't ask |
| `--root` |  | Any root of the mirror — a folder or [user@]host:/path (default: the one this machine has opened) |

### `mmw site delete`

Delete a kept point (its record stays). The one served only with
--yes, after a warning; never one pinned or served just before.

| Option | Default | Description |
|--------|---------|-------------|
| `REPO` |  | Repository (URL or name) *(required)* |
| `VERSION` |  | A date (2026-11-03, 3nov), a label, or a point's digest (6+ hex) — see mmw site history *(required)* |
| `--track` |  | Only this suite (bookworm, bookworm-updates, …) |
| `--root` |  | Any root of the mirror — a folder or [user@]host:/path (default: the one this machine has opened) |
| `--yes` |  | Don't ask |
| `--break-lock` |  | Clear a lock a dead run left behind |

### `mmw site diff`

List the packages added, removed, upgraded and downgraded between two kept points.

| Option | Default | Description |
|--------|---------|-------------|
| `REPO` |  | Repository (URL or name) *(required)* |
| `A` |  | The older point: a date, a label or its digest *(required)* |
| `B` |  | The newer point (default: the next kept point after A) |
| `--track` |  | Only this suite |
| `--root` |  | Any root of the mirror — a folder or [user@]host:/path (default: the one this machine has opened) |

### `mmw site forward`

Serve the newest version kept here and clear the hold.

| Option | Default | Description |
|--------|---------|-------------|
| `REPO` |  | Repository (URL or name) |
| `--all` |  | Every held repository |
| `--root` |  | Any root of the mirror — a folder or [user@]host:/path (default: the one this machine has opened) |
| `--break-lock` |  | Clear a lock a dead run left behind |

### `mmw site history`

A repository's kept versions, with what each takes and would free.

| Option | Default | Description |
|--------|---------|-------------|
| `REPO` |  | Repository (URL or name) *(required)* |
| `--root` |  | Any root of the mirror — a folder or [user@]host:/path (default: the one this machine has opened) |
| `--package` |  | When each version of this package arrived (and left) |

### `mmw site hold`

Keep a repository where it is; bundles store its new versions unserved.

| Option | Default | Description |
|--------|---------|-------------|
| `REPO` |  | Repository (URL or name) *(required)* |
| `--root` |  | Any root of the mirror — a folder or [user@]host:/path (default: the one this machine has opened) |
| `--break-lock` |  | Clear a lock a dead run left behind |

### `mmw site keep`

One suite's own history setting.

| Option | Default | Description |
|--------|---------|-------------|
| `REPO` |  | Repository (URL or name) *(required)* |
| `--track` |  | The suite *(required)* |
| `VALUE` |  | N, all, an age like 90d, or default (the site's) *(required)* |
| `--root` |  | Any root of the mirror — a folder or [user@]host:/path (default: the one this machine has opened) |

### `mmw site label`

Name a kept point: Clean up keeps it whatever the retention, and
`mmw site serve REPO NAME` serves it. Names given on the connected side
arrive with bundles and win.

| Option | Default | Description |
|--------|---------|-------------|
| `REPO` |  | Repository (URL or name) *(required)* |
| `VERSION` |  | A date (2026-11-03, 3nov), a label, or a point's digest (6+ hex) — see mmw site history *(required)* |
| `NAME` |  | The name, e.g. golden-q4 |
| `--clear` |  | Clear the point's name instead |
| `--track` |  | Only this suite (bookworm, bookworm-updates, …) |
| `--root` |  | Any root of the mirror — a folder or [user@]host:/path (default: the one this machine has opened) |
| `--break-lock` |  | Clear a lock a dead run left behind |

### `mmw site lag`

One suite's own lag: it serves its newest point at least that old.

| Option | Default | Description |
|--------|---------|-------------|
| `REPO` |  | Repository (URL or name) *(required)* |
| `--track` |  | The suite *(required)* |
| `VALUE` |  | An age like 7d, none, or default (the site's) *(required)* |
| `--root` |  | Any root of the mirror — a folder or [user@]host:/path (default: the one this machine has opened) |

### `mmw site local`

Another mmw instance this site serves — its folder repositories — read, never written to.

Takes no options.

### `mmw site local add`

Serve another mmw instance's network here (kept current there by hand, cron or CI).

| Option | Default | Description |
|--------|---------|-------------|
| `PATH` |  | The instance's directory (its mmw.toml) *(required)* |
| `--network`, `-n` |  | Its network to serve *(required)* |
| `--root` |  | Any root of the mirror — a folder or [user@]host:/path (default: the one this machine has opened) |

### `mmw site local list`

The local instances this site serves.

| Option | Default | Description |
|--------|---------|-------------|
| `--root` |  | Any root of the mirror — a folder or [user@]host:/path (default: the one this machine has opened) |

### `mmw site local remove`

Stop bringing a local instance in (what it brought stays served).

| Option | Default | Description |
|--------|---------|-------------|
| `NETWORK` |  |  *(required)* |
| `--root` |  | Any root of the mirror — a folder or [user@]host:/path (default: the one this machine has opened) |

### `mmw site local update`

Bring every local instance in: unchanged repositories store nothing new.

| Option | Default | Description |
|--------|---------|-------------|
| `--root` |  | Any root of the mirror — a folder or [user@]host:/path (default: the one this machine has opened) |

### `mmw site manage`

The far-side TUI: repositories, their history, applying bundles.

| Option | Default | Description |
|--------|---------|-------------|
| `--root` |  | Any root of the mirror — a folder or [user@]host:/path (default: the one this machine has opened) |

### `mmw site merge`

Make one repository of an archive held here under two URLs (http and
https, or a renamed host): OLDER's points join NEWER's history, NEWER
serves, and OLDER's paths stop being served. Run again, it finishes one
that was interrupted.

| Option | Default | Description |
|--------|---------|-------------|
| `OLDER` |  | The repository to fold in: its label or key *(required)* |
| `NEWER` |  | The repository it is: its history goes here *(required)* |
| `--dry-run` |  | Say what would move; change nothing |
| `--abandon` |  | Give up an unfinished merge: NEWER keeps the points already carried, OLDER keeps its own; run the merge again later |
| `--yes` |  | Don't ask |
| `--root` |  | Any root of the mirror — a folder or [user@]host:/path (default: the one this machine has opened) |

### `mmw site move`

Move a repository, every kept version, to another root of the mirror.

| Option | Default | Description |
|--------|---------|-------------|
| `REPO` |  | Repository (URL or name) *(required)* |
| `TO_ROOT` |  | The root to move it to (its name) *(required)* |
| `--root` |  | Any root of the mirror — a folder or [user@]host:/path (default: the one this machine has opened) |
| `--yes` |  | Don't ask |
| `--break-lock` |  | Clear a lock a dead run left behind |

### `mmw site open`

Remember a root on this machine, so commands and the TUI find its mirror.

| Option | Default | Description |
|--------|---------|-------------|
| `PATH` |  | A root of a mirror: a folder, or [user@]host:/path over ssh *(required)* |
| `--install` |  | Push this mmw installer (mmw-<version>-<arch>.tar) to the ssh host first, over the same key-based ssh |
| `--new` |  | PATH is an empty folder: make it another root of the mirror this machine has opened |
| `--root` |  | With --new: any root of the mirror it joins (default: the one this machine has opened) |

### `mmw site packages`

Local .debs, wheels and sdists this site adds to a repository it serves.

Takes no options.

### `mmw site packages add`

Add local .debs to a repository this site serves, or wheels and sdists (a wheelhouse) to its
PyPI mirror; it is served again with them, through every bundle after. With no mirror on this
machine, a wheelhouse makes one at --root PATH, an empty folder.

| Option | Default | Description |
|--------|---------|-------------|
| `PATHS` |  | .deb files, wheels or sdists, or folders of them (searched all the way down) *(required)* |
| `--repo` |  | Repository (URL or name); wheels and sdists alone go to PyPI, which is created when there is none |
| `--suite` |  | Default: the first it has |
| `--component` |  | Default main |
| `--resign` |  | Re-sign with this site key |
| `--unsigned` |  | Serve unsigned — unsafe, clients need trusted=yes |
| `--on-clash` |  | keep or drop a deb that clashes with upstream's |
| `--root` |  | Any root of the mirror — a folder or [user@]host:/path (default: the one this machine has opened) |
| `--yes` |  | Make a new mirror even where one was and is empty now (it may be an unmounted share) |

### `mmw site packages list`

Every local .deb, wheel and sdist, by repository.

| Option | Default | Description |
|--------|---------|-------------|
| `--root` |  | Any root of the mirror — a folder or [user@]host:/path (default: the one this machine has opened) |

### `mmw site packages remove`

Remove a local .deb, wheel or sdist; the repository is served again without it.

| Option | Default | Description |
|--------|---------|-------------|
| `FILENAME` |  |  *(required)* |
| `--repo` |  |  *(required)* |
| `--root` |  | Any root of the mirror — a folder or [user@]host:/path (default: the one this machine has opened) |

### `mmw site packages signing`

How this site serves a repository it adds local packages to.

| Option | Default | Description |
|--------|---------|-------------|
| `REPO` |  | Repository (URL or name) *(required)* |
| `--resign` |  |  |
| `--unsigned` |  |  |
| `--upstream` |  |  |
| `--contents`, `--no-contents` |  | Keep Contents right for apt-file (can make signing much slower) |
| `--drop-valid-until`, `--keep-valid-until` |  |  |
| `--root` |  | Any root of the mirror — a folder or [user@]host:/path (default: the one this machine has opened) |

### `mmw site roots`

The mirror's roots: where each is, its hostnames, its nginx setup and
HTTPS (signed by which CA and until when, expiring, expired, or off), or MISSING.

| Option | Default | Description |
|--------|---------|-------------|
| `--root` |  | Any root of the mirror — a folder or [user@]host:/path (default: the one this machine has opened) |

### `mmw site serve`

Serve a repository as it was on a date (each suite's newest then), or
one point — relinking, never copying. It stays pinned there until
`mmw site forward`.

| Option | Default | Description |
|--------|---------|-------------|
| `REPO` |  | Repository (URL or name) *(required)* |
| `VERSION` |  | A date (2026-11-03, 3nov), a label, or a point's digest (6+ hex) — see mmw site history *(required)* |
| `--track` |  | Only this suite (bookworm, bookworm-updates, …) |
| `--root` |  | Any root of the mirror — a folder or [user@]host:/path (default: the one this machine has opened) |
| `--yes` |  | Don't ask |
| `--break-lock` |  | Clear a lock a dead run left behind |

### `mmw site serve-bundle`

Serve every repository as it was once a bundle was applied — each at its
newest version from then; repositories that came later stay as they are.

| Option | Default | Description |
|--------|---------|-------------|
| `WHEN` |  | The bundle: its date (28oct, 2026-10-28), stamp or label *(required)* |
| `--root` |  | Any root of the mirror — a folder or [user@]host:/path (default: the one this machine has opened) |
| `--yes` |  | Don't ask |
| `--break-lock` |  | Clear a lock a dead run left behind |

### `mmw site settings`

Show or change what the mirror keeps and how far behind it serves (in
every root here); --costs says what each choice would free.

| Option | Default | Description |
|--------|---------|-------------|
| `--root` |  | Any root of the mirror — a folder or [user@]host:/path (default: the one this machine has opened) |
| `--keep` |  | History per suite: N points, all, or an age like 90d (Clean up applies it) |
| `--keep-all` |  | Keep every point |
| `--auto-clean`, `--no-auto-clean` |  | Clean up after each apply, by the setting |
| `--dated`, `--no-dated` |  | Every held point at HOST/PATH/@YYYY-MM-DD/ |
| `--costs` |  | Also say what each setting would free (reads every point's file list) |
| `--lag` |  | Serve each suite's newest point at least this old (7d), or none |

### `mmw site signing-key`

The far side's signing keys: site layers re-sign with them.

Takes no options.

### `mmw site signing-key export`

Print a key, armoured: the public half unless --private.

| Option | Default | Description |
|--------|---------|-------------|
| `NAME` |  |  *(required)* |
| `--private` |  |  |
| `--root` |  | Any root of the mirror — a folder or [user@]host:/path (default: the one this machine has opened) |

### `mmw site signing-key generate`

Make a signing key on this side.

| Option | Default | Description |
|--------|---------|-------------|
| `NAME` |  |  *(required)* |
| `--root` |  | Any root of the mirror — a folder or [user@]host:/path (default: the one this machine has opened) |

### `mmw site signing-key import`

Import an armoured private key to sign with.

| Option | Default | Description |
|--------|---------|-------------|
| `NAME` |  |  *(required)* |
| `--file`, `-f` |  | Armoured private key ('-': stdin) |
| `--root` |  | Any root of the mirror — a folder or [user@]host:/path (default: the one this machine has opened) |

### `mmw site signing-key list`

This side's signing keys (carried ones included).

| Option | Default | Description |
|--------|---------|-------------|
| `--root` |  | Any root of the mirror — a folder or [user@]host:/path (default: the one this machine has opened) |

### `mmw site signing-key remove`

Delete a key no site layer signs with.

| Option | Default | Description |
|--------|---------|-------------|
| `NAME` |  |  *(required)* |
| `--root` |  | Any root of the mirror — a folder or [user@]host:/path (default: the one this machine has opened) |

### `mmw site sources-file`

The sources file clients use for a repository with local packages.

| Option | Default | Description |
|--------|---------|-------------|
| `REPO` |  | Repository (URL or name) *(required)* |
| `--format` | `deb822` | deb822 or list |
| `--root` |  | Any root of the mirror — a folder or [user@]host:/path (default: the one this machine has opened) |

### `mmw site space`

What each kept version takes, and what deleting it would free.

| Option | Default | Description |
|--------|---------|-------------|
| `--root` |  | Any root of the mirror — a folder or [user@]host:/path (default: the one this machine has opened) |

### `mmw site status`

Every repository: the version it serves, the newest here, held or current.

| Option | Default | Description |
|--------|---------|-------------|
| `--root` |  | Any root of the mirror — a folder or [user@]host:/path (default: the one this machine has opened) |

### `mmw site tidy`

Clear moved repositories' old copies — once nginx has been recreated.

| Option | Default | Description |
|--------|---------|-------------|
| `--root` |  | Any root of the mirror — a folder or [user@]host:/path (default: the one this machine has opened) |
| `--yes` |  | Don't ask |
| `--break-lock` |  | Clear a lock a dead run left behind |

### `mmw site update`

Update mmw — here and on every ssh root of the mirror, or none — from
the installer next to a bundle (mmw site apply offers the same).

| Option | Default | Description |
|--------|---------|-------------|
| `SRC` |  | A bundle (.tar or stage folder) the new mmw came with, or its installer (mmw-VERSION-ARCH.tar) *(required)* |
| `--root` |  | Any root of the mirror — a folder or [user@]host:/path (default: the one this machine has opened) |
| `--yes` |  | Don't ask |

### `mmw site verify`

Hash every served file against what the mirror says it serves.

| Option | Default | Description |
|--------|---------|-------------|
| `--root` |  | Any root of the mirror — a folder or [user@]host:/path (default: the one this machine has opened) |
| `--points` |  | Check every kept point's APT consistency |
| `--repair` |  | Put wrong or missing files back |
| `--break-lock` |  | Clear a lock a dead run left behind |

### `mmw source`

The repositories mmw.toml mirrors: list, change, remove or check them (mmw add adds).

Takes no options.

### `mmw source check`

What upstream has for it: an APT repository's suites, components and architectures, whether a
PyPI list resolves for each target, whether each VS Code extension id exists. Saves nothing.

| Option | Default | Description |
|--------|---------|-------------|
| `REF` |  | The repository: its name or URL *(required)* |

### `mmw source edit`

Change a repository: what you name is replaced, the rest stays. This is how
a selection is narrowed (mmw add only ever widens one).

  mmw source edit ubuntu --suite noble --suite noble-updates --arch amd64
  mmw source edit vscode --top-n 300

How many points it keeps: mmw keep.

| Option | Default | Description |
|--------|---------|-------------|
| `REF` |  | The repository: its name or URL *(required)* |
| `--name` |  | Rename it |
| `--url` |  | apt, folder: its address. Another address is another repository |
| `--label` |  | Its key group: keys/LABEL/ |
| `--type` |  | apt: apt (a dists/ tree) or apt-flat |
| `--suite` |  | apt: mirror these suites, 'all' for every one (repeatable). folder: its suite |
| `--component` |  | apt: these components, 'all' for every one. folder: its component |
| `--arch` |  | apt, pypi: these architectures, 'all' for every one |
| `--suite-components` |  | apt: this suite's own components (repeatable; 'none' clears them) |
| `--deb-src`, `--no-deb-src` |  | apt: source packages too |
| `--dist-upgrade`, `--no-dist-upgrade` |  | apt: Ubuntu's upgrade files too |
| `--key` |  | apt: a file with its public key. folder: the signing key's name |
| `--key-url` |  | apt: where its public key is, fetched at each sync ('none' clears it) |
| `--no-key` |  | apt: forget its key |
| `--extra-file` |  | apt: also mirror this file at its own path (repeatable; 'none' clears them) |
| `--kind` |  | vscode: extensions, desktop, server, or 'all' for every one |
| `--platform` |  | vscode, pypi: these platforms, 'all' for every one |
| `--quality` |  | vscode: stable, insider, 'all' for every one |
| `--top-n` |  | vscode: the N most-installed extensions, or none |
| `--id` |  | vscode: these extension ids instead ('none' clears them) |
| `--ids-file` |  | vscode: the ids in this file, one per line, instead |
| `--all`, `--no-all` |  | vscode: every extension; pypi: every project |
| `--prerelease`, `--no-prerelease` |  | vscode: prereleases too |
| `--python` |  | pypi: these Pythons, 'all' for every one |
| `--glibc` |  | pypi: oldest far-side glibc |
| `--musl` |  | pypi: oldest far-side musl |
| `--macos` |  | pypi: oldest far-side macOS |
| `--sdists`, `--no-sdists` |  | pypi: every kept release's sdist too |
| `--req` |  | pypi: these requirements instead ('none' clears them) |
| `--requirements-file` |  | pypi: a requirements file, or none |
| `--folder` |  | folder: where its .debs are |
| `--structured`, `--flat` |  | folder: a dists/ layout |
| `--contents`, `--no-contents` |  | folder: Contents files for apt-file |

### `mmw source list`

Every configured repository and what it mirrors.

Takes no options.

### `mmw source remove`

Take repositories out of mmw.toml. Downloaded files are kept (mmw prune deletes them).

| Option | Default | Description |
|--------|---------|-------------|
| `REFS` |  | The repositories: names or URLs *(required)* |
| `--yes`, `-y` |  | Don't ask |

### `mmw sources-file`

Print the sources file a client saves in /etc/apt/sources.list.d/ — for a folder
repository, or (with --network) an upstream mirror a network adds packages to.

| Option | Default | Description |
|--------|---------|-------------|
| `NAME` |  | The repository's name *(required)* |
| `--format` | `deb822` | deb822 (Ubuntu 24.04+, Debian 12+) or list (one line: jammy, Debian 11) |
| `--network`, `-n` |  | An upstream mirror with custom packages: as this network serves it |

### `mmw stage`

Lay a bundle out as a directory of hardlinks to the pool — the same
members as `mmw bundle`, almost no disk — to tar, rsync or inspect without
mmw.

| Option | Default | Description |
|--------|---------|-------------|
| `--network`, `-n` |  | The network to stage *(required)* |
| `--out`, `-o` |  | Directory to stage into instead of the network's bundle_dir |
| `--allow-incomplete` |  | Stage even if the pool cannot serve everything the indexes promise. |
| `--since` |  | Send what the far side lacks as of DATE, from a kept manifest or retained points |
| `--dry-run` |  | Preview retained point ranges and payload without writing a transfer. |
| `--until` |  | Carry each suite's newest retained point at or before DATE; never requests a far-side rollback. |
| `--bundles` |  | Search kept bundles here too (repeatable) |
| `--repo` |  | Only this repository (URL or name; repeatable). |
| `--installer` |  | Include mmw installer: write mmw-<version>-<arch>.tar beside it, for a far side to install mmw from. |
| `--runtime-wheel` |  | The mmw wheel the installer ships (default: this checkout's own build, or PyPI's for a release). |
| `--history`, `--newest` |  | mmw far side: every point since the last bundle, or each suite's newest (default: the network's `history`). |
| `--whole` |  | Send this part in full whatever --since says — what the far side never had: [REPO:]DIMENSION=VALUE[,VALUE], DIMENSION one of arches, components, suites; e.g. ubuntu:arches=i386 (repeatable). |
| `--full` |  | Carry every file again, sent before or not. |

### `mmw sync`

Sync configured mirrors. Use --quiet for cron jobs.

--as-of / --from-url record a Debian or Ubuntu repository's past state
as points, from its snapshot archive; what the network is on now is
untouched.

| Option | Default | Description |
|--------|---------|-------------|
| `--quiet`, `-q` |  | No TUI — plain output for cron/headless use |
| `--dry-run` |  | Show what would be downloaded without fetching |
| `--profile` |  | Sample every thread's stack and CPU use; write a report on exit. In-process, so it needs no ptrace/root. |
| `--as-of` |  | Add a past point: --repo's state on DATE, from its snapshot archive |
| `--from-url` |  | Add a past point from a snapshot.debian.org / snapshot.ubuntu.com URL |
| `--repo` |  | Only this repository (name or URL), or one of its mirrors as `mmw manage --quiet` lists them; repeatable. With --as-of / --from-url: the repository the past point is for |

### `mmw update`

Update mmw to the newest release, the way it was installed (uv tool, pipx, pip).

| Option | Default | Description |
|--------|---------|-------------|
| `--yes` |  | Don't ask |

### `mmw verify`

Check the pool holds every blob its mirrors' refs want.

An older pool is converted before verification, even without `--repair`.

Results include phase timings. VS Code verification separates bulk pool lookup,
metadata reads, and asset checks; all providers report reference checks and,
when requested, physical blob checks. Sync separately reports package pool
lookup and classification, metadata lookup, verification and writes, and its
final pool reference commit. These sync stages are independent of the
pre-publish completeness verifier.

The final sync reference commit retains unchanged rows and writes only added,
removed, or changed references. It still reads the mirror's reference set and
waits for queued blob writes and other writer work. Sync finishes only after
the transaction commits, so publish and bundle see a complete old or new state.
First syncs and full replacements still require substantial database writes.

| Option | Default | Description |
|--------|---------|-------------|
| `--points` |  | Check every kept point’s APT consistency |
| `--network`, `-n` |  | Verify only this network's mirrors |
| `--stat` |  | Also stat every blob (slow: one stat per file) |
| `--hash` |  | Also re-hash every blob (slowest: reads the whole pool) |
| `--repair` |  | Drop damaged blobs so the next sync downloads them again (implies --stat) |

### `mmw wipe`

Delete the whole pool: every downloaded file and all history. mmw.toml, keys and
published trees stay; the next sync downloads everything again.

| Option | Default | Description |
|--------|---------|-------------|
| `--yes`, `-y` |  | Don't ask |
