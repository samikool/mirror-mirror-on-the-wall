# mmw on the far side

On the airgapped side, `mmw site` keeps a **timeline** of every repository it is sent, and
serves any point on it again by relinking files it already has. Take Debian
back to how it was last month without a new bundle, leave everything else
where it is, and move it forward when you are ready.

A point is one upstream `Release` — a suite such as `bookworm`, as upstream
published it — named by its date. A repository has a timeline per suite
(`bookworm`, `bookworm-updates`, …); files no `Release` claims (a PyPI or
VS Code tree) are one timeline, `files`, dated by the bundle that brought
them. Points are identified by their contents, so the same `Release` from
anywhere is the same point: bundles that arrive out of order, or from
another network, are **merged into the timeline** — never refused for it.

A far side that still runs the old `apply.py` converts in place — see
[A far side apply.py manages](#a-far-side-applypy-manages). A bundle an older
mmw made for `apply.py` is refused with that pointer.

---

## The shape of it

- A **root** is a folder nginx serves, laid out as usual:
  `{root}/{hostname}/{upstream path}`. It can be a local disk or a share
  (an NFS export is fine). Keep each root on one filesystem.
- Each root **describes itself**: its `.mmw/` holds its store (one file
  per distinct content; every served file is a hardlink into it), a small
  database of every point it was sent, what it serves, its nginx setup
  and a lock. Point any mmw on any machine at it and it knows what it is.
- Every root of one connected-side network's mirror forms a **set**. Each
  hostname lives in exactly one root; the files that belong to no
  hostname (keys, the nginx image) go into every root. Roots know each
  other by name, never by path — the same share can be mounted anywhere.
- **This machine** only remembers which roots it has opened
  (`~/.local/state/mmw/roots.json`) and where the CA is. Deleting that
  loses nothing but convenience: `mmw site open PATH` finds a root again.

## Installing mmw

The far side needs no Python of its own and no network. mmw comes as its
own small file, apart from any bundle: `mmw-<version>-<arch>.tar`, holding
the `uv` binary, a standalone Python (the glibc 2.17 build, so RHEL 8 and
newer), mmw with every dependency as wheels, and `install.sh`. On the
connected side, tick **Include mmw installer** on the Transfer page (or
`mmw bundle --installer`) to write it beside a bundle, or write it on its
own with `mmw installer --out DIR`. Carry it across, then:

```bash
tar -xf mmw-1.3.0-x86_64.tar
sh mmw-1.3.0/install.sh                 # or --prefix DIR for a system-wide install
```

```
mmw 1.3.0 installed — /home/sam/.local/bin/mmw
```

- The installer uses `/bin/sh`, `tar`, `gzip`, `uname`, `cksum`,
  `mkdir`, `cp`, `chmod`, `cat`, `mv` and `rm`. The
  interpreter and a virtualenv go in
  `~/.local/share/mmw/VERSION-pyPYTHON-BUILD-ARCH/`, the launcher in
  `~/.local/bin/mmw` (it says so when that isn't on your `PATH`).
- Signing needs `gpg` as well (the `gnupg` package): `mmw site signing-key`,
  `combine`, and local `.deb` packages that are re-signed. Checking upstream's
  signatures needs `gpgv` or, on Debian 13, `sqv`. A bare Debian may have no `gpg`.
- Installing a newer one installs beside the old and switches the
  launcher; the old stays until you remove it.
- One file per architecture: `runtime_arches = ["x86_64", "aarch64"]` on
  the network writes both; `runtime_python` picks the Python (default
  `3.12`).
- From a source checkout, the installer ships that checkout's own build
  (`uv build`), never PyPI's release of the same version;
  `--runtime-wheel PATH` ships a wheel of your choosing.

## Apply a bundle

The first apply makes the roots it names — there is no setup step:

```bash
mmw site apply /media/drive/oak-20261024T101500Z.tar --root '*'=/mnt/oak       # every hostname here
mmw site apply oak.tar --root deb.debian.org=/mnt/big --root '*'=/mnt/oak       # or split them
```

After that, each hostname goes to the root that holds it; only a hostname
new to the mirror needs `--root`:

```bash
mmw site apply /media/drive/oak-20261031T101500Z.tar
mmw site apply /media/drive/oak-20261031T101500Z/         # a stage directory
cat /media/drive/oak.tar | ssh server mmw site apply -    # a tar on stdin
```

```
applied 20261031T101500Z
  [big]
  Debian  bookworm 2026-10-24 → 2026-10-31
  [oak]
  VS Code  files 2026-10-24 → 2026-10-31
! recreate nginx in big:
    docker compose -f ~/mmw-big.yaml up -d --force-recreate
    (or whatever file you started it with)
```

After the first apply it prints the commands that start nginx: they load the
images, and make a copy of the root's `compose.yaml` with that root's path in it.

- Where the bundle would go onto a mirror mmw didn't make, it stops before
  writing anything and says to adopt that first (`mmw site adopt PATH`), so
  its history is kept. `--yes` replaces it.
- The bundle is read once. Before anything is written, each root's free
  space is checked against what it will receive (files it already has
  don't count); a root without room stops the apply, and says so.
- Everything arrives in the store and is checked against the bundle's
  manifest **before anything served changes**: a damaged, truncated or
  incomplete bundle leaves every root as it was — copy it again.
- A hostname switches whole: all its repositories together, then the
  next. Stop — in the TUI, or the first Ctrl-C in `mmw site apply` — is
  taken before the next hostname: every repository already switched stays
  switched, and the rest keep serving what they did, their new points
  stored and held until you forward them (`mmw site forward`, or **f**).
  Stopped before any switch, nothing served has changed. A second Ctrl-C
  stops at once and holds nothing: what arrived is stored, applying the
  bundle again finishes, and a switch it cut short is finished by the next
  change to the mirror.
- A root that isn't mounted holds back only its own hostnames, by name;
  the rest apply.
- A point whose files aren't all here (the root missed an earlier bundle)
  is stored as **incomplete** and said, with the connected-side command that
  brings the rest; each suite keeps serving its newest complete point, and
  the rest of the bundle applies. A later bundle completes it. When the day
  is already here and complete, say from another network's bundle, it goes on
  being served: the part with files missing waits beside it, listed as a
  second, incomplete point of that day, and joins it once its files are here.
- An older bundle, or one already applied, never moves what a repository
  serves: its points join the timeline, and `mmw site serve` can use them.
  Which suites and repositories there are, the nginx setup, the settings and
  the keys stay as the newest bundle has them; the apply says so, and
  before it `--dry-run` and the TUI's review.
- `mmw site apply BUNDLE --hold LABEL` stores a repository's new points and
  holds it at what it serves, as unticking it in the TUI's review does.
- Every bundle of the whole network lists all its repositories. One that is
  no longer listed stops being served, also when the bundle that first left
  it out was lost.
- A bundle made with history (`mmw bundle --history`, or the network's
  `history = true`) brings every point synced since the last one, not
  just each suite's newest: they join the timeline, ready to serve.
- A file that differs inside one `Release` from what this mirror holds
  leaves this mirror's copy in place, and the apply says so
  (`mmw site verify --points` shows which copy matches its `Release`). When
  adoption marked that file as differing from its `Release` and the bundle
  brings the clean copy, the point is repaired and the mark clears.

### A bundle from another network

Networks that pass data one way (A sometimes sends to B) can merge their
history. Applying A's bundle on B:

- B's repositories that A's bundle also carries take its points into their
  timelines. If A had bookworm at 1 → 2 → 4 and B at 1 → 3, B now has
  1 → 2 → 3 → 4 and serves the newest.
- A's network files — nginx setup, settings, TLS, signing keys, mmw itself —
  are never applied; the mirror stays B's.
- A's repositories B doesn't mirror are skipped, by name. To deploy one here
  as well: `mmw site apply BUNDLE --deploy LABEL` (or tick it in the TUI). It
  is placed like any new hostname, served, and given its own nginx server
  block and its `keys/LABEL/` files. Use a full bundle for that
  (`mmw bundle -n A --full`): any other has only the files A's own far side
  lacks. A `--deploy` name the bundle doesn't have is said, and the apply
  exits 1.
- When B's own network drops a repository A still sends, it stays: served,
  in nginx, with its keys.

**The names of the networks that feed one far side must differ.** A network
is known by its name only: the bundles of two connected machines that both
call theirs `lab` are taken for one network's, and each removes what only the
other has.

**PyPI and VS Code: the newest bundle's packages are served.** Each is one
timeline, so with two networks both sending PyPI, each apply replaces the
other's selection. The apply says how many packages of the other network are
no longer served, and names a few. `mmw site combine pypi` serves both, from
then on ([Combining](#combining-slices)).

A repository is matched by its upstream URL, or by holding an identical
`Release`: then it is the same archive from another host. It is served at the
address it has here, and the match is remembered for later bundles. Otherwise
two networks mirroring one archive from different hosts stay two repositories
(`mmw site merge` makes them one). `mmw site status`, `mmw site history` and
the TUI name the networks where several send a repository.

### Sending history to another network

A far side writes such a bundle itself:

```bash
mmw site bundle --to elm --out /media/drive/to-elm.tar          # what elm hasn't had from here
mmw site bundle --to elm --out to-elm.tar --since 2026-11-01    # points dated after that day
mmw site bundle --to elm --out to-elm.tar --all                 # every point again
mmw site bundle --to elm --out to-elm.tar --repo debian --dry-run   # one repository; size only
```

`--to` is a name you choose for the other network. This mirror remembers,
under it, which points it has sent there, so by default the next bundle
carries only newer points and only the files they add. The first bundle to
a name sends everything, and says so (`first export to 'elm': … everything
goes`, with the names it already knows). The record is written only once a
bundle is complete: one cut short leaves no file and sends the same again
next time. Points that are incomplete or deleted here are listed as skipped,
never sent. `--out -` writes the tar to stdout (the summary goes to stderr).
A file already at `--out` is asked about before it is replaced; without a
terminal only an earlier bundle is replaced, anything else needs `--yes`.

On the other side, `mmw site apply to-elm.tar` merges it as above: its
repositories take the points, `--deploy LABEL` adds one it lacks, and each
point's `Release` is checked against its digest — one that doesn't match is
refused on its own. The other side needs an mmw that reads points (this
version or later): an older one stops at the bundle's header, before writing
anything — update it there first (use `mmw bundle --installer` on the connected side). In
the TUI, Bundles → **Send history…** (**x**) opens **Export to another network**:
the network (those sent to before, or a new one), the repositories, what
goes, and what that would send — then it runs in Activity.

### Updates to mmw itself

The far side never checks a network: its newer mmw is the installer file
that travels next to a bundle. A transfer includes it whenever the
connected side's mmw is newer than the last one sent to that network.

When you apply a bundle with a newer `mmw-<version>-<arch>.tar` next to
it, mmw asks first ("Update now?" in the TUI, `[Y/n]` in a terminal). Yes
updates **every machine of the mirror** — each ssh root, then this one —
restarts, and carries on applying the same bundle with the new mmw. If any
root can't take it (no installer for its architecture next to the bundle,
or it can't be reached), nothing is updated and the message says which.

Without applying anything, update from the installer next to a bundle (or
from the installer itself) — the same every-machine-or-none update:

```bash
mmw site update /media/drive/oak-20261031T101500Z.tar     # or …/mmw-1.6.0-x86_64.tar; --yes to skip asking
```

With nothing newer there it says so (*no newer mmw next to … — this is mmw
1.5.9, …; nothing was changed*) and changes nothing. In the TUI: Settings →
**Update mmw…** picks the bundle or installer, asks, and runs the update in
Activity; mmw then starts again.

- A root over ssh that can't be reached is named first, with why: updating
  without it leaves it on its older mmw, which this one won't use until it
  is updated too (`mmw site open HOST:/PATH --install …`, or the TUI's
  offer, once it's back). You choose — "Update anyway" in the TUI; the
  usual question (or `--yes`) on the command line. A root that is only an
  unmounted folder here doesn't count: it runs no mmw of its own.
- A new major version (1.x → 2.x) warns that it may change how mmw works
  and defaults to No.
- No is asked again next time.
- `MMW_NO_UPDATE_CHECK=1` turns the offer off (cron, scripts).
- Older installs stay in place next to the new one.

Bundles made before the installer existed carried mmw's runtime inside
them: it is ignored, with the note "this bundle carries an mmw runtime —
ignored; install mmw from its installer file", and the content applies as
usual.

## Serve another point

```bash
mmw site history debian                    # each suite's points; ▶ is served
mmw site diff debian 2026-10-28            # the packages that point changed in the next one
mmw site history debian --package openssl  # when each openssl version arrived
mmw site serve debian 2026-10-28           # each suite as it was that day (asks; --yes to skip)
mmw site serve debian 3f9a1c --track bookworm   # one point, by its digest
mmw site status                            # what each repository serves: current, pinned or held
```

A point is named by its date (`28oct`, `oct 28`, `28 October`, `28/10` — day
first — or `2026-10-28`), the start of a stamp (`20261028T09`), its bundle's
label, the point's own name (`mmw history label` on the connected side,
`mmw site label` here), or six or more characters of its digest
(`mmw site history` shows them). A date means **as of** that day: each suite's newest point dated on
or before it. A day and month alone means the most recent one, up to today.
Dates are the upstream `Release`'s own, in UTC (a point without one is
dated by the bundle that brought it). `--track SUITE` limits it to one
suite.

`mmw site diff REPO A [B]` lists the packages added (`+`), upgraded (`~`),
downgraded (`↓`) and removed (`−`) between two kept points, read from their
Packages indexes; B defaults to the next kept point after A. In the TUI,
**Changes** under the history shows what the selected point changed since
the one before it, and **Compare with…** (`W`, under More…) compares it with
any other point of its suite. Applying a bundle says what it brings each suite
("brings 37 upgrades, 3 new packages") before you confirm.

`mmw site history REPO --package NAME` shows when each version of a package
arrived: a line per kept point where its version changed
(`openssl  3.0.2-0ubuntu1.18  jammy-updates 2026-10-01`), and `removed`
where it left. A point whose files aren't all here is skipped. In the TUI,
Find (`/`, under More…) narrows the history to those points, each with the
version it arrived at; Esc shows every point again.

`mmw site history` (and the TUI's history table) leads each point with what
it changed since the kept point before it in its suite — `+3 ~37 −1` is 3
new packages, 37 upgraded, 1 removed (`↓N` when some went down) — and, when
that day's dated tree is built, the `sources.list` line that pins a client
to it:

```
jammy
▶ 2026-11-03 00:00:00 UTC  9c41e2  +0 ~1 −0       4.6 KB  serving
    deb https://deb.example.org/ubuntu/@2026-11-03 jammy main
  2026-11-02 00:00:00 UTC  51ab07  +1 ~1 −1       4.5 KB  previous
    deb https://deb.example.org/ubuntu/@2026-11-02 jammy main
```

The TUI shows the selected point's line under the table, and a **Covers**
column when a suite's points don't all cover the same architectures and
components.

When the point is past its Release's `Valid-Until`, serving it says that apt will
refuse it unless its `sources.list` line says `[check-valid-until=no]`.

Serving a point **pins** its suite there: later bundles store newer points
without serving them. Other suites of the same repository keep moving.
`mmw site forward debian` (or `--all`) clears the pins and serves each
suite's newest; `mmw site apply … --forward debian` (or `--forward-all`) does
it as a bundle lands. `mmw site hold debian` holds a whole repository: bundles
store its points but switch nothing.

To put the whole mirror back to how it was after one bundle:

```bash
mmw site serve-bundle 28oct     # every suite at its newest point that had arrived with that bundle
```

- A repository that bundle didn't change keeps what it had from before it.
- One that first arrived later, or whose point from then has since been
  deleted, is left as it is, and the list says which.
- A root that isn't here is named, and its repositories are left as they are.
- It lists each change and asks first (`--yes` to skip). The TUI's **As of…**
  (**b**) does the same.

What it moves is pinned there until you forward it. If one switch fails
part-way (a lock, an ssh root dropping), the ones before it stay switched,
and the error says which were served and which were not.

Switching only touches the files that differ, packages first, indexes
next, release files last, removals after — a client mid-`apt update` never
sees an index naming a file that is not there. A switch cut short (power,
Ctrl-C) is finished by the next `mmw site` command.

## Combining slices

A point is one upstream `Release` with the part of it this mirror holds —
some architectures and components. `mmw site history` says each point's
slice, and when an older point has one the newest lacks:

```
stable
▶ 2026-11-02 00:00:00 UTC  9c41e2   …  serving
    amd64 · main
  2026-11-01 00:00:00 UTC  51ab07   …  previous
    arm64 · main · has arm64; the newest doesn't
```

Two networks sending the same `Release` with different slices merge into one
fuller point by themselves — upstream's signature still covers every file.
Points from different days are separate, and the newest is served: with two
networks taking turns, what only the other one sends goes. The apply and
`mmw site status` say so. Keep such a suite combined instead:

```bash
mmw site signing-key generate site          # once, if this mirror has no key yet
mmw site combine debian --track bookworm --key site
```

From then on, each architecture and component of the suite comes from the
newest day that has it. Every apply brings that up to date before anything
switches, so a client sees no gap. What to know:

- **Whose signature.** A day that lacks a slice needs a `Release` upstream never
  signed: mmw writes it and signs it with the key, which it serves beside the
  repository at `mmw-keys/site.gpg`. Clients need that key. A day that has every
  slice is served as it came, with upstream's signature: clients keep upstream's
  key too (`signed-by=` takes a keyring holding both).
- **What is kept** is what each network's newest point has. Name days to take
  what those have (`mmw site combine debian 2026-11-01 2026-11-02 --track
  bookworm --key site`), or say it: `--arch`, `--component`, repeatable.
- **How old each slice is** stands in `mmw site status` and `mmw site combine
  --list`: `amd64 2026-11-23 · arm64 2026-11-02, 21 days behind`. Look at it: a
  network that stopped sending no longer gets its security updates.
- **When it can't be made** — the key is gone, a file is missing, the disk is
  full — what was combined last goes on being served. The apply says why, and so
  does the status until it is mended. The next apply tries again, or do it now:
  `mmw site combine debian --again`.
- A pin, a hold and a lag work as ever: the combined point waits, as any new
  point does.
- Its points are in the history as "combined from …", dated as the newest day
  they hold, with a dated URL like any other. A date names the combined point of
  that day; the ones it was made from go by their digest. Clean up counts a day
  once, and keeps what the next bundle builds on.
- The combined `Release` has no `Valid-Until` (it is mmw's) and no by-hash
  (clients set to `Acquire::By-Hash "force"` need it off). A flat repository is
  one slice: there is nothing to combine.

To change what is kept, or the key, give the new list:
`mmw site combine debian --arch amd64 --arch arm64 --arch riscv64`. To serve the
newest point again: `mmw site combine debian --stop`. mmw says first what each
changes for clients, and asks (`--yes` to skip).

### PyPI and VS Code from several networks

Each is one timeline, so there too the newest bundle's packages replace the
other network's. Merge them:

```bash
mmw site combine pypi          # each network's newest point, and every one from now on
mmw site combine vscode
```

- Every package any network sent is served, bundle after bundle. The merge only
  grows. A package leaves when you block it, or when you start the merge again
  from the newest points: the same command once more. Give dates to start from
  those points instead.
- Of a file that several points name, the newest of them says everything:
  whether it is yanked, which Python it needs. A bundle that arrives late never
  undoes that. Two files of one name: the newer point's is served, and said once.
- VS Code: extension versions are united per platform, and the newest point names
  the latest build. An extension on the newest malicious list leaves the merge at
  once, and the apply says so.
- **Block** a package with `mmw site combine pypi --block NAME` (VS Code:
  `PUBLISHER.NAME`). It goes from the pages and the files at once, and stays out
  when a bundle brings it, until `--unblock NAME`. The dated URLs of earlier days
  still have it; delete those points if they must not.
- Your own wheels (`mmw site packages`) stay on top of the merge.

In the TUI, **j** (Combine…) on a repository shows what it keeps, with Save,
Reapply and Stop, and Start again for PyPI and VS Code; **B** blocks a package.
All of it works on a root reached over ssh too, with that root's own key.

The combination goes along when a repository moves to another root (bring the
signing key there too) or is merged into another. `mmw site bundle` sends its
points as it sends any other, not the wish to keep combining. A suite combined by
mmw 1.5 was combined once: run the command again to keep it up.

## Adopting existing trees

APT mirrors made before mmw — apt-mirror'd, rsync'd, debmirror'd, copied
off a drive — can be taken over without downloading anything again, and
without a bundle.

### The mirror you have becomes an mmw mirror, in place

On a machine with no mirror yet, point adopt at the mirror folder:

```bash
mmw site adopt /srv/mirror --dry-run     # what's there, checked; nothing written
mmw site adopt /srv/mirror --yes         # /srv/mirror is now an mmw mirror
```

```
Found 1 tree of Debian bookworm:
  /srv/mirror/deb.debian.org/debian  bookworm 2026-11-30
→ a new repository served at https://deb.debian.org/debian/ (…) — in place, served where it is
/srv/mirror is now an mmw mirror (no network yet: the first bundle applied here claims it)
/srv/mirror is served where it is — nothing was moved or copied
```

- A tree kept under its host (`/srv/mirror/deb.debian.org/debian`, as
  apt-mirror lays them out) is served at that host and path, where it
  already is: the files stay put, linked into the store beside them. A tree
  that isn't under a host name needs `--as HOST/PATH`; it is then linked
  into `/srv/mirror/HOST/PATH` (hardlinks — no extra space).
- Several copies of one suite in the folder become points of one repository,
  served where the newest is; the other copies are left alone.
- A folder that is a link to another disk isn't followed (a root is one
  filesystem): adopt says so, and the command that adopts it where it is.
- mmw writes the mirror's `nginx/` (`mirror.conf`, `compose.yaml`) for the
  hosts adopted; `mmw site ca make` and `mmw site certs` turn HTTPS on.
  Everything in `mmw site` — status, history, serve, hold, clean, verify,
  signing keys, local packages, sending history with `mmw site bundle` —
  works on it from then on. No bundle is ever needed.
- The mirror belongs to no network until a bundle is applied there: that
  bundle's network claims it, and its repositories join the ones adopted
  (matched by content).
- In the TUI, with no mirror yet, Repositories offers **Adopt a mirror you
  have…**: the folder, **Look**, **Adopt**.
- A tree served in place is never offered by `mmw site adopted --remove`:
  it is what's served.

### Into a mirror you already have

```bash
mmw site adopt /srv/www --as deb.debian.org/debian --dry-run   # what's there, checked
mmw site adopt /srv/www --as deb.debian.org/debian --yes
```

```
Found 3 trees of Debian bookworm:
  /srv/www/debian            bookworm 2025-06-14
  /srv/www/debian-new        bookworm 2025-12-02
  /data/bookworm-mirror      bookworm 2026-03-30
→ a new repository served at https://deb.debian.org/debian/
```

- Every archive root under the path is found (a `dists/*/Release`, or a
  flat repository's `Release` beside its `Packages`) and grouped by suite.
  A suite this mirror already has goes to that repository (`--repo LABEL`
  picks one); a new one needs `--as HOST/PATH`, where it is served.
- Each Release's signature is checked with the keys this mirror serves, or
  `--key FILE`. With neither, the trees are adopted anyway and their points
  say "signature not checked" in `mmw site status`; a bad signature is
  adopted too, and says "signature bad". So does a point whose signature the
  connected side found bad: the apply that brings it says so, and
  `mmw site verify --points` lists it.
- Every file is checked against its Release and indexes, and the tree is
  adopted as it is: adopt warns, it doesn't refuse. A mirror apt serves
  happily often holds files apt never reads that don't match (a stale
  compressed index beside the one apt fetches, a Release older than its
  InRelease, a truncated download in the pool). Those suites are adopted
  and their points say "differs from its Release" in `mmw site status` and
  the TUI's repository details, until a bundle brings a clean copy of the
  same Release, which replaces those files. `mmw site verify --points`
  checks every point against its Release. A missing file leaves its suite
  stored incomplete. Files no index names (old pool files, traces, by-hash
  files of earlier Releases) are adopted as they are, and said.
- Files are hardlinked into the root's store when the tree is on the same
  filesystem — adopting terabytes costs hashing time, not disk — and copied
  otherwise, after a space check. Each tree becomes a point of its suite,
  and the newest is served.
- The trees are never changed. Until you remove them, don't edit their
  files in place (hardlinked, an in-place edit would change what is served
  — rsync's default of writing a new file is fine), and stop whatever
  updates them while adopting.
- `mmw site adopted` lists the trees adopted from and what removing each
  frees (only files nothing else holds); `mmw site adopted --remove PATH
  --yes` deletes one — what was adopted from it stays served. Trees adopted
  into a root over ssh are listed as `HOST:/PATH` and removed there.
- Adopted without a key? Once you have it: `mmw site check-signatures
  --key FILE` — each point that verifies stops saying "signature not
  checked". Roots over ssh are checked on their host (the key goes along);
  that host needs this mmw or a newer one.
- In the TUI: Mirror → **Adopt…** (`A`) — Look shows what was found and
  checked, Adopt does it.
- Trees on another machine: `mmw site adopt lnxp005:/srv/www …` (or a
  plain path with `--root lnxp005:/data/mirror`) runs the adopt on that
  host over ssh — it links into the store there, so the trees and the root
  must be on one machine. Its output streams back; `--key FILE` is read
  here and sent along. That host needs mmw installed (`mmw site open
  HOST:/PATH --install mmw-<version>-<arch>.tar`). In the TUI, Mirror → Adopt… on a
  mirror over ssh does the same: the folder is on its host.

### PyPI and VS Code mirrors

`mmw site adopt` also takes the PyPI and VS Code mirrors other tools keep,
as repositories with history, the same way:

```bash
mmw site adopt /srv/bandersnatch --yes     # web/simple and web/packages
mmw site adopt /srv/vscodeoffline --yes    # artifacts/ with extensions/ or installers/
```

- A **bandersnatch** mirror (give its folder, or `web/`) becomes a point of
  the PyPI repository: its files at PyPI's own paths, its pages rebuilt from
  the served simple index (`index.v1_json`, else `index.html`), enriched
  from `web/json`. A `hash-index` layout isn't recognised, and adopt says so.
- A **vscodeoffline** artifacts folder becomes a point of the VS Code
  repository: every extension version and build on disk, the malicious list,
  and the gallery data. Versions the descriptions list but vscodeoffline
  never downloaded are counted in one line, not adopted. An extension that
  the mirror's own malicious list names is left out, and said.
- Several mirrors of one kind in the folder given (two bandersnatch mirrors,
  say) are read as **one** point, so all their packages are served — not one
  point each, of which only the newest would be.
- A file an index names and the folder lacks is left off the pages, and the
  rest is served; adopt says how many. Put it back and adopt again to serve it.
- Files that differ from their index are adopted and marked; links inside
  the tree are never followed. A top folder that is a link (`web/packages`
  on another disk) is followed as part of the mirror, and adopt says where
  it points.
- If another root of this mirror already serves PyPI or VS Code, the point
  joins that repository there — never a second copy.

### A far side apply.py manages

A tree `apply.py` keeps (it holds `.mmw/manifest.jsonl`, every file it
serves) converts to mmw where it is, without a full bundle:

```bash
mmw site adopt /srv/www --dry-run
mmw site adopt /srv/www --yes        # it becomes a root of an mmw mirror
```

Every file is checked against that manifest and linked into a store beside
it; served files stay exactly as they are. Each APT repository is found by
its `dists/`; everything else (VS Code, PyPI, keys, nginx) is kept as the
network's files. The network's next bundle names the repositories, carries only what
the far side didn't have, and from then on this is an mmw mirror like any
other. (`--root` adopts the tree into another mirror instead.)


## More than one root

```bash
mmw site roots                      # the mirror's roots, their hostnames, or MISSING
mmw site open /mnt/nas              # a root this machine hasn't opened yet
mmw site open /mnt/big --new        # an empty folder: another root of this mirror
mmw site move debian big            # a repository, every kept version, to another root
mmw site tidy                       # once nginx is recreated in both: clear the old copy
```

- Each root gets its own `nginx/` (`mirror.conf` for just its hostnames,
  `compose.yaml`, the image). Recreate nginx in each root the command names.
- A hostname is served from one root, so a repository that shares one —
  `deb.debian.org` carries both `debian` and `debian-security` — can't move
  on its own: the whole host moves, every repository on it, and Move says
  so before it asks.
- A move copies every kept version's files into the new root first, then
  switches them together; Stop during the copy switches nothing, and
  moving again picks up from what was copied. An interrupted switch just
  runs again. In the TUI (Mirror → **Move…**, **m**) it runs in Activity, as an
  apply does, and Move lists each root with where it is — *on HOST · /path* for
  one over ssh.
  The old root keeps serving its copy until you recreate nginx in both
  roots and run `mmw site tidy`, which asks first (`--yes`: don't): mmw can't
  see whether nginx was recreated.
- If this machine has opened more than one mirror, use `--root PATH`
  to select one by any of its roots on commands that accept it. The TUI asks
  which at the start, and Mirror → More… → **Another mirror…** (`O`) switches.

## Roots over ssh

A root can live on another machine: give its location as
`[user@]host:/path` anywhere a root goes (`--root`, `mmw site open`,
**Add a root…**). The mmw on that host does the root's disk work; this one
streams it only that root's files and shows its progress.

```bash
mmw site open lnxp005:/data/mirror --install mmw-1.3.0-x86_64.tar   # first time: put mmw there
mmw site apply oak.tar --root pypi.org=lnxp005:/data/mirror
```

- **Key-based ssh only, never a prompt.** mmw runs the system `ssh` with
  `BatchMode=yes`. If plain `ssh lnxp005` doesn't get in without a
  password, mmw stops: *lnxp005 needs key-based ssh access for mmw (a
  security requirement) — configure it and try again*.
- **Host keys are yours to accept.** An unknown or changed host key stops
  mmw too; connect once with plain `ssh` to check it.
- **Nothing secret, ever.** mmw never stores, copies, reads, logs or shows a
  private key, a passphrase or a password. Keys stay in your agent and
  `~/.ssh/config` (aliases work).
- **Certificates:** the remote root makes its own key and request; only the
  request comes back to be signed, and only the certificate goes out. The
  CA key never moves.
- The remote account's login shell must be a POSIX shell (sh, bash,
  dash, zsh): mmw quotes every remote command for one. fish and csh are
  untested.
- The remote's mmw must be the same version or newer; `--install` pushes
  the installer over the same ssh. In the TUI (Add root, Open a mirror,
  placing a bundle's hostnames) a machine without mmw, or with an older
  one, gets the offer instead: it finds `mmw-<version>-<arch>.tar` for
  that machine beside a recently applied bundle — or asks for one — and
  installs it as a job in Activity. As soon as it's in, the step that
  needed it carries on where you started it (the root is added, the
  mirror opened, the hostname placed) — no need to Close the job first.
  A host that can't be reached shows as
  MISSING (*can't reach lnxp005*) and its hostnames are held back.
  Commands over the whole mirror (`verify`, `forward --all`, `clean`,
  `settings`, `tidy`, `space`, `bundle`, …) go on with the other roots and
  name the one they left out; `verify` then exits 1. When it is the
  mirror's only root, `mmw site apply` stops and says so. It starts a new
  mirror only when you name a folder with `--root`.
- `HOST:~/mirror` is the home folder of the user you log in as; a relative
  path starts there too.
- **Moves and bundles** send all their files over one connection each way,
  so many small files take no longer than one large one.
- **When the connection drops**, mmw says whether anything can have
  changed. A drop before the switch changes nothing; one during it says so,
  and applying the bundle again finishes. When a network dies silently, the
  run on the host ends itself after five minutes and lets go of the lock.
- **Carried signing keys** (`carry_keys`) are never sent over ssh. The
  apply names each one the host lacks; import it there with `mmw site
  signing-key import NAME --file KEY`.

## HTTPS

The far side makes its own keys: an mmw network's bundles never carry a
private key. Point the site at your CA (or make one), then sign:

```bash
mmw site ca load --cert /root/site-ca/ca.crt --key /root/site-ca/ca.key   # recorded on this machine
mmw site ca make --out /root/site-ca --name "Lab CA" [--encrypt]   # no CA yet
mmw site certs                       # every root: key, request, certificate, HTTPS on
```

In the TUI, Serving → **Sign certificates** (**c**) signs the same way; with no CA on this
machine yet it offers to load the mirror's existing one (its `.crt` and
`.key`) or make a new one, with an optional passphrase, first. Under More…,
**Sign certificates with…** (**w**) sets how long they are valid, re-signs good
ones and collects them in a folder (`--days`, `--force`, `--out`), and
**Another CA…** (**a**) loads or makes another, also when the files of the one
there was are gone.

- mmw records **where** the CA is, nothing more: the key is never copied
  and its passphrase never kept — it is asked for each time (or read from
  `MMW_CA_PASSPHRASE`).
- Each root gets one certificate for exactly the hostnames its nginx serves,
  in `{root}/.mmw/tls/` (key 0600, directory 0700). A certificate that still
  fits, covers every hostname and isn't expiring within 30 days is kept;
  `--force` re-signs. The key is never regenerated.
- HTTPS turns on in a root's nginx only once its certificate fits its key;
  plain HTTP never stops. Recreate nginx in the roots the command names.
- An apply or a move says which root's certificate doesn't cover what it
  serves, or which root has none yet; `mmw site certs` puts it right. In
  the TUI, Serving → **c** signs.
- `mmw site roots` (and Serving in the TUI) says each root's HTTPS:
  *signed by Lab CA, until 2028-11-30*; *expiring 2026-12-20* within 30
  days, or *expired 2026-12-01* — both with *re-sign: mmw site certs*; *off*
  when there is no certificate (plain HTTP only); or *certificate
  unreadable: …* with why.
- Changing CA re-signs every root on the next `mmw site certs`, also when the
  new CA has the old one's name; until then `mmw site roots` and Serving say
  that a root's certificate is from another CA. A key an
  older bundle carried over (made on the connected side) is replaced once
  with one made here.

## Your own packages here

A site can add `.deb`s to a repository it serves — say, a build made on this
side into the Ubuntu mirror. The stored points stay exactly what bundles
brought (every later delta still applies); what is served is the point
**plus** the site's local packages, rebuilt for whichever point is served:
applying a bundle, serving an old point and forwarding all keep them.

```bash
mmw site signing-key generate site                    # or import one, or use a carried key
mmw site packages add ./tool_1.0_amd64.deb --repo ubuntu-archive --resign site
mmw site sources-file ubuntu-archive                  # what clients here install
```

`--unsigned` serves it unsigned instead — unsafe; clients need `[trusted=yes]`.
`mmw site packages list|remove|signing` change them later; each change serves
the repository again at once. If a bundle arrives while the layer cannot be
signed (no key here yet), the new version is stored and the repository keeps
serving what it served, **held**, with the reason in `mmw site status` and the
TUI; import or generate the key (or choose unsigned) and it goes on to the
newest version by itself — on the next `mmw site packages` change or apply,
or `mmw site forward` now. `serve` says so (exit 1) when a layer holds it.
Moving a repository to another root (`mmw site move`) takes its local
packages along; the new root needs the signing key too. In the TUI: `k` on a
repository (Repositories), `K` in Serving for a root's signing keys.

### Wheels and sdists: a wheelhouse

Python packages brought over by hand go into the PyPI mirror the same way —
point mmw at the files, or at a wheelhouse folder (searched all the way down):

```bash
mmw site packages add ./wheelhouse            # wheels and sdists alone go to PyPI
mmw site packages list
mmw site packages remove extra-1.0-py3-none-any.whl --repo pypi
```

They are served at PyPI's own paths, so `pip install` and lockfiles with
hashes work as they would upstream, and every later bundle, hold, roll back
and forward keeps them — no signing step, PyPI has none. A site with no PyPI
mirror gets one from the first wheelhouse, and a machine with no mirror at all
gets that too — name an empty folder for it:

```bash
mmw site packages add ./wheelhouse --root /srv/mirror
```

No bundle is needed: the first one applied there claims the mirror, and the
wheels stay served. Clients see only the packages in the wheelhouse, so bring
their dependencies too. pip and uv want HTTPS (`mmw site ca make`, `mmw site
certs`), and the serving host needs the `nginx:latest` image, which otherwise
comes with a bundle. In the TUI, Repositories with no mirror yet offers **New
PyPI mirror from a folder…**. A bundle that brings PyPI later
joins it, with the wheels still on top. Anything in the folder that is not a
wheel or sdist is skipped, one warning each. A file named like one the mirror
already serves is never listed in its place: identical, it is *already
served*; different, the mirror's stays on the project's page, with a warning.
Debs and wheels in one call need `--repo`. In the TUI: `k` on PyPI
(Repositories), or **New PyPI mirror from a folder…** (`P`, under More…) when
there is none yet.

### Keys from the connected side

A network can carry signing keys across:
`carry_keys = ["tools"]` (or the network editor's *Carry signing keys*) puts
those keys' **private** parts in every bundle — anyone holding a bundle can then
sign as you, so it is opt-in per key. `mmw site apply` imports them before
anything switches; a key of the same name but a different fingerprint already
here is kept and said.

## Another mmw instance's network

Folder repositories you keep on this side live in an ordinary mmw instance —
`mmw init`, `mmw add local …`, `mmw sync` — kept current by hand, cron or CI.
The site serves its network without that instance running and without writing
to it:

```bash
mmw site local add /srv/our-repos -n local
mmw site local list                                   # the instances this site serves
mmw site local update                                 # after each sync there; `u` in the TUI
mmw site local remove local                           # stop bringing it in: what it brought stays served
```

In the TUI, Mirror → **Local instances…** (**i**) lists them and adds one (its
directory, holding its `mmw.toml`; a folder that isn't one is refused, as the
command does), removes one (it asks first) or updates them all, as a job in
Activity. Each root keeps its own list: with more than one root on this
machine it asks whose first, as `--root` says on the command line.

The instance's pool is read SQLite-immutable (no locks: fine on a network
share) and skipped while its `-wal` is not empty — its sync still running, or
not closed cleanly. Unchanged repositories store nothing new. Its hostnames get
`nginx/local-{network}.conf` (nginx loads every file of its conf.d); its keys
are served at `/mmw-keys/`. A repository the connected side's bundles already
serve here cannot also come from a local instance (its versions would fork).

## Space and history

```bash
mmw site space                  # each point's size, and what deleting it frees
mmw site delete debian 2026-09-01 --track bookworm   # its files go; its record stays
mmw site label debian 2026-10-28 golden-q4           # a name: kept whatever the setting
mmw site label debian golden-q4 --clear              # the name off again
mmw site settings               # what is kept, and what each choice would free
mmw site settings --keep 10     # the newest 10 points per suite (or: all, or an age: 90d)
mmw site keep debian --track bookworm all            # one suite keeps everything
mmw site clean --dry-run        # what Clean up would delete, and what each frees
mmw site clean --yes
```

History is kept because old builds need old packages. Each suite keeps
every point by default; `--keep` changes it for the whole mirror, and
`mmw site keep` for one suite (`default` goes back to the mirror's).
Nothing is deleted on its own: Clean up (`mmw site clean`, or `C` in the
TUI) does it after saying what goes and what each point frees — or, with
`mmw site settings --auto-clean`, after each apply.

"Frees" counts only files no other kept point uses: consecutive points share
most of theirs. A deleted point stays in the history as a record (it can be
filled back in by a later bundle). Never deleted, by hand or by Clean up:
a point that is pinned, the one each suite served before its current one
(kept for rolling back), or one a switch is part-way through. The point
being served can be deleted by hand — it warns, names what that suite then
serves, and needs `--yes`. So can the newest point each network of a mirror
fed by several sent: Clean up keeps it, because that network's next bundle
brings only what is new since. Deleted, that network has to send a full bundle.

A labelled point (`mmw site label REPO POINT NAME [--track S]`, or Label… in
the TUI's More…) is kept by Clean up whatever the setting, and deleting it by
hand warns and needs `--yes`; `mmw site serve REPO NAME` serves it. A suite's
name is on one point: naming another the same moves it. Names given on the
connected side (`mmw history label`) arrive with the next bundle and win over
one given here, a cleared name included.

### Serving with a lag

```bash
mmw site settings --lag 7d                    # every suite serves its newest point at least a week old
mmw site lag debian --track bookworm none     # this suite serves its newest, whatever the mirror's lag
mmw site lag debian --track bookworm default  # back to the mirror's
mmw site settings --lag none
```

A test network takes each new point as it arrives; production can run a
week behind it, from the same bundles. With a lag, each suite serves its
newest complete point dated at least that long ago. When none is old enough
yet, the suite keeps what it serves — or, serving nothing yet, serves its
oldest point. Time alone moves it on: the next apply, or the next status
(`mmw site status`, or the TUI's refresh), serves the newest point old
enough by then. A pinned suite and a held repository stay where they are;
`mmw site status` says how far behind a lagging repository serves.

## Dated URLs

Every point a suite keeps is also served, read-only, at a dated path beside
the live one, as snapshot.debian.org does:

```
http://deb.debian.org/debian/                 live: what each suite serves now
http://deb.debian.org/debian/@2026-06-14/     that day: each suite as it was then
```

Pin a build's `sources.list` to the dated URL and it gets exactly what
existed that day, whatever the live tree moves to:

```
deb http://deb.debian.org/debian/@2026-06-14 bookworm main
```

The trees are hardlinks into the store — inodes, not bytes — built when a
point arrives and removed when Clean up deletes it. `mmw site status` lists
each repository's first and last dated URL. A dated tree's `Release` is
that day's own, so signatures verify, but an old one's `Valid-Until` may have
passed: clients pinned to it need `Acquire::Check-Valid-Until "false";` (or
`[check-valid-until=no]` in that sources line). `mmw site status` says how
many dated trees that is.
`mmw site settings --no-dated` removes them all; `--dated` builds them again.

## Checking it

```bash
mmw site verify                 # hashes every served file; exit 4 on a mismatch
```

`mmw site verify --repair` puts wrong or missing files back from the store,
and makes PyPI's pages again where a stopped command left them half written.

Never edit a served file in place: most are hardlinks into the store, and
an edit would change every copy. nginx's generated files are the exception
(they are written fresh) but are still replaced by the next bundle — keep
your own deployment copy outside the root, as [airgap.md](airgap.md) says.

## The TUI

```bash
mmw site manage
```

It has the same shape as `mmw manage`: a sidebar of sections (a tab strip
on a narrow terminal), each with its number key, **?** for the keys of the
page you're on and **q** to quit — which asks first while a job runs.
Every section works with no mirror yet, with a mirror you adopted (no
network, no bundle ever applied) and with one a bundle made.

- **1 Repositories** — a card for every repository the site serves: the
  date it serves, current, pinned or held (and "newer stored" when it is
  behind), its root, size and points kept. Beside it, the selected
  repository in full (its root, what each suite serves, what old points
  would free, https, the last apply) and its history: each suite's heading,
  then its points newest first, the served one marked ▶ (also *previous*,
  *pinned*, *incomplete*, or *stub* for a deleted one), with Serve, Forward,
  Hold, Changes and Delete under them. **Enter** on a point serves it
  (pinning its suite, after a confirmation saying what changes), **f**
  forwards, **h** holds, **d** deletes a point, **w** shows what it changed.
  Under More…: **D** serves the whole repository, every suite, as it was on a
  date, **F** forwards every held or pinned repository, **C** cleans up (after saying what each point frees), **j**
  keeps a suite, PyPI or VS Code combined from what several networks send, **B**
  blocks a package of the last two, **M** merges a
  repository into another, **k** its local packages, **e** the selected
  suite's own settings (its keep and lag), **l** labels a point, **W** compares
  any two points of a suite, **/**
  finds a package, **ctrl+r** refreshes.
  With no mirror yet, in place of the list: **Adopt a mirror you have…**,
  **Apply a bundle…** and **Open a mirror…**.
- **2 Bundles** — every bundle applied here: when it was made, the network
  it is from, its label and how many repositories it brought something new of. **a** applies one (a bundle from
  another network asks first which of its repositories this mirror doesn't
  hold to deploy), **b** serves the whole mirror as of one, **x** sends this
  mirror's history to another network.
- **3 Mirror** — each root: where it is, the hostnames it serves, its free
  space, or MISSING and why; under it, what the kept points take. **A**
  adopts trees mmw didn't make, **r** adds a root (an empty folder or
  `host:/path` becomes a new root of this mirror), **m** moves a repository
  to another root, **v** verifies every served file (and offers to repair
  what is wrong), **Local instances…** (**i**) the other mmw instances it
  serves — list, add, remove, update; under More…, **o** the trees adopted
  from (and removes one), **t** tidies, **g** checks the signatures of points
  adopted without a key, **B** breaks a lock a run that is gone left, **O**
  shows another mirror this machine has opened.
- **4 Serving** — per root, what `mmw site roots` says: its hostnames, when
  its `nginx/` setup last changed (mmw can't see the container: recreate
  nginx if it hasn't been since) and its HTTPS, in the words `mmw site
  roots` uses; then the CA.
  **c** signs certificates (setting up a CA first if there is none), **K**
  a root's signing keys; under More…, **w** signs with other settings, **a**
  loads or makes another CA, **u** brings in the local mmw
  instances it serves (a job in Activity).
- **5 Activity** — the long jobs: applying, adopting, verifying and
  repairing, moving, tidying, cleaning up, deleting, combining, serving as
  of a bundle, sending history, updating local instances, updating mmw,
  installing mmw over ssh. Starting one
  switches here. You can switch to another section while it runs — the
  sidebar's Activity link shows how far it has got — and come back to it.
  One runs at a time: a second is refused while one runs. Stop asks first
  and says what it keeps. Close shows the jobs done this session.
- **6 Settings** (also **s**) — what the mirror keeps (and what each choice
  would free), the lag, Clean up after each apply, dated URLs; and which
  mmw this is, with **Update mmw…** (`mmw site update`: from the installer
  next to a bundle, as a job in Activity).

Applying from the TUI: in Bundles, pick the bundle (a `.tar` or a stage
directory; the last one is chosen already), review it — every repository it
changes, ticked unless held; unticking one stores its new version and holds
it — then Apply. It runs in Activity: the read rate and each repository
switching. Stop keeps every repository already switched; the rest keep
serving what they did, their new points stored and held until you forward
them. The end says what was done — what was switched, and what Stop held —
and what needs a person, such as recreating nginx.

## One operator at a time

Commands that change a root take the lock in its `.mmw/`. A second one says
who holds it; `--break-lock` clears a lock a dead run left behind. The TUI
offers **Break lock** where the lock refuses something and its run isn't
known to be working, and in Mirror → More… at any time.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | done |
| 1 | a bad argument (an unknown repository or version) |
| 2 | an unsafe or damaged bundle — copy it again, or bundle again |
| 3 | a repository was refused: its new version needs files this site doesn't have |
| 4 | `verify` found a mismatch |
| 5 | the lock is held, the bundle was made for apply.py, truncated or compressed |
