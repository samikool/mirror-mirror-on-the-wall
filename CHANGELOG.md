# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project aims
to follow [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [1.5.15]

An audit of all of mmw, on both sides: more than a hundred faults found and fixed, several of them about lost data or security. New: a
repository that several networks send can be kept combined, and the command line and the TUI can each do all the other can.

**After updating:**

- **Don't run `mmw prune` with an older mmw** on a pool that holds PyPI or VS Code: it deletes their history and files. What it deleted,
  the next `mmw sync` downloads again; the history is gone.
- Update the far side too, and run `mmw site verify` there once. It finds a mirror whose private keys were served (an archive's own
  folder adopted twice), files nginx can't read, and PyPI pages left half written, and says what to do.
- Look at each network's repositories (`mmw network list`). One you once opened in Edit and saved unchanged may have stopped following
  repositories you added later.

[Upgrading](docs/upgrading.md#updating-to-1515) has the rest.

### Added

- What only the TUI could do has commands: `mmw network list | add | edit | remove`, `mmw source list | edit | remove | check`,
  `mmw settings`, `mmw wipe`, and `mmw init --quiet`, which writes an `mmw.toml` without the TUI.
- `mmw sync`, `mmw dry-run` and `mmw retry-failed` take `--repo` (repeatable) for only some repositories.
- `mmw add` takes `--key`, `--key-url` and `--deb-src` for an APT repository, and `--check` for PyPI and VS Code: whether the
  requirements resolve, whether the extension ids exist, with nothing written.
- **TUI, Networks:** publish, dry-run or transfer every network in one go; sign certificates with your CA, for one network or all;
  write a transfer elsewhere this time; write mmw's installer on its own.
- **TUI, Sources:** a dry run of a sync; retry or only count missing PyPI and VS Code files, of one network too; the packages of a
  folder repository, to add or remove; the key group while adding; VS Code extension ids from a file.
- **TUI:** Compare with… in the history, on both sides, for any two points of a suite; signing keys export their private half too,
  and save to a file; Move… lets you name the database file.
- **Far side, TUI:** Another mirror…, for a machine that has opened several (`mmw site manage` asks which, it refused before);
  serve a whole repository as of a date; forward every held repository; sign certificates for another time than two years, again, or
  collected in a folder; Another CA…; the new CA's name; adopt into a root or repository you name; Clean up lists every point.
- **Far side:** `mmw site apply --hold REPO` stores a repository's new points and keeps serving the old ones.
  `mmw site open PATH --new` makes an empty folder another root of the mirror.
- **Far side: a repository several networks send can be kept combined.** The newest point wins as before, so what only the
  other network has stops being served; `mmw site combine` now serves both, and keeps doing so with every bundle.
  An APT suite: each architecture and component from the newest day that has it, signed with a site key where no single day has
  them all. PyPI and VS Code: every package any network sent, the newest word on each file, and `--block NAME` for what must
  not be served. `mmw site status` says how far each part is behind. Reapply with `--again`, end it with `--stop`, see
  all with `--list`; in the TUI, Combine… and Block a package….

### Changed

- `mmw site combine REPO DAY DAY --track SUITE --key KEY` keeps the suite combined from then on. It did so once, until the next
  bundle. What an older mmw combined stays as it was: run it again to keep it up.
- Your comments, order and layout in `mmw.toml` stay when mmw or the TUI saves it. Every save used to drop them.
- Messages, reviews and bundles call a suite by its name in `sources.list`: `bookworm`, not `oldstable`, a name that moves to
  another suite with each Debian release. `--track` and `--suite` still take both.
- `mmw merge` and Merge into… take APT repositories only. Others ended in a traceback.
- **Exit codes and refusals a script may meet:** `mmw site check-signatures` exits 1 when a signature doesn't verify, and `mmw site
  verify` when a root of the mirror can't be reached. `mmw publish` and `mmw sync` without a terminal need `--quiet`; they used to
  hang. A plain 403 for `InRelease` fails that suite (S3's answer for a missing file doesn't).

### Security

- **Far side:** adopting an archive a second time, where the archive's own folder is the mirror's root, no
  longer serves the mirror's private `.mmw` folder (signing keys, TLS key, database). The generated nginx setup now
  refuses `.mmw` everywhere. If you adopted such a folder twice, run `mmw site verify`: it names the point to delete
  and says to replace the keys.
- A PyPI release that is yanked, or deleted from PyPI, reaches the far side with the next bundle. When no
  file came or went, `mmw bundle` said "nothing to send" and the far side went on offering it as good; `--full` sent the
  old pages too. A yank is now its own point in `mmw history`. If a far side already has yanked releases, the next bundle
  sends its pages once more, not its packages.
- When VS Code's list of malicious extensions can't be read, sync filters by the last good list and exits 1.
  It filtered nothing and exited 0, so known malware came in. A login page is no longer published as the list.
- An `InRelease`, `Release` or `Release.gpg` that upstream fails to send for a moment fails that suite, which
  stays as it was. It was published unsigned, or half signed. This also holds for flat repositories and past points.
- Signatures are checked on Debian 13 too, with `sqv` where there is no `gpgv`. A signature that couldn't be
  checked is now marked on the point: `mmw history`, `mmw verify --points` and the bundle say so, not only the first sync.
- A bad upstream signature stays visible. The TUI's Sync page and its card keep the warning, in yellow, and
  the Publish form and result show it; `mmw publish` says it every time. On the far side, the apply that brings such a
  point says so, and `mmw site status` and `mmw site verify --points` list it.
- **Far side:** `mmw site check-signatures` and `mmw site adopted` work for roots over ssh, also in the TUI. They
  said there was nothing to check, or no adopted trees left. `check-signatures` now exits 1 when a signature doesn't
  verify or a root can't be asked, and a point found tampered with is marked bad.
- **Far side:** a new CA is used even when it has the old one's name. `mmw site certs` kept the old CA's
  certificates; `mmw site roots` and Serving now say when a certificate is from another CA.
- A state that comes back reaches the far side: a PyPI release un-yanked, a VS Code build pulled upstream,
  or a selection put back as it was. The far side stayed on the state in between. It is now a new point in `mmw history`.
- Python 3.9 targets get releases that leave out only early patch releases, such as cryptography 44 and later
  (`!=3.9.0,!=3.9.1`). They were passed over without a word. Dependencies that only later patch releases need come too.
  The same holds for every Python version and for requirements lists.
- A VS Code extension is checked against the SHA-256 the Marketplace states. An empty answer, a login page or
  part of a file was kept as the extension for good. The next sync replaces packages stored wrong.
- **Far side:** adopting a vscodeoffline mirror leaves out extensions its own list calls malicious.

### Fixed

- An architecture that one suite doesn't have, such as riscv64 in Debian bookworm, is left out of that suite, and sync and dry-run
  say so. It failed every sync and kept the whole network from being published.
- `mmw add --keys-dir` and the TUI's key folder find `.pgp` keyrings, as Debian 13 names them. Sources were added without a key.
- A signing key with an end date shows it, and warns 60 days before. Once it has passed, sync says that, not gpg's "Unusable
  secret key".
- Going back to upstream's signature while your own packages are in a repository is refused before it is saved, on both sides. It
  was saved all the same, and every publish failed after that.
- Leaving re-signing for `--unsigned` or `--upstream` no longer fails when Valid-Until was being dropped.
- `mmw update` and the TUI say when nothing was upgraded, and why, such as an mmw installed at a fixed version. They said that
  it was updated, and the TUI offered the same update again and again.
- Certificates are valid for 1 to 36500 days: `mmw site certs --days 0` installed one that had already expired, and a very large
  number was a traceback. `mmw certs --ca` no longer says "not signed yet" just before it signs.
- Tab completes the dates of `mmw history label` and `delete`, and the repositories of `mmw merge` and `mmw site merge`. In zsh, names
  with an apostrophe are completed whole.
- `mmw keep --suite` and Edit source say when the repository has no such suite; a typing error was saved without a word.
- The guides can be followed as printed: the web server step, a mirror a stock Ubuntu client accepts, the cron lines, and starting
  without the wizard (`mmw init --quiet`).
- Sync's signature check works when the key URL's file name has two dots, such as `llvm-snapshot.gpg.key`. It was
  skipped without a word. A key a source names that isn't here is now always said.
- A signature check that can't run (a malformed key, `gpgv` timing out) no longer keeps publish and bundle on the older
  point: sync warns and goes on.
- A key file holding several keys is used and shipped whole, not only its first key.
- A key URL that answers with something else, such as a login page, is reported and never replaces the last good key.
- Packages with `+` in their file name are mirrored from repositories hosted on S3.
- `mmw publish` with `prune` removes a dropped suite's `by-hash` files too. For ones an older mmw left behind, run
  `mmw publish --recheck` once.
- Keys whose names differ after a dot (`release-2.0`, `release-2.1`) no longer overwrite each other. Such a key's
  file now keeps its full name (`postgresql.org.gpg`, before `postgresql.gpg`): check any `signed-by=` that names it.
- Publish and bundle say that a suite's first sync never completed, instead of "no retained repository point matches".
- Adopting a folder again no longer takes in mmw's own dated trees.
- `mmw prune` keeps the history of configured PyPI and VS Code sources. It deleted all of it as "no longer configured".
- Clean up on a far side fed by several networks keeps each network's newest point of a suite, which that network's
  next bundle builds on. The advice for an incomplete point names the right command for another network's bundle.
- A publish killed while making its TLS key no longer leaves an empty key that stops every later publish.
- The far side's keep and lag settings take at most 36500 days. A larger one locked the mirror up; such a mirror opens
  again, and its setting can be changed.
- Past points from snapshot.debian.org and snapshot.ubuntu.com have their signatures checked as well.
- Importing a signing key that Debian 13's apt refuses (short RSA, DSA, brainpool, a SHA-1 self-signature), or will from
  2030-02-01 (RSA 2048), says so, as do `mmw signing-key list`, the Signing keys page and an apply that brings one. A
  renewed key can be imported again under its name.
- A PyPI or VS Code sync that half fails no longer records a point. Publish and bundle shipped the new half with the old
  one, such as an app without the library it needs; they now stay on the last complete point, and sync says so.
- `mmw retry-failed`, and Retry missing in the TUI, record what they complete, so it is published. A full sync was needed.
- VS Code install counts no longer make a point on every sync, so `keep_points = 7` keeps seven states, not seven syncs.
- PyPI lists with only pure-Python packages, or none for one of the targets, can be published and bundled. The same goes
  for VS Code selections with nothing for one of the platforms. They were refused as never synced.
- A network with a folder repository can be bundled again. It failed since 1.5.6 or earlier with "no retained points match".
- The first `mmw publish --as-of` after a key or a container image was added no longer fails with "no longer in the pool".
- Publish and bundle name what a network selects but no sync has brought yet, such as PyPI when it was down during the
  first sync. They left it out without a word.
- Debian source packages belong to their suite. After going back a day, `apt source` got 404s while `mmw site verify` found
  nothing wrong. Points already recorded are repaired on both sides when the new mmw first opens them, and nothing is
  sent again.
- A requirements list may pin a yanked release that has only a source package.
- `mmw verify` counts the files of PyPI mirrors; it always said 0.
- A PyPI list or VS Code selection that leaves nothing to mirror is said as that, with what to do. What was recorded
  before stays published.
- A file PyPI or Microsoft lists but doesn't have (404) holds back new points for one sync only. After that it is left out
  and named, and the newest release, extension version or build that does exist is used. Every sync asks for it again.
- The same goes for a file whose bytes don't match the checksum PyPI or Microsoft states. It held back every new point of its
  source for as long as it was wrong. The wrong bytes are never stored, and a large file isn't downloaded at every sync to see
  whether it has been put right.
- PyPI core metadata that doesn't match its checksum no longer stops a requirements list from updating, or keeps a release
  out: it is left off and named.
- A file that was left out and that PyPI then deletes is no longer named at every sync.
- A PyPI file that never arrived and was then deleted from PyPI is no longer asked for until its retention ends, and a VS
  Code server build that never arrived no longer stops server updates for three releases.
- PyPI releases are no longer missed when PyPI answers with an outdated project page, or once with 404: the page is read
  again at the next sync.
- PyPI pages or dependencies that can't be read make sync exit 1. A release whose dependencies can't be read waits for the
  next sync; it was taken without them, and what only it needed could be dropped.
- An interrupted download goes on only where it stopped, and only if the file is still the same one.
- `prerelease = true` mirrors the newest release beside the prerelease. VS Code couldn't install such an extension.
- A VS Code build that Microsoft pulls is no longer offered as the latest for servers and the CLI, here and on the far side.
- VS Code dependencies are taken for every platform: one still on an older version of an extension gets what that needs.
- A VS Code build the update API stops naming stays in the mirror, with a warning. It was dropped without a word.
- Sync's warnings about what was left out are repeated in its summary, and stay on the unit's card in the TUI.
- VS Code files with escaped characters in their address no longer answer 404.
- `mmw history diff`, `mmw site diff`, both histories, the transfer preview and the apply review say what changed in PyPI
  and VS Code. They always said "no package changes".
- Ctrl-C stops `mmw sync`, `mmw retry-failed`, `mmw sync --dry-run` and `mmw sync --as-of` within a few seconds, also while
  they wait for a server or read PyPI's or the Marketplace's lists. It could take an hour. A second Ctrl-C ends mmw at once.
- One host that answers "try again in an hour" no longer stops the others. What needs it fails, and sync says until when it
  asked to be left alone. The same header on an answer that worked is ignored; it stopped a sync for an hour.
- When an upstream goes away in the middle of a sync, its remaining files fail together after two minutes, in one line. They
  failed one by one, about ten a minute.
- A connection that only drips no longer hangs a sync or `mmw update` for ever.
- A large package arrives over any number of broken connections, and the next sync goes on where this one stopped. More than
  two breaks used to start it from zero every time.
- Broken IPv6 no longer costs a minute per connection.
- Speed and time left are right on slow links, and `mmw sync --quiet` says how a large file is getting on.
- A flat repository without a `Release` file is no longer emptied by a login page, an empty answer or half an index. The sync
  fails, and what was mirrored stays.
- A login page is no longer mirrored as an `extra_files` file, Ubuntu's release upgrader, `meta-release` or one of VS Code's
  lists. The last good copy stays, sync says so and exits 1. The upgrader's files no longer leave the mirror when their
  listing can't be read.
- `mmw add` with `$(ARCH)` no longer adds 22 sources from a login page. Architectures it couldn't ask about are named, and it
  exits 1; the TUI's Add source names them too. Detect no longer takes a login page for an archive.
- An extension the Marketplace leaves out of one answer stays, with a warning; it leaves if the next sync doesn't find it either.
- With suites left blank, a suite that can't be read for a moment is an error, exit 1. It was skipped as empty.
- Connection failures say what is wrong: DNS, connection refused, an untrusted certificate, a login page.
- When an archive republishes during a sync, the packages that came without their index no longer become a "files" point.
- What publish and the far side serve can be read by nginx whatever the umask. With 077, usual on hardened hosts, clients got
  403 for everything. On a far side already hit, `mmw site verify` says so and `--repair` fixes it; on the connected side, run
  `mmw publish --recheck` once.
- A first sync killed while it made the pool's database no longer makes every later `mmw` command fail with "attempt to write a
  readonly database".
- Commands that open the TUI (`mmw publish`, `sync`, `manage`, `init`, `site manage`) say so and exit 2 when there is no
  terminal, and name the option for cron. They hung for good.
- `mmw publish -n NAME` opens the TUI at that network, and `--allow-incomplete` runs headless; both were ignored.
- `~` in a path in `mmw.toml`, Setup or Settings is your home folder. It made a folder named `~`. If you have one, move
  what is in it, or write the path out.
- Setup says when the number of connections isn't one, and it and Settings take at most 1,000. Revert in Settings puts
  "Check for mmw updates" back too.
- Errors in forms, saves and key imports are said in words, without "1 validation error for …" or "[Errno 21]".
- Removing a network with its published files deletes only what mmw put in the publish root, and names what stays. It deleted the
  whole folder, whatever else was in it.
- Another Python under mmw, as after a reinstall, no longer makes a new PyPI point when nothing changed, which then had to be sent
  to the far side.

### Fixed on the far side

- A suite or repository that a network dropped stays served no longer when the apply that dropped it was cut off
  and run again.
- Serving a day whose `Valid-Until` has passed says that apt will refuse it, and what to add to `sources.list`.
- The first `mmw site apply` ends with commands that start nginx as they are, with your folder filled in, and load the
  VS Code gallery's image too. They started it with a placeholder for the folder.
- `mmw site settings --keep N --keep-all` is refused; one of the two was dropped. Importing a file that is no key says so, not
  that it is a public key.
- `mmw site apply --dry-run` and the TUI's review say that a bundle is older than its network's newest one here. Only
  the apply itself did, when it was done.
- When the CA's files are gone, Sign certificates offers to load or make another. The TUI had no way on.
- **Several networks:** a bundle with files missing no longer moves another network's clients back a day. Its
  part waits beside the complete point and joins it when the files come.
- A day stored incomplete, or deleted, is served once a bundle brings it whole. It asked for that same bundle
  again when an earlier one had listed more files, for example before the selection was narrowed.
- `mmw site serve REPO DATE` picks the later of two points made on one day in the same moment.
- Serving an earlier PyPI point after an apply was killed no longer leaves the newer point's pages up.
  `mmw site verify` finds pages left half written, and `--repair` makes them again.
- A PyPI or VS Code mirror adopted with a file missing is served without that file. One missing file kept
  all of it from being served.
- `mmw site packages add` says at once that VS Code extensions can't be added there; it asked about signing first.
- Applying an old bundle again, or late, no longer stops newer suites being served, brings a dropped suite back,
  or puts the old nginx setup, settings and keys back. The apply says that the bundle is an older one.
- A repository dropped in a bundle that got lost goes with the next one that arrives. It was served for good, even
  after a full bundle. Update mmw on the connected side for this.
- **Several networks:** when a mirror's own network drops a repository another network still sends, it keeps its
  hostname in nginx and its keys. One that already lost them gets them back with the other network's next full bundle.
- **Several networks:** a repository deployed from another network brings its keys when its name and label differ, as
  with mmw's own Docker and Debian sources. Apply a full bundle of that network once to get keys that are missing.
- **Several networks:** when a PyPI or VS Code bundle replaces packages another network brought, the apply says how
  many, and names a few.
- **Several networks:** the TUI's Bundles lists every network's bundles, with the network. `mmw site status`, `mmw site
  history` and the repository's details say who sends what, and the review says what of another network's bundle isn't applied.
- `mmw site serve-bundle` and the TUI's As of… work for every bundle listed. They refused most ("no bundle … here"), and
  Bundles said that these changed 0 repositories.
- A first bundle that is refused no longer claims the mirror for its network.
- Serving a day of one suite of a held repository leaves its other suites where they are.
- An archive another network fetches from another address is recognised in later bundles too, not only in the first.
  History from such a mirror no longer shows each suite twice.
- Ubuntu and Docker are no longer said to look like one repository because both have a `noble`, and `mmw site merge`
  refuses to merge archives that name different Origins.
- `mmw site verify --points` no longer fails on a repository deployed with its keys, and `keys` is no longer shown as a suite.
- `mmw site apply --deploy` with a name the bundle doesn't have says so and exits 1. For a bundle that isn't a full one, the
  hint names the full bundle to make first.
- `mmw site status` and the TUI go on saying when two suites name one file with different contents; only the apply said it.
- A first apply over several roots that was killed can be run again: `mmw site verify --break-lock` finds its locks, and every root
  named with `--root` is opened. Its left-over files no longer make later commands fail with "Is a directory".
- When a root of the mirror can't be reached, `mmw site verify`, `forward --all`, `clean`, `settings`, `tidy`, `space`, `certs` and
  `bundle` name it; so do the TUI's Verify, Clean up, Tidy and Sign certificates. `verify` then exits 1.
- `mmw site open HOST:/PATH --install` on a new host exits 0 once mmw is installed. A failed install leaves nothing in the host's `/tmp`.
- After PyPI moved to another root, `mmw site tidy` clears its old pages too, and `PYPI.md` stays where it is still served.
- An adopted repository moves on when the TUI applies its first bundle, as with `mmw site apply`. It stayed held on
  its old day. If you have one, use Forward on it once.
- The TUI no longer ends when a repository, its ssh host or the CA's files are gone, or when you serve the point that
  is already served; it says what is wrong, and serving that point pins it there.
- A hostname unticked where new hostnames are placed stays unticked in the review and is held, not applied. What
  belongs to a root that isn't here is shown as held back.
- The TUI offers Break lock when a run that is gone left the mirror locked, so a merge cut half-way can be finished or
  abandoned there. It named a command to run elsewhere.
- With the mirror's drive gone at the start, every section of the TUI says so, not that there is no mirror, and shows it
  once it is back.
- Send history, and `mmw site bundle --out`, no longer replace a file that isn't a bundle unasked. In a terminal an
  earlier bundle is asked about too; `--yes` doesn't ask.
- `mmw site tidy` and Tidy ask whether nginx has been recreated before they clear old copies (`--yes`: no question).
- `mmw site apply`, also with `--dry-run`, says signature problems that a bundle from mmw 1.5.14 or earlier names.
  Only the TUI's review did.
- Verify and Check signatures that found problems no longer end in a green ✓, and Clean up says how many points it
  really deleted.
- The last bundle is chosen when Apply opens; changed settings survive a look at another section; "New PyPI mirror
  from a folder" works from its key too; Mirror shows a missing root at 80 columns, and Repositories its Delete button.
- `mmw site adopt` no longer ends in a traceback when a file goes or changes while it is checked.
- After `mmw site merge`, a bundle that still names the address merged away is served at the one you chose.

### Fixed for roots over ssh

- `mmw site move` and `mmw site bundle` send all files over one connection instead of one per file, which took
  0.65 s each. 3,000 files are moved in 15 seconds; it took over half an hour.
- `mmw site certs` signs mirrors with PyPI, VS Code or an upstream on a port. It refused them.
- A lock held on the host is said, with what to do, by every command. All but `apply` ended in a traceback.
  The message now also says whether the run holding the lock is still working, on local roots too.
- When the only root can't be reached, `mmw site update` names it before updating anything, and `apply` and `adopt`
  say so. They treated the machine as having no mirror and led to a second one.
- A login shell that prints a greeting no longer breaks opening, the first apply, bundling and error messages.
- When the network dies silently, the run on the host ends itself after five minutes and lets go of the lock. A
  run whose lock was broken no longer removes the next run's lock, and switches nothing.
- A connection that drops during the switch is said as that, with how to finish; it was "can't reach HOST". The
  same for a move cut near its end.
- `HOST:~/folder` works. It gave a traceback and left a folder named `~`.
- An apply names the carried signing keys the host lacks and how to import them there.
- `mmw site status` shows local packages, and `mmw site settings` whether Clean up runs after each apply and whether
  dated URLs are on. The TUI's Settings can change both.
- After adopting over ssh, the mirror is opened on this machine as well.
- `mmw site combine` over ssh says what is wrong, such as a missing key. `mmw site roots` says when a root over ssh has no
  certificate though a CA is loaded here.

### Fixed in the TUI

- A save in the TUI no longer undoes what `mmw add`, a hand edit or a second TUI wrote to `mmw.toml` meanwhile. When
  the file can't be read, or the same repository or network was changed there, nothing is written and the TUI says so.
- The TUI lists a publish's or bundle's warnings on its page; it only counted them.
- Stop in the TUI ends the downloads at once, says "Stopping…" until it has, and a new sync can start right after. Quitting
  no longer hangs on a dead connection.
- The Publish button in Networks works; only the key `p` did.
- Opening a network in Edit and saving it unchanged no longer stops repositories added later from being published. A network
  that listed all its repositories without your choosing so may be such a one: remove its `select` from `mmw.toml` to follow
  everything again. A select of a repository not synced yet is no longer dropped by a save, nor a list of suites turned into "all".
- Two sources whose addresses differ only in punctuation no longer end the app when a network is edited or added.
- Messages no longer cover the buttons at the bottom, Help and long questions show their buttons on small terminals, and
  names with square brackets are shown whole.
- Moving through hundreds of sources is quick; each step read that repository's whole history.
- Settings has **Update mmw…**; it was only a key (`u`), which did nothing until a newer version had been found.
- Removing a package in the TUI is asked first.

## [1.5.14]

Debian suites and Ubuntu focal get their updates again: since 1.5.7 mmw
downloaded them, but publish and bundle kept shipping the last point from
before. **Run `mmw sync` once after updating, then publish or bundle.** Sync now
also checks who signed each `Release`, and a far side's dated trees are checked
and kept current.

### Added

- Sync checks who signed each `Release`, with the source's key or, when it has
  none, this machine's Debian and Ubuntu keyrings. One that doesn't verify is
  still mirrored: sync warns, and the point is marked in `mmw history`,
  `mmw verify --points` and the bundle that carries it. The right key clears it.

### Changed

- `mmw sync` exits 1 when a suite it downloaded couldn't be recorded (publish and
  bundle then still ship what came before) or a key couldn't be fetched;
  `mmw publish` exits 1 when a certificate couldn't be made. Sync's warnings go to
  stderr.

### Fixed

- Debian suites (bookworm, trixie, their security and updates suites) and Ubuntu focal get their points again.
  Since 1.5.7 a sync downloaded their updates but publish and bundle kept shipping the last point from before,
  because installer packages mmw doesn't mirror counted as missing. Sync once after updating.
- Packages only a `binary-all` index names are mirrored where apt reads that index.
- `mmw site adopt` no longer calls a Debian mirror incomplete for lacking installer packages.
- An upstream that serves an older `Release` than last time (a stale mirror) no
  longer replaces the newer one: it is kept in history, and sync says so.
- Packages an index gives no SHA256 for are mirrored and checked by the hash it
  does give, instead of being left out while verify said complete.
- `mmw verify --stat`, `--hash` and `--repair` also look at files only older points
  hold.
- `mmw prune` and `mmw verify --repair` delete files where the pool is now. In a pool
  that had been moved, they dropped the record and left the file behind.
- A file PyPI removed is marked yanked while it is still kept, so `pip` skips it
  unless it is pinned; the sync report lists it.
- The VS Code gallery no longer offers a file mmw couldn't mirror; sync names the
  extension.
- mmw's PyPI index cache drops what no sync used for 90 days.
- `mmw site space` works with a root over ssh, and `mmw site move` to a root that
  doesn't exist says which roots there are; both ended in a traceback.
- When none of the roots this machine knows can be opened, mmw names each and why,
  instead of saying no mirror was ever opened.
- A delta that adds a second root takes the network's own files from the root that
  has them, instead of asking for a full bundle; an apply that is refused leaves no
  trace of the root it would have made.
- `mmw site verify` and `--repair` cover dated trees.
- A dated tree (`@2026-11-01/`) is rebuilt when its point gains files or a clean copy
  repairs it. It kept what it was first built with: a damaged file, or one network's
  architectures only. Existing ones are rebuilt once, on the next apply.
- When upstream's `InRelease` and `Release` have the same date but differ, `InRelease`
  is the one recorded, every time.
- `mmw site status` warns when a suite being served is past its `Valid-Until`, or
  within two days of it.
- `mmw site adopt` accepts a `Release` signed by several keys when one of them is
  here, as apt does.
- `IMPORT.md` names the key files that are there.
- The CLI reference covers every `mmw site`, `history`, `packages` and
  `signing-key` subcommand, and the guides no longer describe retired features.
- Packages an older mmw kept outside any suite are no longer published once every suite has its own point.

## [1.5.13]

Adopting a folder and applying a bundle never overwrite a mirror's own files,
adopted hosts stay served after the first bundle, a far side last used with
1.5.6 opens again, and killed moves and conversions recover. A folder of wheels
alone now makes a mirror.

### Added

- **A wheelhouse alone makes a mirror.** On a machine with no mirror,
  `mmw site packages add WHEELHOUSE --root PATH` (in `mmw site manage`: New PyPI
  mirror from a folder…) makes one at an empty folder, with no bundle.

### Changed

- The source distribution is now a pax-format tar, as PyPI will soon require. It
  also carries a TOML 1.0-compatible `pyproject.toml`, with the original kept
  beside it as `pyproject.toml.orig`.

### Fixed

- Adopting a folder in place that holds two copies of one archive under different
  hostnames no longer overwrites the newer copy with the older one.
- Applying a bundle onto a mirror mmw didn't make no longer replaces its files:
  it stops first and says to adopt it.
- After the first bundle on an adopted mirror, adopted hosts the bundle doesn't
  carry stay in nginx (before, they went offline while status still listed them),
  and `mmw site verify` no longer reports `nginx/mirror.conf` for good.
  `--repair` writes a damaged generated nginx config again.
- A far side last used with 1.5.6 opens again. Every version since stopped with
  `no such column: lag`.
- `mmw site adopt` and `mmw site merge` say who holds a lock a dead run left, and
  how to clear it, instead of a traceback. Adopt exits with an error when any tree
  it found wasn't adopted.
- When converting an old mirror was interrupted, status says it isn't converted
  yet and what it waits for, not that nothing is served.
- A move killed at its very last step no longer leaves a repository that is
  served but that no command can find: the next `mmw site` command finishes it.
- A disk that fills during an apply or adopt is said with the root's path.
- Refusals that ask for a full bundle name `mmw bundle --full`; they named an
  option that no longer exists.
- Adopt says which folders are links to another disk, and how to adopt them.
- `mmw site adopt --as HOST:PORT/PATH` serves the folder a bundle for that URL
  would (`HOST_PORT`).

## [1.5.12]

The far side holds up when things go wrong: an interrupted merge can be
finished or abandoned, stale locks and damaged databases are named with their
fix, moves and exports keep everything they carry, and every refusal says what
to do on site. A sync that changed nothing no longer walks the network again.

### Added

- A sync that changed nothing a network serves no longer walks that network's
  whole tree again: its points are seen again as they were. Any change (config,
  points, layers, keys, mmw itself) still walks it.

### Fixed

- Two or more PyPI or VS Code mirrors in the folder given to `mmw site adopt`
  are adopted as one point: before, each became a point and only the newest
  mirror's packages were served.
- Adopting a published tree into one root never makes a second copy of a
  repository another root of the mirror serves: its PyPI and VS Code points
  join that root's repository, and an APT repository there is left out, with
  the command to add it.
- One PyPI or VS Code mirror that can't be read no longer stops `mmw site adopt`
  from adopting the others found with it.
- A VS Code point bringing a new publisher's gallery host adds that host to the
  repository, so its dated trees include it.
- Adopt says which top folders of a mirror are links and where they point,
  counts VS Code versions vscodeoffline never downloaded in one line, no
  longer warns about navigation links in a bandersnatch page, and never counts
  a file both as skipped and as named by no index.
- The PyPI drop folder hashes each file once, not again on every bundle; says
  "already served" or a clash once, not on every switch; and
  `mmw site packages add --repo pypi` with no wheels or sdists exits with an
  error instead of success.
- Far-side refusals that left no way forward now say what to do on site: a
  missing mirror names `mmw site apply BUNDLE --root '*'=PATH` and
  `mmw site open`, a missing point names `mmw site history`, a store missing a
  file names `mmw site verify --repair`, and so on.
- A published or apply.py tree whose `.mmw/manifest.jsonl` can't be read is
  adopted by what is in the folder, with a warning, instead of stopping adopt.
- A point made while its InRelease couldn't be read is no longer refused as
  damaged by another far side; once its InRelease is readable it is named and
  dated by its Release, joining the same point if it is already there.
- A point whose Release couldn't be checked when it arrived (its InRelease not
  there yet) is checked when the InRelease comes, by any bundle, export or
  adopt; one that turns out wrong is marked "differs from its Release" and said.
- A repository deployed from another network's bundle keeps getting its keys
  from that network's later bundles (before, a rotated key never arrived).
- A deployed repository's key never replaces this mirror's own at the same path:
  it is served beside it at `keys/{network}-{label}/`; where it can't be
  (a format-2 bundle, or that path taken too) it is left out and said, and a
  root over ssh, whose keys can't be checked here, is named.
- Exporting from a root over ssh (`mmw site bundle --to`) receives the plan one
  repository per line instead of as one large document, and refuses a plan that
  arrives damaged or cut short instead of half-using it. Far sides running an
  older mmw still work.
- An apply.py tree whose adoption was interrupted can be started over by
  deleting its journal, as the message says (before, the restart then refused
  as "already an mmw mirror"); a point whose InRelease turned out not to match
  its Release is cleared by deleting it and bringing it again.
- An interrupted `mmw site merge` finishes when run again, or can be abandoned
  (`mmw site merge --abandon`, or from the TUI), and `mmw site status` shows
  it with the way out. A merge is one transaction: refused part-way, it leaves
  both repositories as they were. It keeps each point's marks, rewrites nginx,
  and refuses repositories in different roots as such. On the same Release,
  the newer repository's own signature verdict stands.
- A stale site lock no longer makes status or the TUI wait: it names the
  holder, and the lock refusal names `mmw site verify --break-lock`; the TUI's
  Repositories page offers a confirmed Break lock.
- A damaged or failing site database is refused by name with its fix, in the
  CLI, the TUI and over ssh, instead of a traceback; an error with no disk or
  permission cause is said as an mmw bug to report.
- Moving a repository deployed from another network takes its mirror entry
  with it, so the new root serves its hostname and exports it; a repository
  with nothing served yet moves whole, and an open ssh root sees moves and
  identity changes at once.
- An export from a root is planned and written one repository at a time, its
  spool beside the bundle; a folder it can't write, a full disk or a quota is
  refused by name, not moved to the temporary folder.
- Adoption refusals give advice that works; a conversion an older mmw stopped
  can finish.
- The TUI asks before quitting while a sync records its points, and waits for
  them before a new sync or past point; pages closed as they open and finished
  jobs no longer race or leave a sidebar stale; a merge is planned off the
  event loop.
- The sync walk skip hashes each file once and says when it can't remember;
  a VS Code day with nothing new makes no point.
- A path picker closed the moment it opens (by a flow, or a very fast key) no
  longer fails.
- A new pool opened from two places at the same moment (the TUI's Sync page
  and a job, or two mmw commands) no longer fails with "Could not open the
  pool".

## [1.5.11]

The far side takes over the PyPI and VS Code mirrors it already has, with
history, and serves Python packages you bring over by hand.

### Added

- **Adopt PyPI and VS Code mirrors.** `mmw site adopt` and the far-side TUI
  take bandersnatch mirrors, vscodeoffline artifact folders, and the PyPI and
  VS Code parts of mmw's own published trees as repositories with history.
  Before, a published tree's PyPI and VS Code parts became plain network
  files, and other tools' mirrors weren't recognised. Files that differ from
  their index are adopted and marked; links inside the tree are never
  followed; a VS Code version missing a file is left out of the gallery, with
  a warning saying which.
- **A wheelhouse, served from the PyPI mirror.** `mmw site packages add`
  takes wheels and sdists, or a folder of them: they are served at PyPI's own
  paths (so hashes and lockfiles keep working), through every bundle, hold
  and roll back after. A far side with no PyPI mirror gets one from the first
  wheelhouse, and a bundle that brings PyPI later joins it. In
  `mmw site manage`: Packages on PyPI, or Repositories → More… →
  **New PyPI mirror from a folder…**.
- Repository details in the far-side TUI and `mmw site status` say which
  points differ from their Release, or have an unchecked or bad signature.

### Changed

- **Adopt takes trees as they are.** Suites whose files don't match their
  Release, whose signature is bad, or that have no key to check them with are
  adopted with warnings, and marked until a clean copy of the same Release
  replaces the files that differ. `--unverified` is no longer needed.

### Fixed

- The far-side Repositories list no longer goes back to an older state when
  two reloads overlap, for example a job finishing just as you hold a
  repository.

## [1.5.10]

The far side now stands on its own. It can adopt the mirror you already
have, in place, with no bundle first. `mmw site manage` is laid out like
`mmw manage`.

### Added

- **Adopt the mirror you have, in place.** `mmw site adopt` on a machine
  with no mirror yet makes the mirror folder you have (apt-mirror, debmirror,
  rsync…) an mmw mirror where it is: its files stay served where they are,
  nothing is moved or copied, its nginx is written, and no bundle is needed.
  The first bundle applied there claims it for its network. In
  `mmw site manage`, Repositories → **Adopt a mirror you have…** does the
  same. Before, adopt stopped at "no mirror opened on this machine yet".
- **Update mmw on the far side without applying anything.**
  `mmw site update FROM` updates mmw from the installer next to a bundle
  (or the installer itself), here and on every ssh root, or on none. In
  `mmw site manage`, Settings → **Update mmw…** does the same.
- **Local instances in the TUI.** Mirror → **Local instances…** lists the
  other mmw instances the site serves (as `mmw site local list` does), adds
  one, removes one (what it brought stays served) and updates them.
- **HTTPS state per root.** `mmw site roots` and Serving say each root's
  HTTPS is signed (by which CA, until when), expiring (within 30 days),
  expired (with `mmw site certs` to fix it), or off.

### Changed

- **`mmw site manage` is laid out like `mmw manage`:** Repositories,
  Bundles, Mirror, Serving, Activity and Settings, in a sidebar. Long jobs
  (apply, adopt, verify, move, tidy, clean up, update) run in Activity, and
  you can switch sections while one runs. A second job waits its turn, and
  Stop and quit ask first. With no mirror yet it opens on the ways in, with
  adopting the mirror you have first. It no longer opens straight onto
  applying a bundle.
- **`mmw site roots` says how each root serves:** its hostnames, when its
  nginx setup last changed, and its HTTPS.

### Fixed

- **Stop and Ctrl-C during an apply say truly what they keep.** Every
  repository already switched stays switched, and the rest keep serving
  what they did, held until you forward them. Ctrl-C in `mmw site apply`
  is Stop, as in the TUI (exit 130), and a second Ctrl-C stops at once and
  says what that keeps. Before, Ctrl-C stopped wherever it was, without a
  word, and the docs said Stop came before any repository switched.
- **Updating mmw names a root it can't reach.** An update to mmw on the
  far side (an apply's offer, `mmw site update`, or Settings) names an ssh
  root it can't reach and asks first, instead of quietly leaving that root
  on an older mmw.
- **A missing root is explained everywhere.** In `mmw site manage`, a root
  that is unplugged or out of reach is named as MISSING in every section,
  with why and how to bring it back, in place of raw errors ("list index
  out of range", "unable to open database file"). With no root left,
  Repositories offers the ways in again. `mmw site roots` says why a root's
  serving can't be read, instead of "no hostnames yet".
- **Smaller far-side TUI fixes:**
  - A job that fails to start no longer blocks every later one.
  - Move waits for the repository list and moves the one you picked.
  - The Bundles banner goes once its review is over.
  - Installing mmw over ssh says what really happens.
  - Pickers focus their default choice, so Enter on Verify verifies.

## [1.5.9]

### Fixed

- **History names suites by their directory.** Repository history (TUI and
  `mmw history`) and the far side's history (TUI and `mmw site history`) head
  each suite by its `dists/` directory, with the name its Release gives it now
  in brackets: `bookworm (oldstable)`, not `oldstable`. That name moves at every
  Debian release, and the directory never does. The far side's pin line names
  the directory too, so it points at a suite the dated tree really has.
- **History says what its dates are.** The date column is now **Released**: the
  date upstream published each point, not when it was synced. The history page
  and `mmw history` explain that a sync which finds a suite unchanged adds no
  point. The Sources pane, the history page and `mmw history` say when the
  repository was last synced (`last sync 24 Nov`).

## [1.5.8]

### Added

- **Verify pool in the TUI** (Sources → More… → Verify pool, `V`): check the pool's
  refs, stat or re-hash every blob, repair what is damaged, then sync it back — the
  same check as `mmw verify [--stat | --hash] [--repair] [-n NETWORK]`.

### Changed

- When a sync can't record repository points because the pool is missing files, its
  warning now says how to repair it from the TUI or the CLI.

## [1.5.7]

Every repository now keeps its history the same way. APT, PyPI and VS Code
repositories and package layers all record a point on every sync, and
history is kept in full by default. Points can be compared, searched,
labelled, deleted by hand and checked for consistency, on both sides.

### Added

- `mmw verify --points` and `mmw site verify --points` (TUI: Check points)
  check that apt can read every kept point. Transfer previews and the far
  side's apply review flag any point that fails.
- `mmw history diff` and `mmw site diff` (TUI: Changes) list the packages
  added, removed and upgraded between two points. Transfer previews and the
  far side's apply review say how many.
- `mmw history --package NAME` (and `mmw site history REPO --package NAME`)
  shows when each version of a package arrived. The TUI's history tables
  have a Find box that narrows them to those points.
- `mmw history label` and `mmw site label` (TUI: Label…) name a point. A
  labelled point is never pruned, and its name travels to the far side,
  where `mmw site serve REPO NAME` serves it.
- `mmw history delete` (TUI: Delete points…) drops chosen points and frees
  their files.
- A far side can serve with a lag (`mmw site settings --lag 7d`, or per suite
  with `mmw site lag`; TUI: Settings and Suite settings). Each suite then
  serves its newest point that is at least that old, so a test network can
  take the newest while production runs a week behind.

### Changed

- History is kept in full unless you set `keep_points`. A pool saved with the
  old default of 3 now keeps everything. The far side also keeps every point
  unless `mmw site settings --keep` says otherwise. Networks no longer have
  their own retention: `keep_points` / `keep_suites` on a network are ignored
  with a warning.
- PyPI and VS Code keep their history the same way APT repositories do. Every
  sync is a point, and publishing or transferring one lays out exactly what
  synced then. A network's PyPI retention counts from the day of the point,
  so a point always serves the same files.
- A network's own packages are kept with each point they were added to.
  Publishing or transferring an earlier date serves the layer as it was then,
  and past points work for layered repositories.
- History from older versions (snapshots, network points, transfer records)
  is converted all at once the first time mmw starts, before anything reads
  it.
- `mmw history` shows each point's size and whether it is published, sent,
  waiting to be sent or due to be pruned, grouped by repository and suite.
  `mmw history -n NETWORK` starts with what that network's far side has, and
  `--json` prints the same rows for scripts.
- Repository history in the TUI is a table. Each row says what the point is
  and offers Publish as of this, Transfer to this and Delete. Delete points…
  (by date) is under More… (`D`).
- Sources show each repository's history at a glance: each suite's newest
  point, how many are kept, their size and the keep rule. Networks show what
  the far side was last sent and what is newer here.
- The far side's history shows what each point changed (`+3 ~37 −1`) and,
  when suites differ, what each one covers. Dated URLs come with a ready
  sources.list line (`mmw site history`, and under the TUI's history table).

### Fixed

- A sync reads each suite's Release once, so all components of a suite
  share one upstream snapshot. Stale upstream indexes trigger at most one
  shared refresh.
- A suite whose components synced either side of an upstream update keeps
  its previous point instead of recording one apt cannot read. The sync
  names the component to sync again.
- A transfer always carries recorded points, never files a sync left
  half-done.
- An age rule (`keep_points = "30d"`) counts from when a point stopped being
  current, not from when it was synced. Prune names any repository whose
  whole history it drops.
- A repository taken out of a network stops being served on the far side
  once no network brings it. A far side whose apply was interrupted no longer
  builds dated trees from files that never arrived.
- Points screens show dates instead of raw stamps. The far side's As of a
  bundle lists bundles and counts repositories correctly. A sync that left a
  suite half done says which architecture didn't sync and the date the suite
  stays at.

## [1.5.6]

History now belongs to the repository, not to the network that synced it. Any
network that selects a repository can send all of its points, and a far side
fed by several networks keeps serving everything each of them brought.

### Added

- `mmw merge` and `mmw site merge` (**Merge into…** under More in the TUI, on
  both sides) fold one repository's history into another's when they are the
  same archive under two URLs.
- `mmw bundle --whole` and `mmw stage --whole` (**Send whole** when transferring
  in the TUI) send part of a repository in full, whatever `--since` says. For
  example, `--whole ubuntu:arches=i386` when the far side never had i386 and no
  record of what was sent survives.

### Changed

- History from before points (old snapshots) now belongs to its repository: any
  network that selects it can send those dates.
- Applying a bundle and `site status` say when a suite now serves fewer
  architectures or components than before, and how to combine them.

### Fixed

- `--since` after rebuilding a connected side no longer leaves out an
  architecture, component or suite the network added after the kept bundle it
  starts from. What that bundle didn't carry is sent whole, and the preview says
  so.
- An adopted tree is recognised as the same repository when a bundle brings it,
  from any network, whether its URL uses http or https, and from a renamed host
  that serves the same Releases. Adding a source that differs from one already
  configured only by http/https merges into it. Two sources already configured
  that way are pointed out when mmw starts and in the repository editor.
- Prune no longer drops points a `history = true` network hasn't sent yet.
- A far side now serves files that a later bundle adds to a Release it already
  has (a new architecture, or a second network's selection).
- A network with a package layer on one repository keeps date ranges and
  `--since` for its other repositories.
- Applying another network's bundle to a single mirror root imports history only
  for repositories that root already mirrors, and keeps its network
  configuration.
- A far side fed by several networks no longer stops serving a suite one network
  brought when another network's bundle doesn't list it.
- Previewing an adoption while the site dashboard is still loading a mirror for
  the first time now works on slow storage.

## [1.5.5]

### Added

- Bash completion sets itself up silently on the first interactive CLI or TUI
  launch after installing with pip or uv, and during offline installation.
  Completion scripts refresh automatically on later launches without prompts or
  setup messages. Existing Bash startup content and permissions are preserved;
  Tab completion and non-interactive commands remain read-only.

## [1.5.4]

Retained history is available immediately after upgrading, and older mirrors can
be checked and converted from the far-side TUI without another transfer.

### Added

- Context-aware shell completion for networks, repositories, suites, retained
  dates and points, signing keys, package filenames, paths and provider choices.
  Suggestions follow the selected config, network and site root and work offline.
  Bash preserves spaces in paths and handles URLs and `HOST=PATH` mappings. Run
  `mmw --install-completion` after upgrading to enable or refresh completion.
- **Upgrade an older mirror…** on the far-side TUI's first screen. Look and Adopt
  use the same in-place adoption command as the CLI and open the converted mirror
  when finished. Existing files are reused; no replacement transfer is needed.

### Fixed

- Publish and transfer date choices finish pending history upgrades before
  reading retained points. Historical recordings remain usable before another
  sync has populated the current-state cache. Existing current states still take
  precedence over explicitly dated recordings.
- Older-mirror Look now checks file contents against the recorded manifest and
  identifies damaged or missing repository files before creating any mmw state.
  Older compressed manifests and dot-relative paths are supported. Unchanged hash
  results are reused during Adopt.
- Interrupted in-place adoption resumes from saved progress, including after
  restarting mmw or a failure during finalization, without duplicating history.
  Partial conversions are kept out of normal mirror discovery until finished.
- The upgrade form exposes **Clear a stale lock**, matching CLI `--break-lock`;
  Look never clears a lock. Stop old mirror/apply jobs before upgrading, and clear
  a lock only after confirming the previous process is gone.

## [1.5.3]

APT history stays with the repository; networks select from it when publishing
or transferring. Existing points remain usable without another sync. PyPI,
VS Code and network layers keep their existing history adapters.

### Added

- `mmw history` and Sources / Networks → More… → History list retained
  repository points without importing or attaching history to a network.

### Changed

- Manual network snapshots and their CLI/TUI workflow are retired. Use
  `publish --as-of DATE` and transfer From / To dates, `--since`, `--until`
  and `--full`. The old `snapshot` commands, publish snapshot flags,
  connected-side bundle/stage `--from` / `--to`, and `network history`
  attachment command are removed.
- Old snapshot-derived history is converted automatically without a resync.
  Older transfer metadata remains readable; an old state that cannot be
  converted safely remains protected.
- Repository retention governs repository-owned APT history. Network legacy
  rules no longer override it. Published directories protect the points they
  serve until they advance. Older publish records without point IDs retain
  prior history conservatively; History explains when a local republish can
  replace that compatibility hold with exact references.

### Fixed

- Publish and transfer menus list retained point dates, including points synced
  before the network existed. Custom dates and default endpoints remain available.
- Publishing by date uses the network's current repository selection instead
  of resurrecting a saved network selection. Unselected architecture updates
  do not change the dates shown for that selection.
- A history transfer cannot silently carry a repository beyond its selected To
  point. A sync advancing during publish cannot change which points the
  published directory records as serving, and a failed publish cannot advance
  that record.
- APT sync no longer records a supposedly complete repository point when its
  required indexes or Release metadata cannot be read from the configured
  pool. It reports the problem and leaves recorded history unchanged.

## [1.5.2]

### Fixed

- APT transfer and publish now find repository points synced before a network
  was created. Historical imports can be transferred without another live
  sync, using the network's selected suites and architectures.
- APT range transfers include files needed when applying an X-to-Z transfer
  to an intermediate retained point, including files removed and later
  reintroduced. Obsolete file cleanup failures warn without blocking a
  complete target from being served.
- Exporting an installer no longer fails with a missing Click import when
  installed with newer Typer versions.
- Historical snapshot imports check access before fetching and explain Ubuntu
  snapshot service access failures in both the CLI and TUI instead of
  treating them as missing suites.

## [1.5.1]

Repository history now belongs to the repository, independently of networks.
Transfers choose recorded points by date, show each suite's actual range, and
resume from per-repository transfer records. Older bundles add history on the
far side without requesting rollback or deleting retained points.

Existing history remains available; new repository-owned points begin with
the next successful sync, even when no new packages need downloading. The
bundle format stays unchanged.

### Added

- Repository-owned APT history, including sources with no network. Units may
  sync separately; each point keeps the accumulated successful state and each unit's
  own Release metadata. Unselected unit updates leave a network's history
  and transfer unchanged.
- Include retained earlier repository points through `mmw network history`
  or Networks → More… → Include earlier points. Look previews the selected
  suites; Add keeps current serving unchanged.
- Repository retention in Settings and Sources, or `mmw keep`: a default of
  three points per suite, source and suite overrides, and repository costs
  alongside network costs in `mmw prune --costs`.

- `mmw sync --as-of DATE --repo NAME` and `mmw sync --from-url URL` record
  a Debian or Ubuntu repository's past state as points, from
  snapshot.debian.org or snapshot.ubuntu.com, without changing what any
  network is on now. Files already in the pool are not downloaded again,
  and `bundle --history` carries the points. In the TUI, press `t` on a
  repository in Sources: Look shows the archive and repository match before
  anything is fetched, and the fetch runs on the Sync page. A selected suite
  the archive didn't have on that date is skipped with a warning.

- Before converting an older far-side mirror to timelines, mmw keeps each
  root's database and settings in `.mmw/site.before-timelines/` and reports
  the backup once, in the CLI and the TUI. The store is not copied. Tidy
  lists the backup as removable and leaves it for you to remove when ready.

- `mmw init --from-bundle PATH` rebuilds `mmw.toml` from kept bundles,
  restoring recorded APT sources and network settings. Supply several
  bundles for several networks, choose a new mirror directory, and inspect
  the TOML with `--dry-run`. Existing configs are never overwritten.
- Setup can start from kept bundles, with sources and network settings
  prefilled and an editable review before writing. Recovery names source
  settings that bundles did not record, including VS Code, PyPI and local
  APT sources that need adding again.

- `mmw bundle --since DATE` sends what the far side lacks as of that date,
  using a kept bundle's manifest or this side's retained points. Search
  extra folders with `--bundles DIR`; recover lost transfers without sending
  everything again. The TUI offers the same date and kept-folder choices,
  previews the source, and offers a full transfer when no state is found.
- `--since --history` includes retained intermediate points even when they
  were previously bundled, so a lost bundle's history can be sent again.

### Changed

- Transfer now selects recorded points by date instead of asking for snapshots.
  It defaults to each repository's last transfer through its latest points,
  previews actual dates per suite and retained history, and supports earlier
  targets with `bundle` / `stage --until DATE`. `--dry-run` previews the range
  without writing a transfer.
- Far-side apply review shows arriving point dates per suite and explains that
  older points are stored without automatic rollback. Holds, pins and explicit
  cleanup settings stay in control.

- Every TUI action is now on screen: actions with no room in a page's
  action bar are listed under **More…**, each with its key. Sources lists
  Add packages, Sources file, Add a past point and Keep costs there; the
  far side's home lists Adopt, Combine, Settings, Verify and the rest; a
  network's Certs moved there too. The keys still work.

- Setup can finish without any sources, including during bundle recovery.
  Cancelling the first Add sources page returns to Setup; repositories can
  be added after the configuration is written.

- Bundle `--from` is deprecated; use `--since DATE` (a snapshot's date) or
  `--full`. It still works and prints a warning.

### Fixed

- Adding a past point in the TUI waits for fetched files to be committed before
  recording history, avoiding intermittent "not synced yet" recording failures.

- A file picker's late directory highlight no longer replaces a path already
  typed into its input, including bundle recovery and far-side apply.

- `mmw site adopt` with a folder on another machine (`host:/path`) or into
  a mirror over ssh now adopts there, over ssh, instead of reporting "no APT
  trees" — in the TUI too. A folder that doesn't exist now says so.

- Debian security mirrors no longer treat the suite's `updates` alias as a
  component. Past-point downloads also handle aliases already in an older
  pool, including snapshot.debian.org's symlink listings.
- Editing a repository that mirrors all components, suites or architectures
  now loads available choices when Choose is opened, without requiring a
  separate Probe first. Individual components can then be excluded.

## [1.5.0]

History you can move through. Every sync records a point per suite; a far side
running mmw keeps a timeline of them, serves any day on request, at a dated URL
too, and merges history that arrives out of order or from another network. mmw
is now the one far-side tool: `apply.py`, `sign.py` and `make-ca.py` are gone,
and trees mmw didn't make, or that `apply.py` kept, are adopted where they
stand.

Upgrading from 1.4.0 converts on its own — see
[Upgrading to timelines](docs/upgrading.md). The connected side turns its
snapshots into points on first use. A far side already running mmw converts
on its first `mmw site` command after the new mmw is installed there (copy each
root's `.mmw/site/` first: the conversion is one-way). Bundles from 1.5.0 need
1.5.0 on the far side: tick **Include mmw installer** for the first one.

### Added

- **Every sync is a point.** Every sync records a point per suite that
  changed, for each network that uses it; `keep_points` on a network
  (default 3 per suite, `all`, or an age like `90d`, per suite with
  `keep_suites`) says how many `mmw prune` keeps — `mmw prune --dry-run
  --costs` (or `c` on the Sources page) says what each choice frees, and Prune
  says what it removes before asking. Existing snapshots become points
  automatically.
- **Publish as of a date.** `mmw publish -n NET --as-of DATE` publishes a
  network as it was recorded on that date (`2026-11-03`, `3nov`, a stamp);
  the TUI's publish page has the same choice.
- **Bundles carry points.** `mmw bundle --history` (or `history = true` on a
  network) sends every point synced since the last bundle, so the far side
  can serve any of them; `--newest` sends just each suite's newest; `--full`
  carries every file again. The TUI's transfer page has the same choice.
- **Far-side timelines.** A far side keeps a timeline per suite, ordered by
  the date upstream signed it: bundles that arrive out of order, or from
  another network, are merged in instead of refused (`--deploy LABEL` also
  deploys a repository this mirror lacks). `mmw site serve REPO DATE` serves
  a repository as it was that day, pinned until `mmw site forward`;
  `mmw site history` lists each suite's points and what each covers.
- **Dated URLs.** Every point a far side keeps is served at
  `http://deb.example/debian/@2026-06-14/`, so a build can pin its
  `sources.list` to a day; `mmw site status` says which are past
  `Valid-Until` (`mmw site settings --no-dated` turns them off).
- **History between far sides.** `mmw site bundle --to NETWORK --out FILE`
  sends a far side's history to another network — only what it hasn't sent
  there before (`--since`, `--all`, `--repo`, `--dry-run`); the other side
  applies it with `mmw site apply`. The TUI's Export (`x`) does the same.
- **Combining slices.** `mmw site combine` serves architectures or
  components from different days of a suite together, re-signed with a site
  key — said first, since clients then need that key, served beside the
  repository. In the TUI, `j` on a point.
- **Adopting trees.** `mmw site adopt PATH` takes over APT trees mmw didn't
  make — each suite checked against its signature (and says which key
  verified it), its Release and its indexes, then hardlinked into the mirror,
  the newest served; the trees are never changed. A tree `apply.py` kept
  converts in place. `mmw site check-signatures` checks points adopted
  without a key; `mmw site adopted` lists the trees adopted from, and
  `--remove` deletes one.
- **The far-side TUI does what `mmw site` does:** adopt (`A`), clean up
  (`C`), settings with what each keep would free (`s`), a suite's own keep
  (`e`), verify and repair (`v`), signature checks (`g`) and adopted trees
  (`o`). Long jobs — delete, clean up, combine, verify — show their progress.
- **Roots over ssh** can be cleaned up, given a suite's own keep, priced and
  combined from, as local ones.

### Changed

- **mmw is the one far-side tool.** Bundles and published trees no longer
  carry `apply.py`, `sign.py` or `make-ca.py`; `far_side` in a config is
  ignored (said once for `"apply"`). A bundle never carries a TLS private
  key: the far side signs its own with `mmw site certs`, which gains
  `--out DIR` to collect certificates for a proxy (Nginx Proxy Manager).
- **The far side keeps history by a setting**: the newest 3 points per suite
  by default, `all`, or an age (`mmw site settings --keep`, per suite with
  `mmw site keep`), and deletes nothing on its own — Clean up (`mmw site
  clean`, `C`) says what each point frees first; `--auto-clean` cleans after
  each apply (an old `keep_versions` setting turns it on).
- **Snapshots are labels** taken by hand; publishing and bundles never take
  one, and force-deleting one no longer makes the next bundle full.
- **Versions are named by date** (`2026-11-03`, `3nov`), label or digest, not
  v-numbers.
- **Deleting a point keeps its record.** The point being served can be
  deleted after a warning (`--yes`); the one served just before is kept for
  rolling back. A delta whose starting point is missing is stored
  incomplete and reported, instead of refused.

### Fixed

- Selecting a PyPI mirror no longer crashes with `KeyError: 'python'`. Its
  pure-wheels/sdists part was misread from the database as an apt-style
  unit; existing databases are repaired the next time mmw opens them.
- A malformed bundle — a damaged header, or a member its manifest doesn't
  name — is reported as malformed before anything is written.

## [1.4.0]

Your own packages, wherever they need to be. A folder of `.deb` files becomes
a signed repository of its own; a deb can be added to an upstream mirror as one
network serves it, leaving the pool and every other network untouched; and the
far side can add packages of its own that survive every apply and roll-back.
mmw signs with keys it keeps itself, and a network can carry them across the
airgap.

**mmw is now licensed under the GNU AGPL v3.0 or later** (previously MIT) — see
Changed. Releases up to 1.3.0 remain available under MIT.

Upgrading from 1.3.0: nothing to do. Existing networks keep their far side; a
new network now defaults to mmw. The first prune after upgrading may free more
than usual (see Fixed). Signing your own repositories needs `gpg`.

### Added

- **Your own packages: folder repositories.** A folder of `.deb` files becomes
  a signed apt repository served at an address you choose — `mmw add local
  --folder ./debs --url https://tools.lan/apt`, or Sources → Add → Local
  folder. Sync scans the folder (unchanged debs are not read again), builds
  the indexes and signs them; it publishes and bundles like any other
  repository. Flat by default, or `--structured` for `dists/{suite}/{component}/`;
  `--contents` adds `Contents` files for apt-file. `mmw sources-file NAME`
  (or `f` on the repository) prints the client's sources file, deb822 or
  one-line, which is also published beside the repository.
- **Your own packages in an upstream mirror, per network.** `mmw packages add
  DEB --into ubuntu-archive -n lab --resign KEY` (or Networks → `k`) adds a
  deb to the Ubuntu mirror *as `lab` serves it*: the pool keeps pure
  upstream, other networks are untouched, and publish, snapshots and bundles
  serve the rewritten indexes. The mirror is re-signed with an mmw key
  (clients trust it instead — `mmw sources-file REPO -n NET` writes their
  entry) or served `--unsigned`, which warns that clients need
  `[trusted=yes]`. Re-signing alone, dropping `Valid-Until`, and keeping
  `Contents` right for apt-file are options (`mmw packages signing`). A deb
  that clashes with upstream's version is asked about and remembered.
  `mmw packages list|remove`; Sources → `k` adds packages to several
  repositories at once.
- **Your own packages on the far side.** `mmw site packages add DEB --repo
  REPO --resign KEY` (or `k` on a repository in the far-side TUI) adds debs to
  a repository the site serves. Stored versions stay as bundles brought them,
  so deltas keep applying; every switch — apply, roll back, forward — serves
  the version plus the local packages. A repository whose layer cannot be
  signed when a bundle arrives keeps serving what it did, held, with the
  reason shown. `mmw site signing-key` manages this side's keys; a network can
  `carry_keys` to the far side (opt-in: their private parts ride the bundle).
  `mmw site sources-file REPO` writes the clients' entry.
- **A site serves another mmw instance's network** (`mmw site local add PATH
  -n NET`, then `mmw site local update` or `u`): folder repositories kept on
  the far side, read SQLite-immutable — never written to, refused while that
  instance is busy.
- **Signing keys** (`mmw signing-key generate|import|export|list|remove`,
  Settings → Signing keys): the keys mmw signs your repositories with, kept in
  its own keyring under the pool directory. Needs `gpg`.
- **Force delete a snapshot** (`D` on the Snapshots page, `mmw snapshot
  delete --force`): forgets it outright, with every transfer that went to it
  and its ledger manifest — like a force push. The far side is not touched:
  if it may be at the forgotten snapshot, the next transfer sends everything,
  and the dialog (or the command) says so before you confirm.

### Changed

- **mmw is now licensed under the GNU AGPL v3.0 or later** (previously MIT).
  Using it — at home or at work, to run any number of mirrors — is unchanged.
  Anyone who distributes mmw or a modified version, or serves a modified
  version over a network, must share the complete source under the same
  license. Releases up to 1.3.0 remain available under MIT.
- **Failed downloads say why.** Each failed file on a sync card names its
  reason (`http 404 (not on the server)`, `checksum mismatch`, `503 Service
  Unavailable`…), and a card that finishes with failures sums them up —
  `Failed packages: 12 — 10 × http 404 (not on the server), 2 × checksum
  mismatch`. `mmw retry-failed` ends each mirror with the same `Why:` line.
- **PyPI resolving says what it is doing.** `wave 3, 4,512 releases` is now
  `dependencies, round 3 — reading the requirements of 4,512 release(s);
  9,870 kept so far`, the metadata fetch between rounds counts as it goes
  (`1,200/4,512`), and each target ends with how many releases it kept
  after how many rounds.
- **Retry missing says what it leaves out.** It covers VS Code and PyPI
  mirrors; apt mirrors in the selection used to vanish silently (or read as
  "nothing selected could be resolved"). It now names them and says a normal
  sync fetches what they are missing.
- **A new network's far side defaults to mmw.** The network editor offers mmw
  first; existing networks keep what they have (no `far_side` in the config
  still means `apply`).
- **Deleting a snapshot a transfer went to keeps it as history only.** Its
  files go with the next prune, but it stays listed as where the next transfer
  can start from — so `mmw snapshot delete` no longer needs `--yes` for the
  one the last bundle went to (it is still accepted), and Clean up no longer
  keeps snapshots back for that. A history-only snapshot holds no files, and
  picking one as From uses the repository versions it kept.

### Fixed

- **Deleted snapshots came back.** Every bundle leaves its manifest in the
  ledger, and listing snapshots imported it again — the snapshot reappeared
  as history only, still holding every file, so prune freed nothing.
  Snapshots already history only stop holding their files too: the first
  prune after upgrading may free more than usual.
- **Finishing with the package database no longer stalls.** Each time mmw
  wrote out its pending database rows — at the end of a sync, publish,
  bundle or snapshot, and whenever a command closed the pool — it waited up
  to half a second for the next batch tick instead of writing them at once.
- **Leaving a page while it was still working could crash the app.** A page
  that finished loading just as you quit, or just after you moved on, tried
  to show its status on a screen that was already gone and ended mmw with
  `NoMatches('#page-status')`.
- **A stopped publish could leave files outside its record.** With several
  disk write threads, files placed in the moment Stop was pressed could land
  in the destination without being written to its record, so later publishes
  never knew to update or prune them.

## [1.3.0]

mmw comes to the far side. A network set to `far_side = "mmw"` is applied by
mmw itself: every bundle is kept as a version you can serve, hold, roll back
to or delete, across one or more roots — local disks or other machines over
key-based ssh — from `mmw site` or a full-screen TUI. mmw installs there from
its own small file, offline, and keeps itself up to date on both sides.

Upgrading from 1.2.0: nothing to do. Networks default to `far_side =
"apply"`, the same `apply.py` as before. To move one to mmw on the far side,
set `far_side = "mmw"` (or Far side on its Edit page), transfer with the mmw
installer included, install it there, and `mmw site apply` the bundle.

### Added

- **mmw on the far side** (`far_side = "mmw"`). See [docs/far-side.md](https://github.com/samikool/mirror-mirror-on-the-wall/blob/master/docs/far-side.md).
  - `mmw site apply` stores a bundle (a `.tar`, a stage folder, or stdin),
    checks everything, then switches each repository; a cut-short switch
    finishes on the next command. Per-repository deltas and partial bundles
    (`--repo`) carry only what changed.
  - Every applied bundle is a version: `serve`, `hold`, `forward`,
    `delete`, `history`, `space`, with retention (`settings --keep N`). A
    version can be named by its bundle's date, stamp or label as well as
    `v3`, and `mmw site serve-bundle 28oct` serves the whole mirror as it
    was after one bundle.
  - **Several roots**, each describing itself (name, network, members) and
    holding its own hostnames: new hostnames are placed on a root at apply
    time, `mmw site move` moves a repository (with every repository sharing
    its hostname) to another root, and `tidy` clears the old copy. nginx is
    generated per root, with the exact steps after each change.
  - **Roots over ssh** — key auth only, never a stored key or password. An
    ssh root behaves like a local one; mmw can push its installer there
    (`mmw site open HOST:/PATH --install …`, or offered by the TUI).
  - **HTTPS on the far side**: each root's key is made where it lives and
    only the request and certificate travel; `mmw site ca load`/`ca make`
    record the site's CA on that machine only, and `mmw site certs` signs.
- **The far-side TUI** (`mmw site manage`): a card per repository with its
  detail and versions beside it; Apply bundle (review, then a progress page
  per repository), Add root, As of (a bundle), Move, Certs and Tidy;
  Serve, Forward, Hold and Delete under the versions. Long work runs on one
  progress page with Stop where it's safe; ssh never holds the screen.
- **mmw's installer**: `mmw-<version>-<arch>.tar` installs mmw offline
  (`tar -xf … && sh mmw-<version>/install.sh`, into `~/.local/bin` or
  `--prefix`). Written by `mmw installer --out DIR`, `--installer` on
  `mmw bundle`/`mmw stage`, or "Include mmw installer" on the Transfer page —
  on by default whenever this mmw is newer than the last installer sent.
- **mmw keeps itself up to date.** On the connected side every command and
  the TUI check PyPI (cheaply, never slowing a start) and offer the update —
  `[Y/n]` at the end of a command, a dialog when the TUI opens — following
  how mmw was installed (uv tool, pipx, pip in a venv, the installer). The
  TUI comes back updated. A new major version warns and defaults to No.
  `mmw update` does it on demand; `MMW_NO_UPDATE_CHECK=1` turns it off. On
  the far side the installer next to a bundle offers the same, updating
  every ssh root with this machine, or none.
- **`mmw stage`**: a bundle laid out as hardlinks in a folder, for media
  that is mounted rather than copied; `--out -` streams a bundle to stdout.
- Python 3.10 is supported.

### Changed

- **Bundle becomes Transfer** in the TUI: a bundle (`.tar`) or a stage
  (folder), with the repositories to send picked there and the
  repositories each snapshot changed shown.
- Bundles no longer carry mmw's runtime; one made before this applies as
  usual, with a note. `--no-runtime` and `mmw site apply --allow-downgrade`
  are gone.
- Sync downloads the largest files first, so one slow file overlaps the rest
  instead of trailing alone.
- The bundle's `.sha256` is computed while the tar is written — no second
  read of the whole bundle.
- A long status message wraps onto up to three lines instead of being cut
  off.

### Fixed

- The selected sync card has its own look, never the finished green.
- An action's message in the TUI is no longer overwritten by the reload that
  follows it.

## [1.2.0]

PyPI joins APT and VS Code: mirror the whole index or a requirements list for
the Pythons, OSes and arches you choose, and stock `pip` and `uv` install from
it at pypi.org with no index flags. mmw itself is now on PyPI, every disk
operation goes through one layer that makes verify and publish markedly
faster, and TLS is on for every network by default.

Upgrading from 1.1.2: a network that never set `certs` now has TLS on. Its
next publish writes a TLS key and signing request into the tree, and its
bundles carry the private key. If transfer media must not carry a key, set
`certs = false` on that network (or turn TLS off on its Edit page) before
publishing or bundling.

### Added

- **PyPI mirroring.** A `pypi` source mirrors pypi.org filtered to targets
  (Python × platform × arch, with glibc/musl/macOS floors): either the whole
  index — every project's latest release a client at the floor can install,
  plus the older releases its dependencies require — or a requirements list
  (`requirements` inline or `requirements_file`), resolved together per
  target by the bundled uv, with build tools mirrored for anything that has
  to build from source. Anything that cannot be guaranteed lands in a
  per-unit report instead of going missing. See [docs/pypi.md](https://github.com/samikool/mirror-mirror-on-the-wall/blob/master/docs/pypi.md).
- **PyPI served at its own hostnames.** Publish lays out
  files.pythonhosted.org and pypi.org with PEP 503 HTML and PEP 691/700 JSON
  simple pages (negotiated by `Accept`), PEP 658 metadata and
  `/pypi/<name>/json`. Pages are rendered from ≤256 shards after a publish, a
  snapshot replay, or `apply.py` on the far side, so snapshots and bundles
  never carry millions of pages.
- **Network `retention`** (`current`, `forever` or `<N>d`, default `90d`):
  how long a release that left the keep set stays published.
- **PyPI in `mmw manage`:** add and edit a source, and **Check** resolves the
  unsaved requirements list for each target, showing uv's own explanation of
  any conflict. `mmw add pypi` on the command line.
- **On PyPI.** `uv tool install mirror-mirror-on-the-wall` (or `pipx install`)
  installs the `mmw` command. Every release tag uploads to PyPI the same
  files the GitHub release carries, through trusted publishing; 0.9.0–1.1.2
  are there too.
- Settings `disk_write_threads`, `disk_read_threads` and `disk_readahead`
  (8 / 16 / 16, tuned on one spinning disk; 1 / 1 / 0 is the old serial
  behaviour), editable on the Settings page.

### Changed

- **TLS is on by default** for every network (see the upgrade note above).
  An unsigned network still serves plain HTTP; `certs = false` opts out.
- **One disk I/O layer.** Linking, pruning, stats, small reads, hashing and
  the bundle archive all go through it. Measured cold on a real pool:
  `verify --stat` 2.2× and snapshot publish 1.8× faster. The bundle
  pre-flight, verify, pool prune and the VS Code reads now show progress
  and honour Stop.
- PyPI pages render on that layer's write threads, and the publish screen
  shows "PyPI pages: N/256 shards rendered" while they do. A stopped render
  finishes the interrupted shard on the next publish.
- The publish summary counts packages, as the progress bar does, with
  metadata files after: "691,244 linked, 0 already current (+ 674,243
  metadata files)". The CLI and the publish record keep the full totals.
- Faster all-of-PyPI resolve and metadata sync: parsed dependencies are
  cached per metadata body, and metadata is fetched and pooled a slice at
  a time.

### Fixed

- A PyPI or VS Code publish ended at about 51 % on the publish screen: each
  host's total counted its metadata files, the bar did not.
- The last step's line ("saving the publish record…") stayed on screen after
  a publish finished.
- A network whose sources were all dropped failed its publish with "No
  hostnames found" once TLS was on; it now skips the TLS files.

## [1.1.2]

The check flags get one name each, and pool listings are faster. Upgrading
from 1.1.1: the old flag names are removed, not aliased — a cron entry or
script that passes `--deep`, `--rehash` or `--full` now fails as an unknown
option, so update it first (see Changed).

### Changed

- **Check flags renamed, old names removed.** `mmw verify --deep` is now
  `--stat` and `--rehash` is `--hash`; `mmw publish --full` is `--recheck`.
  `mmw bundle --full` is gone — `--from none` already did the same thing.
  `--full` had meant two different things; each name now means one.
- Pool listings (publish, bundle, verify) dedupe and sort in Python rather
  than in SQLite: a 1M-file VS Code listing takes 3.7 s instead of 9.8 s.

## [1.1.1]

VS Code mirrors behave like the real Marketplace in more places, and a publish
after a sync is minutes faster. Upgrading from 1.1.0: the first VS Code sync
rewrites every extension description once (their install counts move into
one file per unit, see Fixed), and republishing afterwards updates nginx and
the gallery — restart the network's Compose stack to load them.

### Changed

- A publish or bundle that finds incomplete mirrors asks in a popup, once
  every mirror is checked: it lists them all, incomplete first with what each
  is missing, and offers **Publish anyway** / **Bundle anyway** or **Cancel**.
  It replaces the button under the report.
- Verifying mirrors before a publish or bundle shows what a long check is
  doing (listing references, reading new descriptions, checking files), so a
  VS Code mirror's minute-long check no longer looks stuck at "1 of 4".
- After a sync's last package, each mirror's card says it is saving to the
  pool database, with a spinner and how long it has taken, instead of a
  static "Committing pool references..." that looked frozen.

### Fixed

- A VS Code sync rewrote most extension descriptions every time, because each
  carried its install counts, ratings and trending scores, which move daily
  for any extension with activity. Those now live in one statistics file per
  unit (`.vscode-meta/statistics/`), and descriptions change only when the
  extension does — far fewer pool writes per sync and far fewer re-reads at
  publish. The gallery still sorts and shows install counts as before.
- A VS Code publish after a sync rebuilt the gallery catalog from scratch —
  every description re-read, and every file in the mirror listed to find
  them. On a 120k-extension mirror the catalog step went from about 5 minutes
  to 18 seconds after a sync, and from about a minute to 3 seconds when
  nothing changed. Descriptions are remembered in
  `{mirror_dir}/vscode-meta-cache/descriptions.gz`.
- VS Code's check for a newer version of each installed extension
  (`marketplace.visualstudio.com/_apis/public/gallery/vscode/{publisher}/{name}/latest`)
  is answered by the gallery. It used to fail twice per extension ("Failed to
  fetch") before VS Code fell back to a search.
- The stable desktop build also mirrors the workbench's chat registry,
  profile templates and MCP server list from `main.vscode-cdn.net`, which
  were logged as 404s at startup.
- A VS Code publish's progress ran past 100 % (e.g. 937,588 of 895,934): the
  total counted distinct file contents, while publish places one file per
  path, and VS Code serves the same bytes at many paths.
- Clicking a notification just as it timed out crashed the TUI, stopping any
  sync or publish running in it.
- Pool listings (publish, bundle, snapshot publish) build each blob's path as
  a plain string: about 8 s less per million files.

## [1.1.0]

VS Code mirrors, and a pool that stays fast at a million files. Upgrading
from 1.0: the first writable open of the pool builds new indexes once, and
the first publish of each network does one full pass before repeat
publishes become incremental. A `[[networks.select]]` key that is not a
dimension of its source's provider is now a load error (see Fixed).

### Added

- VS Code sources: `[[sources]] provider = "vscode"` mirrors Microsoft
  Marketplace extensions (top N, listed ids, or all — with dependencies),
  desktop builds and VS Code Server/CLI builds (latest + 2 previous commits).
  `mmw add vscode`, `mmw dry-run` and `mmw verify` know them; Sources and
  first-run setup in the TUI can add and edit them. Guide: `docs/vscode.md`.
- VS Code networks publish and bundle a working offline Marketplace for stock
  VS Code: payloads at Microsoft's own hostnames, a gallery service in the
  network's nginx Compose stack, nginx for seven hostnames (two wildcards),
  wildcard-capable certificates, and a `VSCODE.md` guide per network.
  Extension search, install and update work offline; so does Linux's
  **Download Update** (`code.visualstudio.com` and Microsoft's direct
  download links redirect to the mirrored builds), and VS Code's startup
  alerts are mirrored with the stable desktop build.
  `https://marketplace.visualstudio.com/` and `code.visualstudio.com` list
  what the mirror holds.
- `mmw retry-failed [--network N] [--dry-run]` retries only a VS Code
  mirror's saved list of failed downloads, without Marketplace discovery
  (TUI: **Retry missing** on Sources and Sync).
- Nginx-enabled networks include the official `nginx:latest` amd64 Docker
  image, an offline Compose setup, and network-specific instructions in
  publish outputs and bundles. Container paths are fixed at `/srv/mmw`;
  image exports are cached and frozen in snapshots.
- `make-ca.py` ships beside `sign.py`: it makes the site CA once and prints
  how to trust it on each kind of client.
- `settings.database` places the pool database (default: where it has always
  been, `{mirror_dir}/.pool/mmw.db`). Move it from Settings → **Move…** or
  `mmw move-database PATH` — e.g. onto a fast disk while the pool stays on a
  big slow one. mmw refuses to start over an existing pool whose configured
  database is missing, rather than starting an empty one.
- `mmw publish --full` rechecks every published file (the same word as
  `mmw bundle --full`); `mmw publish --take-snapshot` snapshots the network
  first. Both are toggles on the TUI's publish page, off by default.
- The TUI offers **Publish anyway** / **Bundle anyway** after the
  missing-file report, like the headless `--allow-incomplete`.

### Changed

- Repeat publishes touch only what changed: each published tree keeps a
  record (`.mmw/manifest.jsonl`, the bundle manifest's own format; `apply.py`
  writes it into applied trees too) and trusts it — no per-file checks, no
  tree walk to prune. The first publish after upgrading does one full pass.
- Pool listings read through covering indexes in checksum order: on a
  spinning disk a 1M-file listing no longer does a random read per file.
  The first writable open after upgrading builds the indexes once.
- Sync, publish, bundle and verify first read the pool database into the page
  cache when it fits in available memory (up to 90 %; reclaimable cache only).
- Repeat syncs write only the pool references that changed, and metadata work
  is batched — much less database I/O on large mirrors.
- Published trees and bundles carry the same deployable files, including
  top-level apply/signing scripts and portable private TLS assets. Publish
  snapshots remain manual; bundling current content still snapshots it
  automatically.
- Sync progress counts logical items (packages, extensions, builds) rather
  than individual files.
- The Repositories section is now called **Sources**, and Add starts by
  asking what you are adding (APT repository, VS Code, or detect from a URL /
  pasted config). Same key (`1`), same behaviour once past that first step.
- The transfer log writes at most 50 per-file lines per refresh (the counters
  keep the totals), and the transfer panel says what each step after a
  publish's files is doing.

### Fixed

- Parallel mirror units share downloads of the same file, and a restarted
  sync reuses files an interrupted one already completed.
- Initial index fetches are retried, and backoff after a server error is
  shared by every request to that server.
- An apt suite that lists a component with no indexes (a skeleton
  component) no longer fails the sync.
- `mmw -c DIR add …` now reads and writes `DIR/mmw.toml`; it used the working
  directory regardless of `-c`.
- A `[[networks.select]]` key that is not a dimension of that source's
  provider (e.g. `components = ["main"]` on an apt-flat repository) is now a
  load error. It used to load and silently publish nothing from that
  repository. Empty lists (`suites = []`) are still accepted.
- Quitting the TUI right after opening a page no longer crashes on exit.

## [1.0.0]

The first stable release. Upgrading from 0.10: if you synced in the TUI,
run `mmw verify --deep --repair` once and then `mmw sync` (see the first
Fixed entry); a config whose network `root` overlaps the mirror directory or
another network's root is now refused at load and says which.

### Added

- `mmw verify --deep` stats every pool file and `--rehash` re-hashes it — the
  only checks that see a file damaged on disk. `--repair` drops damaged files
  so the next `mmw sync` downloads them again. Run `mmw verify --repair` once
  after upgrading if you synced in the TUI before (see the first Fixed entry).

### Changed

- The release-upgrade tool tarballs (`dist-upgrader-all/`) are mirrored only
  for a source with `dist_upgrade = true`, like `meta-release`. Every Ubuntu
  `main` mirror used to carry them; the next sync and pruning publish drop
  them elsewhere.

### Fixed

- A pool file could be stored truncated under its correct checksum, and was
  then never downloaded again: two mirrors syncing at once in the TUI (amd64
  and i386 share every `Architecture: all` package) shared one partial-download
  file, and stopping the sync — or a dropped connection — at the wrong moment
  left the half-written one in the pool. Each download now has its own.
- Dropping a suite, component or architecture from a repository kept
  publishing and bundling it, frozen at its last sync, and `mmw prune` never
  freed it. It now stops being served at once and the next prune frees it.
- Renaming a network left its snapshots and bundle history under the old
  name, and removing one left them behind: no command could reach them, their
  files could never be pruned, and a later network of the same name inherited
  the old one's bundle history. Rename now carries them along and removal
  (in the TUI) removes them. Snapshots of a network deleted from `mmw.toml` by
  hand can be listed and cleared (`mmw snapshot clean -n OLD --keep 0 --yes`),
  and `mmw prune` points them out.
- A bundle with a damaged pool file shipped without it and was recorded as
  sent, so later bundles never sent that file. Such a bundle is now refused
  whole, with what to do about it.
- The TUI's Prune button with no repositories configured deleted every pool
  file no snapshot held. Prune now refuses that everywhere.
- `mmw prune --dry-run` and its confirmation prompt counted files snapshots
  still hold, promising to free more than prune then did.
- A flat repository's `Release` was downloaded at the end of the sync but its
  `Packages` at the start, unchecked against each other, so a republish in
  between published a `Release` that did not match its index. Both are now
  read up front and checked.
- Taking a snapshot did not hold the pool against a concurrent `mmw prune`,
  which could delete key files the snapshot had just stored.
- `loong64` (and `hurd-i386` next to `i386`) index files were taken into other
  architectures' mirrors.
- `mmw.toml` and the far side's `.mmw-state` are written whole: a full disk or a
  kill mid-write no longer leaves a truncated file. `max_connections` must be
  at least 1.
- A network `root` that is, or holds, `mirror_dir` had its pool deleted by the
  first pruning publish (the stale-repository sweep removed `.pool/`), and
  removing such a network in the TUI could delete it too. Two networks with
  overlapping roots pruned each other's repositories, and a `bundle_dir` inside
  a root was served and then pruned. All of these are now refused when
  `mmw.toml` loads, and publish checks its destination again (symlinks
  resolved, `--root` included).
- Two repositories whose names derive alike — NVIDIA's per-arch flat
  repositories — shared one upstream-files directory: the second never fetched
  its own extra files, and each sync pruned the other's. Each repository now
  has its own; files under the old directory are served until the next sync.
- An upstream file's 64 MiB cap is enforced while downloading, not after.
- `mmw add`: a flat repository is named as the wizard names it (with its
  arch); a tab after `deb` is accepted; a source clash or an unwritable config
  is one line on stderr, not a traceback — and config errors go to stderr.
- A flat repository with only a `Release`, or an unsigned one with only
  `Packages`, is recognised when probed; `$(ARCH)` URLs are probed in parallel.
- `mmw manage --quiet` lists what the pool holds, so a source left at "all
  arches" no longer shows zero mirrors.
- A mirror short only of index files or damaged blobs is described as such,
  not as "0 of N missing". `apply.py` replaces by-hash links atomically.
- Changing a repository's URL in the TUI left every network's selection of
  it pointing at the old URL: the network silently stopped publishing it, and
  a pruning publish then deleted its tree. The selections follow the URL now.
- Adding one URL during Setup as both a `dists/` and a flat repository closed
  the app; it is a notice now.
- A bundle's progress total counted files that ship as hardlinks to an
  identical file as full copies, so it announced the logical tree size (5.1 TB
  for a 4.65 TB tar), the bar stalled near 91% and the ETA ran long. The
  `sent` size in `mmw bundle`'s summary was overstated the same way.

## [0.10.1]

### Added

- Network snapshots: a network's exact published state, kept in the pool —
  every package, index, key and mirrored upstream file it served (keys and
  upstream files frozen into the pool). `mmw snapshot take|list|rename|delete|
  clean --keep N -n NET`; `mmw prune` never deletes a file a snapshot lists and
  frees it once the snapshot is deleted. Bundle history from before snapshots
  is imported as history-only snapshots.
- Bundles go between any two snapshots — forwards, backwards (5 → 3) or
  skipping (1 → 5): `mmw bundle -n NET --from <snapshot|none> --to <snapshot>`.
  By default from where the last bundle went to a new snapshot of now. The
  delta is exact; a full bundle repairs a far side of unknown state.
  `apply.py` prints both ends with their labels, `apply.py --status --root DIR`
  says which snapshot a mirror is at, and an out-of-order bundle names the
  exact `mmw bundle --from … --to …` to ask for.
- Publish a snapshot: `mmw publish -n NET --snapshot <ref|live> [--root DIR]`
  lays it out exactly — older packages come back, newer ones go — into the
  network's root or another directory (its nginx config points there, same
  hostnames). The pool records what each directory serves; a served snapshot
  cannot be deleted, deleting the one the last bundle went to needs `--yes`,
  and `clean` keeps both.
- Snapshots in the TUI: a Snapshots button (or `n`) on a network opens its
  Snapshots page — take (labelled, in the background), rename, delete, clean
  up (keep N, with what a prune then frees). `p` asks what to publish (live or
  a snapshot) and where; `b` asks From and To and estimates what the bundle
  sends, replacing the delta/full question. The network detail shows how many
  snapshots, what the root serves and the last bundle's ends.
- `sign.py`, shipped with every bundle of a certs network: signs every
  mirror's certificate request on the airgapped side, where the CA lives, in
  one go — mirror roots, a directory of them, or `.csr` files. Certificates
  land where the generated nginx config looks; `--out DIR` also collects
  `NAME.crt`, `NAME.key` and `ca.crt` for Nginx Proxy Manager. Needs Python 3.6+
  and `openssl` 1.1.1 or 3.x.

### Changed

- A certs network bundles without a certificate signed on the connected side;
  nothing has to come back across the airgap. Bundles carry the key, the
  signing request and `sign.py`. The generated nginx config includes
  `{root}/.mmw/tls/https*.conf`, which `apply.py` writes once a certificate
  fits the key (`apply.py --tls` right after signing), so HTTP keeps working
  until then and HTTPS turns on by itself.
- Bundles are plain `.tar` files — compression is gone, not optional. The
  payload is packages, already compressed. The manifest inside is plain too, so
  `apply.py` needs only Python: no `zstd` binary on the far side (mmw itself no
  longer needs it either). Compress a bundle yourself for transfer if you
  like; `apply.py` asks for it decompressed first. `bundle_compress` in
  `mmw.toml` is ignored and dropped on the next save; older bundles apply with
  the `apply.py` that came with them.

## [0.10.0]

### Added

- A repository can be added from the URL of a sources file — NVIDIA's install
  docs point at `…/nvidia-container-toolkit.list`. Probe URL in the TUI reads a
  `.list` / `.sources` URL like a pasted config (`$(ARCH)` included), and both
  it and `mmw add --url` keep the file as an extra file of every repository it
  names, so the vendor's own `curl …/foo.list` works against the mirror.
- Adding a single repository (probe a URL, or a pasted config naming one) has
  a Key… button: the same key page as editing — scan a directory of keyrings,
  fetch from a URL (kept as the key URL, so it is mirrored at its own path), or
  paste. Before, a key could only be set by editing the repository afterwards.

### Changed

- The TUI is one app. Repositories, Networks, Sync, Publish and Settings are
  sections in a sidebar (keys 1–5); editing happens on pages that slide in over
  the section instead of in pop-up boxes, and Esc goes back. `mmw manage`,
  `mmw publish`, `mmw sync` and `mmw init` all open it at the matching section.
  First-run setup and re-initialising (Settings → Re-initialize…, or
  `mmw init --force`) also happen inside the app; `mmw init --force` keeps the
  old `mmw.toml` until the new setup is finished.
- Sync and publish run inside the app while you browse the other sections.
  `s` on Repositories starts a sync; `p` publish, `r` dry run and `b` bundle on
  a network start the job in the Publish section. The sidebar shows their
  progress, every outcome is also shown as a notification, `x` stops either
  (it asks first), and quitting asks while one runs. The publish progress view
  is the same, now flat in its section; preparing, the dry-run estimate (with
  Publish now / Discard) and "incomplete mirrors" appear there instead of
  pop-ups. A sync and a publish can run at the same time.
- Themes: every built-in Textual theme plus your own `themes/*.toml`, chosen
  in Settings (or `theme =` in `[settings]`) and saved as you switch.
- `?` lists the keys of the page you are on. The footer shows only that
  page's own keys and fits in an 80-column terminal; `q` quits as before.
- A network's TLS certs now go wherever the network does: with `certs = true`,
  every bundle carries the signed certificate and its private key, and the far
  side serves HTTPS. The separate `bundle_tls` setting is gone; an old config's
  `bundle_tls` line is ignored and dropped on the next save. A certs network
  refuses to bundle until its certificate is signed. Keep `certs` off for a
  network whose transfer media must not hold the key.
- Sizes are shown in decimal units (1 TB = 10¹² bytes), matching drive labels
  and `df -H`. They were divided by 1024 but labelled "GB"/"TB", so every size
  read 7–9% low.

### Fixed

- A network's dry run overstated its size: files several mirrors share (an
  `Architecture: all` package is in every arch; `-security` packages are in
  `-updates`) were counted once per mirror, so a 4.5 TB network read 7.9 TB.
  Totals now count each file once — in the TUI dry run, `mmw publish
  --dry-run`, and the network detail pane's "Published" size.
