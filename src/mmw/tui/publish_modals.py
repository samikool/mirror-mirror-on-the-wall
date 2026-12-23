"""The certs page — the one Networks verb that is a page flow.

Publish / dry run / bundle progress is `tui/transfer.py` (the Publish section)."""
from dataclasses import dataclass
from pathlib import Path

from textual import on
from textual.app import ComposeResult
from mmw.core import disk_io
from mmw.tui.ui.markup import escape
from textual.widgets import Label

from mmw.tui.ui.form import Form, Heading, PathField, TextField, ToggleField
from mmw.tui.ui.page import Page
from mmw.tui.ui.widgets import Button


@dataclass(frozen=True)
class CertsChoice:
    ca: "Path | None" = None
    ca_key: "Path | None" = None
    days: int = 730
    every: bool = False


class CertsPage(Page):
    """Generate a private key + CSR for a network's hostnames, and sign it
    when a CA is given: a preview (Generate → CertsChoice), or the result of
    generating (Close)."""

    def __init__(self, network_name: str, hostnames: list[str],
                 key_path: "Path | None" = None, cnf_path: "Path | None" = None,
                 csr_path: "Path | None" = None, md_path: "Path | None" = None,
                 error: str = "", every: "list[str] | tuple" = ()):
        """`every`: the networks with certs on, offered together when there are several."""
        super().__init__()
        self._every = list(every)
        self.TITLE = f"TLS certificates — {network_name}"
        self._network_name = network_name
        self._hostnames = hostnames
        self._key_path = key_path
        self._cnf_path = cnf_path
        self._csr_path = csr_path
        self._md_path = md_path
        self._error = error

    def compose_body(self) -> ComposeResult:
        if self._error:
            yield Label(f"[$mmw-error]✗ {escape(self._error)}[/]", classes="error-line")
            return
        if self._key_path:
            yield Label("[$mmw-ok]✓ Files written[/]", classes="success-line")
            for label, path in (("Key", self._key_path), ("Cfg", self._cnf_path),
                                ("CSR", self._csr_path), ("Docs", self._md_path)):
                yield Label(f"[dim]{label + ':':<5}[/] [$mmw-path]{escape(str(path))}[/]",
                            classes="path-line")
            yield Heading(f"{len(self._hostnames)} hostnames covered")
        else:
            yield Form(
                PathField("CA certificate", "", id="certs-ca", dirs_only=False, suffixes=(".crt", ".pem", ".cer"),
                          browse_title="The CA's certificate",
                          hint="Optional: sign with your CA now (mmw certs --ca). Empty: only the key and the request."),
                PathField("CA key", "", id="certs-ca-key", dirs_only=False, suffixes=(".key", ".pem"),
                          browse_title="The CA's private key", hint="Read to sign, never copied; its passphrase is asked for."),
                TextField("Valid for (days)", "730", id="certs-days", integer_min=1, integer_max=36500,
                          hint="How long the signed certificate is good for."),
                *([ToggleField("Every network", False, id="certs-every",
                               hint="Do the same for each network with TLS certs on: " + ", ".join(self._every))]
                  if len(self._every) > 1 else []))
            yield Heading(f"{len(self._hostnames)} hostnames to include")
        for h in self._hostnames:
            yield Label(escape(h), classes="host-entry")
        if self._key_path:
            yield Label(f"Send [b]{escape(self._csr_path.name)}[/] to your CA machine and "
                        "follow [b]CERTS.md[/].", classes="path-line")

    def compose_actions(self) -> ComposeResult:
        if self._key_path or self._error:
            yield Button("Close", variant="primary", id="btn-close", compact=True)
        else:
            yield Button("Cancel", id="btn-close", compact=True)
            yield Button("Generate", variant="primary", id="btn-generate", compact=True)

    @on(Button.Pressed, "#btn-close")
    def _close(self) -> None:
        self.dismiss(False)

    @on(Button.Pressed, "#btn-generate")
    def _generate(self) -> None:
        form = self.query_one(Form)
        if wrong := form.errors():
            self.set_status(wrong[0], "error")
            return
        v = form.values()
        if bool(v["certs-ca"]) != bool(v["certs-ca-key"]):
            self.set_status("A CA is both files: its certificate and its private key.", "error")
            return
        ca, key = (Path(v[k]).expanduser() if v[k] else None for k in ("certs-ca", "certs-ca-key"))
        for path in (ca, key):
            if path is not None and not disk_io.ops.is_file(path):
                self.set_status(f"{path}: no such file", "error")
                return
        self.dismiss(CertsChoice(ca, key, v["certs-days"], bool(v.get("certs-every"))))
