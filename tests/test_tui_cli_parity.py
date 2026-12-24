"""The TUI and the CLI are one to one (AGENTS.md, "TUI and CLI parity"). Every
command and option has its place in the TUI written here, every action of a
page its command. A new one fails until it has a place too — or, for scripting
and developers only, is an exception that AGENTS.md lists."""
import importlib
import pkgutil

import pytest
import typer

import mmw.tui
from mmw import cli

# Options that are for scripts or developers: the kinds AGENTS.md excepts.
SCRIPTING = {"--quiet", "--yes", "--json"}
DEVELOPER = {"--runtime-wheel", "--profile"}
EVERYWHERE = {"--root": "Mirror › More… › Another mirror…", "--break-lock": "Mirror › More… › Break lock…"}      # mmw site …

# command → where it is in the TUI, and the options and arguments that are there with it.
CONNECTED = {
    "add": ("Sources › Add", "what --file --url --label --arch --keys-dir --dry-run --kind --platform --quality --top-n --id "
            "--ids-file --all --prerelease --python --glibc --musl --macos --sdists --req --requirements-file --folder "
            "--structured --suite --component --key --key-url --deb-src --check --contents"),
    "bundle": ("Networks › Transfer; More… › Transfer every network…", "--network --out --allow-incomplete --since --dry-run "
               "--until --bundles --repo --installer --history --whole --full"),
    "certs": ("Networks › More… › Certs", "--network --dry-run --ca --ca-key --days"),
    "dry-run": ("Sources › More… › Dry run of a sync", "--repo"),
    "history": ("Sources, Networks › More… › History", "--network --repo --since --package"),
    "history delete": ("Repository history › Delete, Delete points…", "repo when --suite --before --dry-run"),
    "history diff": ("Repository history › Changes, Compare with…", "repo a b --suite"),
    "history label": ("Repository history › More… › Label…", "repo when name --suite --clear"),
    "init": ("Setup", "--mirror-dir --max-connections --from-bundle --dry-run --force"),
    "installer": ("Networks › More… › Write mmw's installer…", "--out --network"),
    "keep": ("Settings; Sources › Edit", "value --repo --suite"),
    "manage": ("the TUI itself", ""),
    "merge": ("Sources › More… › Merge into…", "older newer --dry-run"),
    "move-database": ("Settings › Database › Move…", "path"),
    "network add": ("Networks › Add", "name --select --root --bundle-dir --retention --prune --dist-upgrade --history --certs "
                    "--nginx --runtime-arch --runtime-python --carry-key"),
    "network edit": ("Networks › Edit", "name --name --select --unselect --root --bundle-dir --retention --prune "
                     "--dist-upgrade --history --certs --nginx --runtime-arch --runtime-python --carry-key --delete-files"),
    "network list": ("Networks", ""),
    "network remove": ("Networks › Remove", "name --delete-files"),
    "packages add": ("Sources › More… › Add packages, Folder's packages; Networks › More… › Packages",
                     "paths --into --network --suite --component --resign --unsigned --on-clash"),
    "packages list": ("Sources › More… › Folder's packages; Networks › More… › Packages", "--network"),
    "packages remove": ("Sources › More… › Folder's packages; Networks › More… › Packages", "filename --into --network"),
    "packages signing": ("Networks › More… › Packages › Save", "into --network --resign --unsigned --upstream --contents "
                         "--drop-valid-until"),
    "prune": ("Sources › Prune pool; More… › Keep costs", "--dry-run --costs"),
    "publish": ("Networks › Publish, Dry run; More… › Publish every network…",
                "--network --dry-run --allow-incomplete --root --recheck --as-of"),
    "retry-failed": ("Sources › Retry missing; More… › Retry or count missing files…", "--network --dry-run --repo"),
    "settings": ("Settings", "--mirror-dir --max-connections --disk-write-threads --disk-read-threads --disk-readahead "
                 "--update-check --theme"),
    "signing-key export": ("Settings › Signing keys › Export public; More… › Export private…", "name --private"),
    "signing-key generate": ("Settings › Signing keys › Generate", "name"),
    "signing-key import": ("Settings › Signing keys › Import…", "name --file"),
    "signing-key list": ("Settings › Signing keys", ""),
    "signing-key remove": ("Settings › Signing keys › Delete", "name"),
    "source check": ("Sources › Edit › Probe, Check requirements, Look up IDs", "ref"),
    "source edit": ("Sources › Edit", "ref --name --url --label --type --suite --component --arch --suite-components --deb-src "
                    "--dist-upgrade --key --key-url --no-key --extra-file --kind --platform --quality --top-n --id --ids-file "
                    "--all --prerelease --python --glibc --musl --macos --sdists --req --requirements-file --folder "
                    "--structured --contents"),
    "source list": ("Sources", ""),
    "source remove": ("Sources › Remove", "refs"),
    "sources-file": ("Sources › More… › Sources file; Networks › Packages", "name --format --network"),
    "stage": ("Networks › Transfer › How", "--network --out --allow-incomplete --since --dry-run --until --bundles --repo "
              "--installer --history --whole --full"),
    "sync": ("Sources › Sync; More… › Dry run of a sync, Add a past point…", "--dry-run --as-of --from-url --repo"),
    "update": ("Settings › Update mmw…", ""),
    "verify": ("Sources › More… › Verify pool…, Check points", "--points --network --stat --hash --repair"),
    "wipe": ("Sources › Wipe pool", ""),
}
FAR = {
    "site adopt": ("Mirror › Adopt…", "path --repo --as --key --dry-run"),
    "site adopted": ("Mirror › More… › Adopted trees", "--remove"),
    "site apply": ("Bundles › Apply bundle…", "src --forward --forward-all --dry-run --deploy --hold"),
    "site bundle": ("Bundles › Send history…", "--to --out --repo --since --all --dry-run"),
    "site ca load": ("Serving › Sign certificates; More… › Another CA…", "--cert --key"),
    "site ca make": ("Serving › Sign certificates; More… › Another CA…", "--out --name --encrypt"),
    "site ca show": ("Serving", ""),
    "site certs": ("Serving › Sign certificates; More… › Sign certificates with…", "--days --force --out"),
    "site check-signatures": ("Mirror › More… › Check signatures", "--key"),
    "site clean": ("Repositories › More… › Clean up", "--dry-run"),
    "site combine": ("Repositories › More… › Combine… (and its Save, Reapply, Start again, Stop); Block a package…; the "
                     "repository's details", "repo whens --track --key --arch --component --block --unblock --again --stop "
                     "--list"),
    "site delete": ("Repositories › Delete", "repo version --track"),
    "site diff": ("Repositories › Changes; More… › Compare with…", "repo a b --track"),
    "site forward": ("Repositories › Forward; More… › Forward every held one", "repo --all"),
    "site history": ("Repositories", "repo --package"),
    "site hold": ("Repositories › Hold", "repo"),
    "site keep": ("Repositories › More… › Suite settings", "repo --track value"),
    "site label": ("Repositories › More… › Label…", "repo version name --clear --track"),
    "site lag": ("Repositories › More… › Suite settings", "repo --track value"),
    "site local add": ("Mirror › Local instances…", "path --network"),
    "site local list": ("Mirror › Local instances…", ""),
    "site local remove": ("Mirror › Local instances…", "network"),
    "site local update": ("Mirror › Local instances…; Serving › More… › Update local", ""),
    "site manage": ("the TUI itself", ""),
    "site merge": ("Repositories › More… › Merge into…", "older newer --dry-run --abandon"),
    "site move": ("Mirror › Move…", "repo to_root"),
    "site open": ("Mirror › Add root…; Repositories › Open a mirror…", "path --install --new"),
    "site packages add": ("Repositories › More… › Packages, New PyPI mirror from a folder…",
                          "paths --repo --suite --component --resign --unsigned --on-clash"),
    "site packages list": ("Repositories › More… › Packages", ""),
    "site packages remove": ("Repositories › More… › Packages", "filename --repo"),
    "site packages signing": ("Repositories › More… › Packages", "repo --resign --unsigned --upstream --contents "
                              "--drop-valid-until"),
    "site roots": ("Mirror; Serving", ""),
    "site serve": ("Repositories › Serve; More… › Serve as of a date…", "repo version --track"),
    "site serve-bundle": ("Bundles › As of…", "when"),
    "site settings": ("Settings", "--keep --keep-all --auto-clean --dated --costs --lag"),
    "site signing-key export": ("Serving › Signing keys…", "name --private"),
    "site signing-key generate": ("Serving › Signing keys…", "name"),
    "site signing-key import": ("Serving › Signing keys…", "name --file"),
    "site signing-key list": ("Serving › Signing keys…", ""),
    "site signing-key remove": ("Serving › Signing keys…", "name"),
    "site sources-file": ("Repositories › More… › Packages", "repo --format"),
    "site space": ("Mirror; Repositories", ""),
    "site status": ("Repositories", ""),
    "site tidy": ("Mirror › More… › Tidy", ""),
    "site update": ("Settings › Update mmw…", "src"),
    "site verify": ("Mirror › Verify…", "--points --repair"),
}

