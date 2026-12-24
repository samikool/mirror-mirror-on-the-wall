# Getting started

From nothing to a client machine running `apt update` against your mirror.

Everything here is on the **connected** machine unless it says otherwise. For
moving the result across an actual airgap, continue with
[airgap.md](airgap.md).

Before you begin, read [Sizing](../README.md#sizing) in the README. The most
common first mistake is leaving `suites` blank on a distribution archive and
filling a disk.

---

## 0. Install and choose a working directory

```bash
uv tool install mirror-mirror-on-the-wall               # or: pipx install mirror-mirror-on-the-wall
sudo install -d -o "$USER" /srv/mirrors /srv/lab        # the mirror, and what is served from it
cd /srv/mirrors
```

`mmw` reads **`mmw.toml` from the current working directory**. There is no
global config: the directory you are standing in *is* which mirror you are
operating on. Every command below assumes you are in `/srv/mirrors`, and so
should every cron entry.

---

## 1. Add your first repositories

Mirror what your clients ask for. A client's sources stay as they are, so
`apt update` succeeds only when the mirror has **every** suite and component
they name. A stock Ubuntu 24.04 names two repositories:

| Repository | Suites | Components |
|---|---|---|
| `http://archive.ubuntu.com/ubuntu` | `noble`, `noble-updates`, `noble-backports` | `main`, `universe`, `restricted`, `multiverse` |
| `http://security.ubuntu.com/ubuntu` | `noble-security` | the same |

That is over a terabyte for one architecture. To mirror less, `main` alone say,
shorten the clients' own sources to match ([step 7](#7-point-a-client-at-it)).

Two doors. Both produce the same `mmw.toml`.

### The wizard

```bash
mmw init
```

It asks for a mirror directory and a connection limit, then asks what you are
adding — choose **APT repository** and press Enter. Paste a repository URL — `http://archive.ubuntu.com/ubuntu` —
and press **Probe URL**. mmw fetches the repository, works out that it is an
apt repository with a `dists/` hierarchy, and lists what it actually publishes.

- **Suites** open in their own modal, because `archive.ubuntu.com` publishes 55
  of them. **Nothing is preselected** — that is deliberate; 55 preselected
  suites would turn one keypress into a multi-terabyte sync. Type to jump,
  space to toggle, shift+space or shift+click for a range, `ctrl+a` for all.
- **Components** and **architectures** *are* preselected, because the
  repository serves them and the config is a filter you narrow rather than one
  you widen.

Pick `noble`, `noble-updates` and `noble-backports`, leave the components
ticked, and pick architecture `amd64`. Then add the second repository,
`http://security.ubuntu.com/ubuntu`, with `noble-security`. Confirm.

If the URL you paste is not itself a repository — `http://archive.ubuntu.com/`
— mmw offers its subdirectories instead and you descend one level at a time. It
never crawls.

### Or import an apt config you already have

If you have the client's own apt configuration, no discovery is needed at all
— a `sources.list` or deb822 `.sources` file already states the URL, suites
and components, for both repositories. Without the wizard, make the
`mmw.toml` first:

```bash
mmw init --quiet                                          # an mmw.toml without repositories
mmw add -f /etc/apt/sources.list.d/ubuntu.sources
mmw add -f /etc/apt/sources.list.d --keys-dir ~/keyrings   # a whole directory
cat ubuntu.sources | mmw add                              # or stdin
mmw add -f ubuntu.sources --dry-run                       # print the TOML, write nothing
```

Pass a **directory** rather than `cat`-ing files together: mmw joins them with
blank lines itself, which is the one way the deb822 record boundary cannot go
wrong. A file with no trailing newline glued onto the next one has been
measured parsing ten repositories as one.

`--keys-dir` solves the problem the config itself cannot: a deb822 stanza's
`Signed-By:` often names a *path* to a keyring on the machine the config came
from. mmw remembers the basename and matches it against the directory you
point at, recursively, accepting `.gpg`, `.pgp`, `.asc`, `.key` and `.pub`. Copy the
keyrings off that machine alongside its `.sources` files and both halves
arrive.

Re-running `mmw add` on the same file is a no-op (`0 added, 0 updated`) —
sources are keyed on the repository URI, so importing twice merges rather than
duplicating.

Such a file seldom names an architecture, and none means every one the
repository has. Say which you want:

```bash
mmw source edit ubuntu-archive --arch amd64
mmw source edit ubuntu-security --arch amd64
```

### Check what you got

```bash
mmw manage --quiet
```

```
Mirror dir : /srv/mirrors/mirror
Connections: 16
Mirrors    : 16

  ubuntu-archive-noble-main-amd64  (apt)
  ubuntu-archive-noble-universe-amd64  (apt)
  ...
```

Sixteen sync units from two sources: four suites × four components × one
architecture. That multiplication is the thing to watch.

Sync checks each Release signature with the source's key. If none is set, it
uses this machine's Debian and Ubuntu archive keyrings (`/usr/share/keyrings/`,
from the packages `debian-archive-keyring` and `ubuntu-keyring`). A signature
that doesn't verify is a warning, not a refusal: the suite is mirrored, and its
point is marked in `mmw history`, in `mmw verify --points` and in the bundle that
carries it; every publish says so, and so do the TUI's Sync and Publish pages.
Set the right key and sync again to clear the mark. The check uses `gpgv`, or
`sqv` where there is no `gpgv` (Debian 13); `sqv` also refuses keys and hashes
that Debian 13's apt no longer accepts. With neither installed, or when the
source's key couldn't be fetched, the point is marked "signature not checked" in
the same places. A Release or signature file that upstream fails to send (as
opposed to one it doesn't have) fails the suite, which stays as it was. If upstream serves an older Release than the one you have, that point is
kept in history and the newer one stays published.

To change a repository, use Edit in the TUI's **Sources**, or name what changes —
the rest stays as it is, and a list replaces the list that was there:

```bash
mmw source list                                             # what is configured
mmw source edit ubuntu-archive --suite noble --arch amd64   # narrow it
mmw source check ubuntu-archive                             # what upstream has
mmw source remove ubuntu-archive
```

`mmw settings` shows and changes the rest of `mmw.toml`, such as `--max-connections`.
Full key reference: [configuration.md](configuration.md).

---

## 2. Look before you download

```bash
mmw dry-run
```

This fetches and parses every index — no packages — and reports what it would
download. It also prints what any blank dimension expanded to:

```
  ubuntu-archive: all components → main, multiverse, restricted, universe
  ubuntu-archive: all arches → amd64, i386
```

If that line surprises you, fix the config now. An architecture that one suite
doesn't have is left out of that suite and named (⚠). A repository that cannot be
listed prints a `⚠` and makes `dry-run` exit 1 — a sync that silently did
nothing is worse than one that fails. In the TUI: Sources → More… → **Dry run of a
sync**, of the ticked repositories or all.

---

## 3. Sync

```bash
mmw sync            # TUI with a card per mirror, live speed and progress
mmw sync --quiet    # headless, for cron
```

The TUI shows one focusable card per mirror; Enter expands it into a live
detail panel. Card borders tell you the outcome at a glance: green is clean,
yellow means stopped or "metadata was not updated" (with reasons in the
expanded log), red is an error.

Parallel units share package downloads by checksum. When another unit is
already fetching the same content, the duplicate request waits without using
a download slot. After verification, each unit records its own reference;
the downloading unit counts it as downloaded and the others count it as
pooled, with zero transferred bytes. Without an upstream checksum, only
requests for the exact same URL share a download. A queued download rechecks
the pool before fetching, so content added since the index was read is reused.

Completed downloads without upstream checksums also store their URL and
computed checksum in the pool database. Restarting an interrupted sync can
reuse them as pooled items even before the unit has finished its first sync.
This resume information is committed with the blob records in the normal
write batches; it does not publish a partially synced unit or change its
previous index. A large package interrupted partway is gone on with by the
next sync, when upstream gives its checksum; other files start again.

With `--quiet`, while no file finishes, a line now and then (every minute, or
every ten seconds in a terminal) says how far the files are, how fast, and how
long is left.

The footer's **stored** size is the pool's current content size, not a measure
of avoided downloads. **Transferred** measures network bytes, including
retries; pooled requests do not inflate it.

This fills **only the pool**. Nothing browsable appears on disk:

```
/srv/mirrors/mirror/
  .pool/packages/{xx}/{sha256}-{filename}    every blob, stored once
  .pool/mmw.db                               what each mirror's index wants
  keys/{label}/                              collected GPG keys + IMPORT.md
```

Interrupting a sync is safe. New blobs enter the pool invisibly and the index
only flips in a single transaction at the end, so an aborted run leaves the
previous consistent state in force and the next run picks up where it left
off. Re-syncing an unchanged mirror is a metadata fetch and a database diff:
seconds.

Slow? `mmw sync --profile` samples every thread and writes a report on exit. It
is in-process, so it needs no ptrace or root.

---

## 4. Verify

```bash
mmw verify
```

On an older pool, verify converts history first, even without `--repair`.
It then checks the pool's records for every blob the indexes reference.

Run it. Publish and bundle enumerate `refs ⋈ packages` — a ref whose blob is
missing is invisible to both, so it lands in neither the published tree nor the
bundle, with no error anywhere. The gap only shows up as a 404 during
`apt install`, possibly on the far side of an airgap months later. `verify`
exits 1 if any mirror is incomplete; the fix is another `mmw sync`.

---

## 5. Define a network and publish

A **network** is a named downselect of the mirror — what one site gets.
`publish` and `bundle` are verbs over it.

Add one on the command line. This one publishes everything mirrored:

```bash
mmw network add lab --root /srv/lab --select all
```

A smaller one names what it wants, on the command line
(`--select ubuntu-archive:arches=amd64 --select ubuntu-security`, repeatable) or
by hand in `mmw.toml`:

```toml
[[networks]]
name = "lab"
root = "/srv/lab"
prune = true

  [[networks.select]]
  source = "http://archive.ubuntu.com/ubuntu"
  arches = ["amd64"]

  [[networks.select]]
  source = "http://security.ubuntu.com/ubuntu"
```

…or from `mmw manage`'s **Networks** tab, which walks Path & Name →
Repositories → Dimensions → Confirm.

`mmw network edit` changes one, `mmw network list` shows them and
`mmw network remove` takes one away. Omitting `select` entirely
(what `--select all` writes) publishes every mirrored repository, ones added later too. Selection is by
**dimension, never by mirror name**: a frozen list of names silently stops
publishing a new architecture the moment one appears upstream.

Then:

```bash
mmw publish --dry-run     # estimate what would be linked, and how much
mmw publish --quiet       # do it
```

Without `-n`, both go over every network that has a publish root, as `mmw bundle` does
over every one with a transfer output. In the TUI: Networks → More… → **Publish every
network…** and **Transfer every network…**.

You now have a tree:

```
/srv/lab/
  archive.ubuntu.com/ubuntu/dists/noble/...
  archive.ubuntu.com/ubuntu/pool/main/...
  security.ubuntu.com/ubuntu/...
  keys/ubuntu/ubuntu-archive-keyring.asc   (+ .gpg, + IMPORT.md; when a source has a key)
  nginx/                                   (mirror.conf, compose.yaml, the nginx image, README.md)
```

Every package file there is a **hardlink** into the pool, so this cost
directory entries rather than disk space. It also means you must use
`rsync -aH` if you ever copy this tree by hand — see
[the README](../README.md#moving-a-mirror-to-the-airgapped-side).

`prune = true` deletes destination files the current index no longer wants, so
the tree keeps matching the mirror exactly instead of accumulating every
package version ever published.

---

## 6. Serve it

`publish` already wrote the nginx setup. With Docker on this machine, start it
from the folder it is in. The Compose file names a placeholder for the served
folder, so make a copy that has yours, outside that folder:

```bash
cd /srv/lab/nginx
docker load -i nginx-latest-linux-amd64.tar
sed 's#/path/to/lab#/srv/lab#' compose.yaml > /srv/mirrors/lab-compose.yaml
docker compose -f /srv/mirrors/lab-compose.yaml up -d
cd /srv/mirrors
```

When a later publish changes `mirror.conf` (a new hostname, say), run the last
command again with `--force-recreate`.

Or use the machine's own nginx. The configuration calls the served folder
`/srv/mmw`, its place inside the container, so give it that name here too:

```bash
sudo apt install nginx
sudo ln -s /srv/lab /srv/mmw
echo 'include /srv/lab/nginx/mirror.conf;' | sudo tee /etc/nginx/conf.d/mmw.conf
sudo nginx -t && sudo systemctl reload nginx
```

`mirror.conf` is one file with a server block per hostname, each with the
correct `server_name`, the correct `root`, and `autoindex on`. Its header
comment lists the hostnames this network serves — you will need them in the
next step. For HTTPS, see [the README](../README.md#https).

Check it locally before involving DNS:

```bash
curl -s -H 'Host: archive.ubuntu.com' \
  http://127.0.0.1/ubuntu/dists/noble/InRelease | head -5
```

Prefer your own configuration? Set `nginx = false` on the network. If you do,
remember to serve `{root}/keys/` and (with `dist_upgrade`) `{root}/UPGRADE.md`
— they live at the network root, not under any hostname directory.

---

## 7. Point a client at it

On the **client**, make the upstream hostnames resolve to the mirror. For one
machine, `/etc/hosts` is enough:

```
10.0.0.5   archive.ubuntu.com
10.0.0.5   security.ubuntu.com
```

Site-wide, use dnsmasq or BIND — worked examples in
[the README](../README.md#point-dns-at-the-mirror).

Nothing about the client's `sources.list` changes. With upstream signing, the published APT metadata is
byte-identical to upstream, so the signed `Release` still describes exactly the
paths that exist, and the upstream signature still verifies.

```bash
sudo apt update
```

### If `apt update` can't find a suite or component

The client asks for everything its sources name. Either mirror that too, or name
less there. For a mirror of `noble`, `noble-updates` and `noble-security` with
`main` alone, `/etc/apt/sources.list.d/ubuntu.sources` becomes:

```
Types: deb
URIs: http://archive.ubuntu.com/ubuntu
Suites: noble noble-updates
Components: main
Signed-By: /usr/share/keyrings/ubuntu-archive-keyring.gpg

Types: deb
URIs: http://security.ubuntu.com/ubuntu
Suites: noble-security
Components: main
Signed-By: /usr/share/keyrings/ubuntu-archive-keyring.gpg
```

### Keys

The keys are already trusted on a normal Ubuntu or Debian install. On a machine
that does not have a vendor's key, take it from `{root}/keys/{label}/` — each
directory ships both encodings and an `IMPORT.md`:

```bash
sudo cp ubuntu-archive-keyring.gpg /usr/share/keyrings/
# then reference it: deb [signed-by=/usr/share/keyrings/ubuntu-archive-keyring.gpg] ...
```

### If `apt update` complains the release is not valid yet / expired

`Release` files carry a `Valid-Until` date, and an airgapped mirror eventually
passes it:

```bash
echo 'Acquire::Check-Valid-Until "false";' | \
  sudo tee /etc/apt/apt.conf.d/99airgap
```

This is documented in every generated `IMPORT.md` too. It disables one specific
freshness check; the GPG signature is still verified.

### If a package 404s

The index knows about a package the tree does not hold. Run `mmw verify` on the
connected side — that is exactly what it catches — then sync and publish again.
If it reports the pool complete but a client still gets a bad file,
`mmw verify --stat --repair` finds pool files that are damaged on disk and drops
them, and the next sync downloads them again.

---

## 8. Keep it fresh

```cron
PATH=/home/you/.local/bin:/usr/local/bin:/usr/bin:/bin
  15 2  * * *   cd /srv/mirrors && mmw sync --quiet
  30 5  * * *   cd /srv/mirrors && mmw verify && mmw publish --quiet
   0 4  1 * *   cd /srv/mirrors && mmw prune
```

Cron's own `PATH` is only `/usr/bin:/bin`, so the first line has the folder `mmw`
is in; `command -v mmw` says which.

`sync → verify → publish` is the order that matters. Every command exits
non-zero on failure and writes failures to stderr, so a cron job mailing only
stderr tells you what broke.

`mmw prune` deletes files no current mirror or retained point needs. All points
are kept by default. Published trees keep their own hardlinks, so pruning does not pull the
rug out from under a served tree.

### Roll a network back: to a retained point

Every successful APT sync records the repository state, suite by suite, even
without a network. Networks record their selected slices of that history. Publish a network
as it was on any recorded date — each repository as its last sync by then had
it:

```bash
mmw publish -n lab --as-of 2026-11-03             # or 3nov, or a full stamp
mmw publish -n lab                                # back to now
```

APT history is kept by repository rules (`[settings] keep_points`, default
`all`, with source overrides in `keep_points` / `keep_suites`). A network selects
from it when publishing or transferring; creating a network does not need
another sync. `mmw prune --dry-run --costs` previews retention. Points an
actual published directory serves stay protected until that directory advances.

Inspect retained points with `mmw history` or Sources / Networks → More… →
History. Publish and Transfer menus list retained dates and accept custom dates.
Publish uses the network's current selection at the chosen date. Use another
root to serve an older point beside the current tree:

```bash
mmw history --repo Debian
mmw publish -n lab --as-of 2026-11-01 --root /srv/www-old
mmw publish -n lab --quiet                     # latest repository points
```

Serve the other directory on its own address because it uses the same
hostnames. Manual network snapshots and the old snapshot flags are removed.
Existing snapshot-derived history is converted automatically, without a resync;
its old metadata remains for older bundle compatibility. A snapshot whose
files cannot be converted remains protected. PyPI, VS Code and network layers
keep their history the same way: every sync records a point.

### Your own packages

A folder of `.deb` files you build can be served like any mirror, signed with
a key mmw keeps:

```bash
mmw add local --folder ./debs --url https://tools.example.lan/apt   # makes a key named after it
mmw sync && mmw publish -n lab
mmw sources-file example-tools                                      # what clients install (the name `add` printed)
```

In the TUI: Sources → `a` → **Local folder**; Settings → **Signing keys**;
`f` on the repository shows its sources file (deb822 for Ubuntu 24.04+ and
Debian 12+, one line for older releases). The file's header has the command
that installs the key. Re-run `mmw sync` (by hand, cron or CI) after the
folder changes; an unchanged folder re-signs nothing. Flat by default
(`deb URL ./`); `--structured` lays it out under `dists/`. See
[configuration](configuration.md#your-own-packages-provider--apt-local).

### Adding to an upstream mirror

To put your own `.deb` into, say, the Ubuntu mirror a network serves — so
clients need no extra `sources.list` line — the network re-signs that mirror
with an mmw key (or serves it unsigned, which is unsafe):

```bash
mmw packages add ./tool_1.0_amd64.deb --into ubuntu-archive -n lab --resign tools --suite jammy
mmw publish -n lab
mmw sources-file ubuntu-archive -n lab        # clients now trust mmw's key for it
```

Other networks publishing the same Ubuntu are untouched. In the TUI: Networks →
`k` for a network's custom packages and how each mirror is signed, or Sources →
`k` to add packages to several repositories at once.

---

## Next

- **[Airgapped operation](airgap.md)** — bundling, transfer, `mmw site`, and
  the far side end to end.
- **[Configuration](configuration.md)** — every key, generated from the models.
- **[CLI reference](cli.md)** — every command and flag.
