# mirror-mirror-on-the-wall (mmw)

A mirror built for **airgapped networks**: APT repositories (`dists/`
hierarchies and flat `Packages` repos), PyPI and the VS Code Marketplace,
mirrored *exactly* and served at their own hostnames.

By default, APT metadata is copied byte-for-byte, so upstream GPG signatures stay valid. Files
are published in the same URL hierarchy as upstream, so a client that resolves
`archive.ubuntu.com` to your mirror works with **no client-side configuration
at all** — see [How clients find the mirror](#how-clients-find-the-mirror).
(The distro archives' keys ship with the OS; a third-party repository's key —
NVIDIA, Docker, a PPA — still has to be installed on each client, exactly as it
would online.)

> Everything below is exercised by an offline test suite and
> has run against real upstreams. Bundling is tested end to end — a real bundle
> is applied by `mmw site apply` and diffed against a directly published tree — but
> report anything a physical airgap turns up. See [CHANGELOG.md](https://github.com/samikool/mirror-mirror-on-the-wall/blob/master/CHANGELOG.md).

## Highlights

- **Content-addressable pool with hardlink dedup** — a package shared by ten
  suites, components or architectures is stored once. SQLite (WAL) index;
  publish and verify read safely alongside a running sync.
- **Consistency or nothing** — every index file is verified in memory and a
  mirror's new index becomes visible in one atomic transaction. A CDN caught
  mid-update, a stopped sync, a failed download: the previous consistent
  snapshot stays in force — and you are told so.
- **Exact upstream layout** — published trees are `{root}/{hostname}/{path}`,
  matching upstream URLs byte-for-byte. By default, APT keeps upstream signatures. A network
  that adds packages re-signs its metadata or serves changed suites unsigned.
- **Bundling across an airgap** — one plain `.tar` per network carrying only what
  changed. Install mmw on the receiving side and run `mmw site apply`.
- **VS Code too** — the Microsoft Marketplace (top N, chosen ids, or all),
  desktop installers and Remote-SSH server builds, served offline at
  Microsoft's own hostnames by nginx and a small gallery container. Same
  pool, same networks, same bundles — see [docs/vscode.md](https://github.com/samikool/mirror-mirror-on-the-wall/blob/master/docs/vscode.md).
- **PyPI too** — a requirements list resolved for every Python, OS and arch you
  choose, or the whole index; stock `pip` and `uv` install from it with no
  index flags — see [docs/pypi.md](https://github.com/samikool/mirror-mirror-on-the-wall/blob/master/docs/pypi.md).
- **Two frontends, one engine** — a full Textual TUI and cron-safe headless
  commands with meaningful exit codes.
- **Defensive by default** — upstream-supplied paths are validated against
  directory traversal, unknown config keys are hard errors, and TLS private
  keys are protected in private `.mmw/tls/` deployment directories, outside
  the generated web roots.

## Requirements

- Linux, Python **3.10+**, and [uv](https://docs.astral.sh/uv/).
- A filesystem supporting **hardlinks**, with the pool and your publish roots
  ideally on the same one — otherwise publishing copies instead of linking.
- Disk. A lot of it: read [Sizing](#sizing) before you start.

## Install

From PyPI (the command is `mmw`):

```bash
uv tool install mirror-mirror-on-the-wall      # or: pipx install mirror-mirror-on-the-wall
mmw --help
```

Or from a checkout, to run the development version:

```bash
git clone https://github.com/samikool/mirror-mirror-on-the-wall.git
cd mirror-mirror-on-the-wall
uv sync
uv run mmw --help
```

Everything below is typed as `mmw`. From a checkout, put `uv run` before it, or
`uv run --project /path/to/checkout` in another folder.

## Quickstart

```bash
mkdir -p ~/mirrors && cd ~/mirrors          # mmw.toml is read from the CWD
mmw init                             # wizard: probe a URL, pick suites/components/arches
mmw manage --quiet                   # check what that expanded to
mmw dry-run                          # what would download, without downloading
mmw sync                             # TUI, live progress (--quiet for cron)
mmw verify                           # does the pool hold everything the indexes want?
mmw publish --dry-run                # estimate without publishing
mmw publish --quiet                  # hardlink into the network root
```

Already have the repositories written down? Skip the wizard:

```bash
mmw init --quiet                     # an mmw.toml without repositories
mmw add -f /etc/apt/sources.list.d --keys-dir ./keyrings-from-that-box
```

Next: **[Getting started](https://github.com/samikool/mirror-mirror-on-the-wall/blob/master/docs/getting-started.md)** walks the same path end to
end, from zero to a client running `apt update` against your mirror.

## Shell completion

Bash completion sets itself up silently on the first interactive launch of
`mmw`, and when installing with the offline installer. It refreshes itself on
later launches when the script changes. Open a new shell to load it.
To inspect the script, use `mmw --show-completion`. Other shells can use
`mmw --install-completion`; Bash, Zsh, Fish and PowerShell use Typer's completion
support.

Tab completes commands, flags, networks, repositories, suites, retained dates
and points, signing keys, package filenames, and provider choices. Suggestions
follow `--config`, `--network`, `--repo`, `--track` and `--root`; put those
selectors before the value you want to complete. For example:

```bash
mmw bundle --network work --repo <Tab>
mmw bundle --network work --until <Tab>
mmw site serve --root /srv/mirror debian --track <Tab>
```

Completion reads local configuration and retained history without syncing,
changing a site, or connecting over SSH. Remembered SSH locations complete as
root names; remote-only repositories and history need to be typed explicitly.
Paths containing spaces and Bash's URL / `HOST=PATH` word breaks are supported.
Existing Bash completion installations are refreshed automatically.

## Documentation

| Document | What it covers |
|----------|----------------|
| [Getting started](https://github.com/samikool/mirror-mirror-on-the-wall/blob/master/docs/getting-started.md) | Zero → first sync → first published tree → served → verified from a real client |
| [Airgapped operation](https://github.com/samikool/mirror-mirror-on-the-wall/blob/master/docs/airgap.md) | Bundle, transfer, `mmw site`, nginx, DNS, GPG import on the far side, troubleshooting |
| [mmw on the far side](https://github.com/samikool/mirror-mirror-on-the-wall/blob/master/docs/far-side.md) | Everything `mmw site` does: install, apply, serve any day, adopt a mirror you have, several roots, roots over ssh, HTTPS, your own packages |
| [Upgrading to timelines](https://github.com/samikool/mirror-mirror-on-the-wall/blob/master/docs/upgrading.md) | From snapshots, an older far side, an `apply.py` tree, or a tree mmw didn't make: what happens on its own, and what to do |
| [Configuration](https://github.com/samikool/mirror-mirror-on-the-wall/blob/master/docs/configuration.md) | Every `mmw.toml` key and default, generated from the models |
| [CLI reference](https://github.com/samikool/mirror-mirror-on-the-wall/blob/master/docs/cli.md) | Every command and flag, generated from the CLI |
| [VS Code](https://github.com/samikool/mirror-mirror-on-the-wall/blob/master/docs/vscode.md) | Mirror the VS Code Marketplace, installers and Remote-SSH server builds |
| [PyPI](https://github.com/samikool/mirror-mirror-on-the-wall/blob/master/docs/pypi.md) | Mirror pypi.org: latest + dependencies per target, or a requirements list resolved together |
| [Themes](https://github.com/samikool/mirror-mirror-on-the-wall/blob/master/docs/themes.md) | The TUI's colours, and how to add your own |

## How clients find the mirror

This is the single most load-bearing design decision in the tool, so it is
worth stating plainly.

A published tree is laid out as:

```
{network.root}/
  archive.ubuntu.com/ubuntu/dists/noble/...
  archive.ubuntu.com/ubuntu/pool/main/...
  ports.ubuntu.com/ubuntu-ports/dists/noble/...
```

That is the upstream URL with the protocol stripped, and **nothing else
changed**. A repository on a non-standard port becomes `{host}_{port}/`, so two
repositories on one host cannot collide on disk.

**Why not rewrite paths into one tree?** Because a `Release` file is signed,
and it names the paths of every index beneath it. `apt` fetches
`dists/noble/InRelease`, checks the signature, and then fetches exactly the
paths that file lists, checking each one's hash. Rewrite a path and you have to
re-sign — with a key the clients do not trust, in a facility where you probably
cannot get one signed. Keep the layout identical and the upstream signature
still covers the original metadata. By default **the APT metadata is
byte-identical, so the only thing that has to change is which IP the hostname
resolves to.**

### Point DNS at the mirror

One host, quick test — `/etc/hosts` on the client:

```
10.0.0.5   archive.ubuntu.com
10.0.0.5   security.ubuntu.com
10.0.0.5   changelogs.ubuntu.com
```

Site-wide with dnsmasq (`/etc/dnsmasq.d/mirror.conf`):

```
address=/archive.ubuntu.com/10.0.0.5
address=/security.ubuntu.com/10.0.0.5
address=/ports.ubuntu.com/10.0.0.5
address=/changelogs.ubuntu.com/10.0.0.5
```

Site-wide with BIND — a "response policy zone" is cleaner than faking whole
zones, but the blunt version is one zone file per hostname:

```
zone "archive.ubuntu.com" { type master; file "/etc/bind/db.mirror"; };
```

```
; /etc/bind/db.mirror
$TTL 300
@   IN SOA  ns.lab. root.lab. ( 1 3600 600 86400 300 )
@   IN NS   ns.lab.
@   IN A    10.0.0.5
*   IN A    10.0.0.5
```

**Which hostnames do you need?** Exactly the directories in your published
tree — `ls {network.root}` answers it, and the generated
`{network.root}/nginx/mirror.conf` lists them in a comment. With
`dist_upgrade = true`, the generated `UPGRADE.md` lists them too, derived from
that network's own mirrors rather than from a hardcoded list.

### If you cannot spoof DNS

Rewrite `sources.list` on each client to point at the mirror's own hostname,
keeping the upstream path:

```
deb [signed-by=/usr/share/keyrings/ubuntu-archive-keyring.gpg] \
    http://mirror.lab/archive.ubuntu.com/ubuntu noble main universe
```

This works — the signed `Release` covers paths *relative* to the suite
directory, not the host — but "zero client-side configuration" no longer
applies: every client needs editing, and every client needs re-editing if you
ever move the mirror.

Publish and bundle have the same deployable contents — container images and
configs included — except TLS keys: a published tree carries this side's, and
a far side makes its own. A published tree copied to a drive becomes a far
side with `mmw site adopt`. Publishing and bundling select retained repository
points by date; manual network snapshots are no longer needed or offered.

## Serving it

With `nginx = true`, publish and bundle include the official `nginx:latest`
Docker image for Linux amd64, `nginx/compose.yaml`, `nginx/mirror.conf`, and
setup instructions in `nginx/README.md`. Configs always use `/srv/mmw` inside
nginx; the host's folder can be anywhere.

From the network's `nginx/` directory on the serving host:

```bash
docker load -i nginx-latest-linux-amd64.tar
cp compose.yaml /path/to/oak-compose.yaml
# Edit the host paths in that deployment copy, then:
docker compose -f /path/to/oak-compose.yaml run --rm nginx nginx -t
docker compose -f /path/to/oak-compose.yaml up -d --force-recreate
```

Compose uses simple read-only bind mounts:

```yaml
volumes:
  - "/path/to/oak:/srv/mmw:ro"
  - "/path/to/oak/nginx:/etc/nginx/conf.d:ro"
```

Replace the host-side paths with your network folder; container paths stay
fixed. Keep the edited deployment copy outside the published folder so
publishes and bundle verification leave it alone. The serving tree holds its TLS files in private `.mmw/tls/`.
A far side creates its own key with `mmw site certs`.
Compose uses bridge networking with editable `80:80` and `443:443` port
mappings. Change the left side for other host ports, such as `8080:80`.
VS Code networks include the gallery in the same stack at `gallery:8080`,
without publishing its internal port; load its image too as described in
the generated guide. Compose never pulls on the serving host.

Publish pulls the latest image and caches exports by image ID. Bundles
include it; deltas resend image bytes only when they change. If Docker is unavailable, a cached export is
used with a warning; with no cache, the guide explains how to load the image
separately. `nginx = false` omits the container setup.

Each server block has the real upstream hostname and `autoindex on`. A
`dist_upgrade` network also serves `changelogs.ubuntu.com`; repository keys
remain available at `/mmw-keys/{label}/`. See
[Airgapped operation](https://github.com/samikool/mirror-mirror-on-the-wall/blob/master/docs/airgap.md#4-serve-it) for setup details.

### HTTPS

Sources that say `https://` — most vendor repositories, and Ubuntu's
release-upgrade check — need the mirror to answer on 443 with a certificate
the client trusts, which in an airgap means one signed by your own CA. Every
network has TLS on by default (`certs = false` turns it off), so publish
already wrote its key and signing request:

```bash
mmw certs -n lab --ca site-ca.crt --ca-key site-ca.key
```

signs a certificate for every hostname the network serves. Run `mmw publish -n lab`
to install it, then recreate the container. A published tree
carries the key, signing request and certificate in private `.mmw/tls/` (key
0600, directory 0700); no generated web root serves that directory, and the
same container config enables HTTPS when the certificate fits the key. A far
side makes its own key and signs it with `mmw site certs` — a bundle never
carries a private key. Source key material is kept in `{mirror_dir}/certs/`. See [Airgapped operation](https://github.com/samikool/mirror-mirror-on-the-wall/blob/master/docs/airgap.md#https).

## Recommended operational order

```
sync  →  verify  →  publish   (or bundle)
```

`verify` is the step people skip. Publish and bundle enumerate `refs ⋈
packages` — a package the index wants but the pool does not hold is simply
absent from both, with no error. The result applies cleanly, and the gap only surfaces as a 404 during `apt install` on the far side
of an airgap. `mmw verify` checks for these gaps. On an older pool it converts history first,
even without `--repair`. (`publish` and `bundle` run it themselves too, but running it
separately tells you *before* you start a multi-hour transfer.)

Those checks read the database, not the files. `mmw verify --stat` also stats
every pool file and `--hash` re-hashes it — slow, so never implicit — and
`--repair` drops any that are damaged so the next `mmw sync` downloads them
again. Both cover the files only older points hold too. A bundle refuses to
write while the pool holds a damaged file.

For a PyPI or VS Code mirror with a few missing files, use
`mmw retry-failed --network lab` to retry its persisted list of failed
downloads. Sync saves only failures, and recovery deletes each entry when
its file is recovered and referenced successfully. Subsequent retries read
only that small list, without scanning every file reference or metadata JSON.
An older mirror without a failure list needs one local discovery scan to
initialize it; a dry run reports gaps but does not save the initial list.
Recovery doesn't read PyPI's or the Marketplace's lists again, and leaves
existing metadata and other files intact. Omit `--network` to repair all
previously synced PyPI and VS Code units, or name one with `--repo`; add `--dry-run` to count gaps without fetching.
It uses the normal download retries and server backoffs. A first sync must
have saved usable metadata; an interrupted sync that saved none still needs
a normal sync. Persistent upstream failures return a nonzero exit code.
In the TUI, tick the PyPI and VS Code sources in Sources and choose **Retry
missing** (or press **r**). With nothing ticked, it retries all of them.
The Sync page also has **Retry missing** for the previous session's selection.

To publish or bundle despite missing files, the existing headless
`--allow-incomplete` option reports the gaps and proceeds. Those files will
remain unavailable to clients until repaired.
In the TUI, once every mirror is checked, an incomplete publish or bundle
pops up each mirror's status (incomplete first, with what is missing) and
asks whether to **Publish anyway** (or **Bundle anyway**) or cancel.
Proceeding keeps a warning in the transfer log and completion status. This applies to current
content; historical points must still have all their required files.

Every headless command exits non-zero on failure, so cron is the intended
frontend:

```cron
PATH=/home/you/.local/bin:/usr/local/bin:/usr/bin:/bin
# m  h  dom mon dow   command
  15 2   *   *   *    cd /srv/mirrors && mmw sync --quiet
  30 5   *   *   *    cd /srv/mirrors && mmw verify && mmw publish --quiet
   0 6   *   *   0    cd /srv/mirrors && mmw bundle -n lab
   0 4   1   *   *    cd /srv/mirrors && mmw prune
```

Cron's own `PATH` is only `/usr/bin:/bin`, so the first line matters: it has the
folder `mmw` is in (`command -v mmw` says which).

Failures go to stderr and successes to stdout, so a cron job that mails only
stderr tells you what broke and nothing else. See
[the CLI reference](https://github.com/samikool/mirror-mirror-on-the-wall/blob/master/docs/cli.md#exit-codes) for what each code means.

## Sizing

**Read this before leaving `suites` blank.** An empty `suites`, `components` or
`arches` list means *everything upstream serves*, not "a sensible default", and
`archive.ubuntu.com` publishes **55 suites**. A wizard run with everything
ticked is a multi-terabyte instruction.

Order-of-magnitude figures only — they drift constantly, and these are
**estimates**, not measurements. Check `mmw dry-run` for the real number before
committing disk:

| What | Rough size |
|------|-----------|
| Ubuntu noble `main`, amd64, release pocket only | ~100 GB |
| Ubuntu noble `main` + `universe`, amd64, release pocket only | ~1 TB |
| …plus `-updates` and `-security` for that suite | add roughly 30–60% over a release cycle, and it keeps growing |
| …plus a second architecture | add roughly 60–90% (arch-independent packages dedup, arch-specific ones do not) |
| `ports.ubuntu.com` — all five non-x86 architectures | several TB for the same suite/component selection |
| Debian bookworm `main`, amd64 | ~150 GB |
| A vendor repository (Microsoft, NVIDIA, a PPA) | usually 1–50 GB |

Multipliers compound, and they compound *multiplicatively*: suites × components
× architectures. Two suites of main+universe on two architectures is not twice
a terabyte, it is closer to six.

What actually helps:

- **Name your suites.** One release and its `-updates`/`-security` is almost
  always what you want, not all 55.
- **Name your architectures.** `arches = ["amd64"]` instead of blank.
- **Use `suite_overrides`** to take `main` only on `-updates` while taking
  everything on the base suite.
- **Leave `include_sources` off** unless you genuinely need `deb-src` — source
  packages roughly double a suite.
- **Run `mmw dry-run` first.** It reports what "all" expanded to and what it
  would fetch, without downloading a byte.
- **Deduplication is real but it is not magic.** The pool stores each unique
  blob once across every suite, component, architecture and network, and
  publishing costs directory entries rather than bytes. It does not make a
  second architecture's binaries free.

`mmw prune` reclaims files once no current mirror or retained point needs them.
By default, all points are kept, including their superseded package versions.

## Moving a mirror to the airgapped side

**Bundling is the supported route.** `mmw bundle` writes one plain `.tar` per
network holding each repository's newest sync points (or, with `--history`,
every one since the last bundle) and only the files that network was never
sent. Add `--installer` for a far side that needs mmw. Install it there, then
apply the bundle with `mmw site apply`, in any order, keeping every
point so any day can be served again.

```bash
mmw bundle -n lab --installer        # write the offline installer beside the bundle
mmw bundle -n lab --full             # send everything
ssh mirrorhost mmw bundle -n lab --out - > /media/drive/lab.tar   # straight onto a drive, no disk spent
# ...carry lab-20260906T143000Z.tar across...
mmw site apply lab-20260906T143000Z.tar --root '*'=/srv/www
```

Everything arrives and is checked before anything served changes. A bundle
can name only some repositories (`--repo debian`), and `mmw stage` lays a
bundle out as a directory of hardlinks to the pool, to tar or rsync across
yourself. A far side that ran the old `apply.py` converts in place:
`mmw site adopt /srv/www`.

Full walkthrough, including the far side's nginx, DNS, GPG import and a
troubleshooting table: **[docs/airgap.md](https://github.com/samikool/mirror-mirror-on-the-wall/blob/master/docs/airgap.md)**.

If you copy a published tree by hand instead, **use `rsync -aH --delete`**. A
published tree is entirely hardlinks into the pool — the same package appears
once per suite, component and network that wants it, all pointing at one inode.
`rsync` without `-H` expands every one of those into a separate
full copy, which can multiply the transfer several times over and fill the
destination. `-H` preserves the links; `--delete` gives you the same
stale-file removal that `prune = true` gives a real publish.

## How the pool works

Sync stores everything — packages *and* repository metadata — once,
content-addressed:

```
{mirror_dir}/
  .pool/packages/{xx}/{sha256}-{name}   ← the only copies (packages + indexes)
  .pool/mmw.db                          ← SQLite: blobs + per-mirror desired state
  keys/                                 ← collected GPG keys
  certs/                                ← source TLS material

{network.root}/                         ← built by publish
  .mmw/tls/                             ← private serving copy when TLS is configured
  deb.debian.org/debian/pool/...        ← hardlinks into the pool
  archive.ubuntu.com/ubuntu/pool/...    ← hardlinks into the pool
```

Syncing records *what each mirror's index wants* (refs) and fills the pool with
*what you have* (blobs). The index flip is one atomic transaction, so a sync
interrupted at any point leaves the previous consistent state in force.
Publishing materializes exactly the selected mirrors as hardlinks — packages
first, release files last, which is safe for a destination being served live.
Re-syncing an unchanged mirror is a metadata fetch plus a database diff:
seconds, no downloads.

Each published tree keeps a record of what it holds (`.mmw/manifest.jsonl`,
the same file a bundle carries), so a repeat publish touches only what
changed. `mmw publish --recheck` ignores the record and rechecks every file — for
a tree someone edited by hand. Heavy jobs first read the database into the
page cache when it fits. On a spinning pool disk, put the database on a fast
one: Settings → **Move…**, or `mmw move-database /fast/mmw.db`
(`settings.database`); the blobs stay where they are.

There is deliberately **no browsable mirror tree** under `mirror_dir`. Use
`mmw manage` for statistics; trees exist only at publish destinations.

## Architectures, briefly

`arches` is a list, and each entry becomes its own sync unit with the
architecture in the mirror name (`ubuntu-archive-noble-main-arm64`), so
architectures can never collide in the pool. An empty list means "every
architecture this host actually serves", discovered by listing the repository
at sync time.

Ubuntu splits its archive by architecture: `archive.ubuntu.com` serves amd64
and i386, `ports.ubuntu.com` serves arm64, armhf, ppc64el, riscv64 and s390x.
Both ship a *byte-identical* `InRelease` advertising all seven, which is why
mmw lists `binary-*` directories rather than trusting that field. Add both
hosts as sources to mirror everything; each is its own repository, identified
by its own URI. Debian serves every architecture from one host and stays a
single source. An architecture that one of its suites doesn't have (riscv64 is new
in trixie) is left out of that suite, and every sync says so.

## Development

```bash
uv sync
uv run pytest -n 8               # offline suite, no network, about 10 minutes
uv run ruff check src tests
```

Note for anyone poking around: `mirror/` in a working copy may be a **live
multi-terabyte mirror tree**. Do not point recursive tools at the repo root
(pytest and ruff are already scoped away from it).


## License

Copyright (c) 2026 Sam Morgan. GNU Affero General Public License v3.0 or
later — see [LICENSE](https://github.com/samikool/mirror-mirror-on-the-wall/blob/master/LICENSE).

Use mmw freely, including at work to run your mirrors. If you distribute it,
or a modified version — or offer a modified version to users over a network —
you must make the complete source available under the same license.
Releases up to and including 1.3.0 were published under the MIT License.