# page → its keyed actions, each with its command ("-": moving about, nothing to run).
ACTIONS = {
    "RepositoriesPage": {
        "tick": "-", "tick_all": "-", "find": "-", "add": "add", "edit": "source edit", "remove": "source remove",
        "prune": "prune", "wipe": "wipe", "sync": "sync", "retry_failed": "retry-failed", "sources_file": "sources-file",
        "add_packages": "packages add", "keep_costs": "prune", "past_point": "sync", "history": "history",
        "check_points": "verify", "verify_pool": "verify", "merge_into": "merge", "dry_run": "dry-run",
        "retry_by": "retry-failed", "folder_packages": "packages list"},
    "NetworksPage": {
        "add": "network add", "edit": "network edit", "remove": "network remove", "verb('dry_run')": "publish",
        "verb('publish')": "publish", "verb('bundle')": "bundle", "certs": "certs", "packages": "packages signing",
        "history": "history", "publish_all": "publish", "transfer_all": "bundle", "retry": "retry-failed",
        "installer": "installer"},
    "HistoryPage": {
        "publish_row": "publish", "transfer_row": "bundle", "changes_row": "history diff", "delete_row": "history delete",
        "find": "history", "compare_row": "history diff", "label_row": "history label", "delete_points": "history delete"},
    "SyncSection": {"stop": "-"}, "PublishSection": {"stop": "-"},
    "SigningKeysPage": {"export_private": "signing-key export", "save_shown": "signing-key export"},
    "SiteHomePage": {
        "serve": "site serve", "forward": "site forward", "hold": "site hold", "delete": "site delete",
        "clean_up": "site clean", "packages": "site packages signing", "combine": "site combine", "block": "site combine",
        "merge_into": "site merge", "suite_settings": "site keep", "changes": "site diff", "find": "site history",
        "label": "site label", "refresh": "-", "pypi_from_folder": "site packages add", "serve_date": "site serve",
        "forward_all": "site forward", "compare": "site diff"},
    "BundlesSection": {"apply": "site apply", "serve_bundle": "site serve-bundle", "export": "site bundle"},
    "MirrorSection": {
        "adopt": "site adopt", "add_root": "site open", "move": "site move", "verify": "site verify",
        "adopted": "site adopted", "tidy": "site tidy", "check_signatures": "site check-signatures",
        "local_instances": "site local list", "break_lock": "site verify", "another_mirror": "site open"},
    "ServingSection": {
        "certs": "site certs", "signing_keys": "site signing-key list", "certs_with": "site certs",
        "another_ca": "site ca load", "local_update": "site local update"},
    "LocalInstancesPage": {"add": "site local add", "remove": "site local remove", "update": "site local update"},
    "PlacePage": {"toggle": "site apply", "cycle": "site apply", "add": "site apply"},
}


