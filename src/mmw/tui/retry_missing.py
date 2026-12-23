"""Retry, or only count, the PyPI and VS Code files the last sync couldn't
get: of a network, of what is ticked, or of everything — `mmw retry-failed
[-n NETWORK] [--dry-run]`."""
import asyncio

from mmw.tui import networks
from mmw.tui.ui.form import ChoiceField
from mmw.tui.ui.form_page import FormPage


async def ask_retry(page, network: str | None, ticked=([], [])) -> None:
    app = page.app
    scopes = [("What is ticked in Sources", "ticked")] if any(ticked) else []
    scopes += [("Every repository", "all"), *((f"Network {n.name}", f"net:{n.name}") for n in app.cfg.networks)]
    picked = await app.push_screen_wait(FormPage(
        "Missing files",
        [ChoiceField("Of", scopes, f"net:{network}" if network else scopes[0][1], id="retry-of"),
         ChoiceField("Do", [("Download them", "retry"), ("Only count them", "count")], "retry", id="retry-do")],
        "Start", note="PyPI and VS Code files the last sync couldn't get. Upstream's index isn't read again."))
    if picked is None:
        return
    of = picked["retry-of"]
    selection = ticked if of == "ticked" else ([], [])
    if of.startswith("net:"):
        net = next(n for n in app.cfg.networks if n.name == of.removeprefix("net:"))
        names = await asyncio.to_thread(networks.mirror_names, net, app.cfg)
        if not names:
            page.notify(f"Nothing of {net.name} has been synced yet.", severity="warning")
            return
        selection = ([], sorted(names))
    await app.start_sync(selection, retry_failed=True, dry_run=picked["retry-do"] == "count")