- The Networks detail pane sat on "Loading…" for a published network: reading
  its published indexes takes ~23 s for a large network, and opening Networks
  started two such reads (more with every cursor move), none cancellable. Now
  the mirror list shows at once with a running count for the sizes, a read for
  a network you moved off stops, and a revisit is instant unless something was
  republished.
- A GPG key fetched from a URL in the TUI kept only the key text and dropped
  the URL, so the key was never mirrored at its own path and a vendor's
  `curl …/gpgkey` install line failed against the mirror. The URL is now kept
  as the repository's key URL. Clearing a key now clears its key URL too (the
  next sync used to fetch it straight back), and a key set only by URL no
  longer shows as "no key".
## [0.9.1]

### Added

- `extra_files` on a repository: any upstream URLs a vendor's install
  instructions fetch (a sources `.list`, a key outside the repository) are
  fetched each sync and published byte-for-byte at their own path, so the
  instructions work unchanged against the mirror. The key URL is published
  the same way. Files are kept per repository, so a network gets only its own
  repositories' files; a failed fetch keeps the last good copy, and a removed
  URL's copy is deleted. Editable in the TUI repository editor.

### Fixed

- A file beside a repository on its own host (Microsoft's
  `packages.microsoft.com/keys/`, next to `repos/code`) was removed again by
  the stale-directory sweep right after every pruning publish.