def _commands(command=None, path=()):
    command = command or typer.main.get_command(cli.app)
    subs = getattr(command, "commands", None)
    if subs is None or (path and command.invoke_without_command):
        yield " ".join(path), {
            p.name if p.param_type_name == "argument" else next((o for o in p.opts if o.startswith("--")), p.opts[0])
            for p in command.params if p.name != "help" and not getattr(p, "hidden", False)}
    for name, sub in (subs or {}).items():
        if not sub.hidden:
            yield from _commands(sub, (*path, name))


COMMANDS = dict(_commands())


def test_every_command_has_its_place_in_the_tui():
    assert set(COMMANDS) == set(CONNECTED) | set(FAR)


@pytest.mark.parametrize("command", sorted({**CONNECTED, **FAR}))
def test_every_option_has_its_place_in_the_tui(command):
    where, options = {**CONNECTED, **FAR}[command]
    excepted = SCRIPTING | DEVELOPER | (set(EVERYWHERE) if command.startswith("site ") else set())
    assert where and COMMANDS[command] - excepted == set(options.split())


def _pages():
    for m in pkgutil.walk_packages(mmw.tui.__path__, "mmw.tui."):
        importlib.import_module(m.name)
    from mmw.tui.ui.page import Page
    todo, out = [Page], {}
    while todo:
        for sub in todo.pop().__subclasses__():
            todo.append(sub)
            if sub.__module__.startswith("mmw.") and sub.__dict__.get("BINDINGS"):
                out[sub.__name__] = sub
    return out


def test_every_action_of_a_page_has_its_command():
    pages = _pages()
    assert {n: {b.action for b in p.BINDINGS} for n, p in pages.items()} == {n: set(a) for n, a in ACTIONS.items()}
    named = {c for actions in ACTIONS.values() for c in actions.values()} - {"-"}
    assert named <= set(COMMANDS), named - set(COMMANDS)


def test_no_action_is_reachable_only_by_a_hidden_key():
    """Off the footer (show=False) means under More…, or a button that runs it."""
    import inspect
    import re
    for name, page in _pages().items():
        source = inspect.getsource(inspect.getmodule(page)).replace("'", '"')
        for b in page.BINDINGS:
            if not b.show and b.action not in page.MORE:
                pressed = re.search(rf'@on\(Button[^\n]*\n    (async )?def action_{b.action}\b', source)
                called = f"self.action_{b.action}()" in source
                mapped = re.search(rf'"btn-[a-z-]+": "{b.action}"', source)
                assert pressed or called or mapped or b.action in ("serve",), f"{name}: {b.key} {b.action}"