### Changed

- Releases are cut by CI from `vX.Y.Z` tags: the full test matrix runs, then the
  wheel and sdist are attached to the GitHub release.

## [0.9.0]

First public release. Prior history was not versioned.

### Added

- `mmw certs --ca CA.crt --ca-key CA.key [--days N]` signs each network's CSR
  with your CA and writes `mirror.crt` (an intermediate CA is appended as the
  chain). An encrypted CA key is prompted for, or read from
  `MMW_CA_PASSPHRASE`.
- HTTPS in the generated nginx config: once a network has a signed
  certificate, every server block also listens on 443. A certificate that
  does not match `mirror.key` is never wired in — nginx would refuse to start.
- `bundle_tls = true` (requires `certs`) carries the signed certificate and
  private key in every bundle; `apply.py` installs them 0600 under
  `{root}/.mmw/tls/` and the bundle's nginx config points at them. A
  `bundle_tls` bundle without a usable certificate refuses to start.
- `mmw certs` (and every `certs = true` publish) checks the signed certificate
  and reports, on stderr, names it no longer covers, a key mismatch, or expiry
  within 30 days.
- Repository signing keys reach clients from the mirror: every host serves
  `{root}/keys/` at `/mmw-keys/`, and a key fetched from a `gpg_key_url` is
  also published byte-for-byte at that URL's own path (a host that serves
  only a key gets a server block and a certificate name). A source with both
  an inline `gpg_key` and a `gpg_key_url` now fetches the URL too.
- The TUI edits every `mmw.toml` setting: a Settings screen (`,`) for
  `mirror_dir` and `max_connections`; repository URL, type, key group, key
  URL and per-suite components in the repository editor; and network rename
  (its certs and bundle ledger move with it) and `bundle_tls` in the network
  editor and add wizard.
- `mmw bundle`, `mmw certs` and `mmw verify` as headless commands, completing
  the verb surface — every verb now has both a TUI and a cron-safe door.
- `mmw --version`, and a global `--config PATH` so the config need not be in
  the working directory.
- `mmw prune --dry-run` and `--yes`; an interactive prune now asks before
  deleting.
- `--allow-incomplete` on `publish` and `bundle`, for knowingly shipping a
  mirror the pool cannot fully serve.
- `mmw sync --profile` now works with `--quiet` (it was silently a no-op on the
  headless run, which is the one worth profiling).
- Resumable package downloads: a retry continues with a `Range:` request rather
  than starting a multi-gigabyte file again.
- A free-space check before the download phase.
- A `.sha256` sidecar beside every bundle, so the far side can tell a bad
  transfer from a bad bundle without `mmw`.
- Cross-process pool locking: `prune` and `wipe` refuse while a sync is
  running. The lock is process-wide and acquired off the event loop — taking
  it per mirror, inline in `download_mirror`, froze the sync TUI outright.
- A help screen (`?`) and find-as-you-type (`/`) in the manage TUI.
- User documentation: getting started, airgap, configuration, CLI reference.
- CI, and a `py_compile` job keeping `apply.py` runnable on old interpreters.

### Fixed

- A `dist_upgrade` network published `changelogs.ubuntu.com/` but the nginx
  config had no server block for it, so it was never served.
- Editing a network in the TUI rebuilt it from the fields on screen, dropping
  any it does not show.
- The generated `CERTS.md` told you to hand-edit nginx files that are
  regenerated on every publish, named a site-specific CA file, and gave the
  wrong OpenSSL version for `-copy_extensions` (3.0, not 1.1.1).
- **Security: a repository could write outside the pool.** A checksum from an
  upstream `Release` file was used verbatim as a path component; only its
  *size* field had ever been validated. Checksums are now required to be hex
  digests.
- **An empty metadata set erased a mirror's index.** A CDN 503 on both
  InRelease and Release produced an empty list, which counted as a clean index
  flip and reconciled the mirror's refs down to packages alone — at exit 0. The
  Release fetch now reports failure instead of returning a short list, and an
  empty set can no longer commit.
- **`mmw prune` with no configured sources deleted the whole pool.** Refused
  outright: an empty source list cannot prove anything is unwanted.
- **`mmw sync --quiet` and `mmw dry-run` exited 0 when every mirror failed.**
- **Headless publish and bundle skipped the completeness check the TUI ran**,
  so cron could ship a bundle whose missing package only surfaced as a 404
  during `apt install` on the far side of the airgap. For publish it also meant
  pruning a live tree against an under-complete keep set.
- **`merge_sources()` narrowed "all" to whatever was imported.** Importing one
  `.sources` file into a repository mirroring every suite silently reduced it
  to one.
- **`config.save()` could write a file `config.load()` rejects**, locking the
  user out of every command.
- **A mixed `sources.list.d/` imported only the deb822 files**, silently
  dropping every one-line `.list` repository.
- Several apt-parser defects: `./` and `stable/` flat repositories parsed as
  suites, a trailing `#` comment became components, `signed-by=` was discarded
  from one-line entries, `$(ARCH)` was not resolved in deb822 URIs, and a
  separate `deb-src` stanza did not set `include_sources`.
- **`mmw bundle --out <existing file>` spun forever** at 100% CPU.
- **By-hash metadata was pooled without verifying it**, permanently, against
  the checksum already in hand.
- **A mirror's package list and its published index could come from different
  upstream snapshots.** `AptProvider` enumerated packages from the canonical
  `Packages.xz` while verifying metadata against `InRelease`, so a republish
  between the two GETs published an index listing packages that were never
  enumerated, never downloaded, and 404 for every client. Both apt providers
  now override `fetch_all` to read the index once, by hash, and reuse those
  bytes — which also stops the largest metadata file in a mirror being
  downloaded twice on every sync.
- **A pre-fetched index could be filed as a trust root.** The release/index
  split was inferred from which fields happened to be set; it is now declared
  (`MetadataFile.is_release`), so `Packages.xz` cannot be published last
  alongside `InRelease`.
- Deferred pool-writer errors were collected and never read, so a failed commit
  silently dropped up to 500 package rows.
- Dropping a repository from a network never pruned its subtree, its nginx site
  file or its keys — all three were served indefinitely.
- Duplicate network names were accepted and then crashed the Networks tab with
  a widget-ID collision.
- `EditSourceScreen` silently dropped a custom `label`.
- Wipe Pool ran `shutil.rmtree` on the event loop and told the user their data
  was being kept.
- Decompression is now bounded, so a crafted index cannot exhaust memory.
- **Eight places did blocking disk I/O on the Textual event loop**, found by
  profiling a sync that locked up and then sweeping for the pattern: the pool
  lock (per mirror, the freeze itself), `Pool()` construction in
  `SyncApp.on_mount`, `_run_pre_publish` and the prune action, `config.save`
  and `config.delete`, `keys.read_key` in the key modal, `shutil.rmtree` of a
  bundle ledger, and the last-bundled lookup on every network highlight. A test
  now fails on any direct blocking call from an event-loop handler.

### Changed

- nginx config is one self-contained `nginx/mirror.conf` instead of a
  `mirror.conf` plus a `sites/` folder. Debian's `include sites-enabled/*`
  matched the folder and nginx refused to start ("is a directory"). A pruning
  publish or bundle removes the old `sites/` files.
- A `dist_upgrade` network's certificate covers `changelogs.ubuntu.com`.
- `requires-python` lowered from 3.13 to **3.11** — nothing in the source
  needed more, and 3.13 excluded Ubuntu 24.04 and RHEL 9, the distributions
  this tool exists to mirror.
- `textual` and `pydantic` are now upper-bounded.
- Publish asks for confirmation before deleting files from a destination.
- `mmw publish` and `mmw bundle` now agree on skip semantics: naming a network
  with `-n` that has no destination is an error; meeting one while iterating
  every network is not.
- Errors go to stderr across every command.
- Destructive TUI keys moved behind modifiers; `?` and `/` gained bindings.
