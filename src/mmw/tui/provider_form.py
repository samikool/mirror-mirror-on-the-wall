"""Validated provider form state and its shared, metadata-driven controls."""
import copy

from pydantic import TypeAdapter, ValidationError
from textual import on
from textual.app import ComposeResult
from textual.containers import Vertical
from textual.widgets import Checkbox, Input, Label, Select, TextArea

from mmw.core import config
from mmw.core.words import words
from mmw.providers import get_provider
from mmw.tui.pick import PickPage
from mmw.tui.ui.form import (
    ActionField, ChoiceField, Form, PathField, TextAreaField, TextField, ToggleField,
)
from mmw.tui.ui.form import Heading
from mmw.tui.ui.page import Page
from mmw.tui.ui.widgets import Button
from mmw.tui.wizard_steps import WizardStep


# A `signing-key` field's "make one" choice: on save, a key named after the
# source is generated (or reused, when one by that name exists).
NEW_KEY = "__generate__"


def parse_top_n(text: str) -> int | None:
    text = text.strip()
    if not text:
        return None
    if not text.isascii() or not text.isdecimal() or int(text) < 1:
        raise ValueError("Top N must be a positive whole number or blank.")
    return int(text)


def parse_ids(text: str) -> list[str]:
    return list(dict.fromkeys(line.split("#", 1)[0].strip().lower()
                             for line in text.splitlines() if line.split("#", 1)[0].strip()))


class ProviderFormDraft:
    def __init__(self, source):
        self.data = copy.deepcopy(source.model_dump())

    def set_value(self, path, value):
        if path == "extensions.ids" and isinstance(value, str):
            value = parse_ids(value)
        node = self.data
        keys = path.split(".")
        for key in keys[:-1]:
            node = node[key]
        node[keys[-1]] = copy.deepcopy(value)

    def to_source(self):
        return TypeAdapter(config.AnySource).validate_python(copy.deepcopy(self.data))


class ProviderSourceForm(Vertical):
    def __init__(self, source, *, existing_names=None):
        super().__init__()
        self.source = source
        self.draft = ProviderFormDraft(source)
        self.existing_names = set(existing_names or ()) - {source.name}
        self.fields = get_provider(source.provider).fields

    @staticmethod
    def control_id(path):
        return "vs-" + path.removeprefix("extensions.").replace("_", "-")

    def compose(self) -> ComposeResult:
        with Form():
            for field in self.fields:
                cid = self.control_id(field.path)
                value = self.draft.data
                for key in field.path.split("."):
                    value = value[key]
                if field.kind == "multi":
                    yield ActionField(field.label, ", ".join(value) or "all", "Choose…", id=cid,
                                      summary_id=cid + "-summary", hint=field.hint)
                elif field.kind == "toggle":
                    yield ToggleField(field.label, value, id=cid, hint=field.hint)
                elif field.kind == "textarea":
                    yield TextAreaField(field.label, "\n".join(value), id=cid, hint=field.hint)
                elif field.kind == "path":
                    yield PathField(field.label, value or "", id=cid, hint=field.hint,
                                    browse_title=f"Choose the {field.label.lower()}")
                elif field.kind == "signing-key":
                    options, chosen = self._key_options(value)
                    yield ChoiceField(field.label, options, chosen, id=cid, hint=field.hint)
                else:
                    yield TextField(field.label, "" if value is None else str(value), id=cid, hint=field.hint)

    def _keyring(self):
        cfg = getattr(self.app, "cfg", None)
        if cfg is None:
            return None
        from mmw.core.signing import Keyring
        return Keyring(cfg.settings.mirror_dir)

    def _key_options(self, current: str) -> tuple[list[tuple[str, str]], str]:
        from mmw.core.signing import SigningError
        names: list[str] = []
        keyring = self._keyring()
        if keyring is not None:
            try:
                names = [k.name for k in keyring.list()]
            except SigningError:
                pass                       # no gpg: only "generate" is offered, and says why on save
        options = [(n, n) for n in names]
        if current and current != NEW_KEY and current not in names:
            options.append((f"{current} (not in mmw's keyring)", current))
        options.append(("Generate a new key, named after this source", NEW_KEY))
        return options, current if current else NEW_KEY

    def _with_key(self, source):
        """A source whose key is still "generate one": make it now, named after
        the source (an existing key of that name is used as it is)."""
        from mmw.core.signing import SigningError
        if getattr(source, "key", None) != NEW_KEY:
            return source
        keyring = self._keyring()
        if keyring is None:
            raise ValueError("Set the pool directory in Settings first — keys are kept there.")
        try:
            if source.name not in {k.name for k in keyring.list()}:
                keyring.generate(source.name)
                self.app.notify(f"Generated signing key {source.name!r}.")
        except SigningError as exc:
            raise ValueError(str(exc)) from None
        source.key = source.name
        self.draft.set_value("key", source.name)
        return source

    def focus_first(self):
        self.query_one("#vs-name", Input).focus()

    @on(Button.Pressed)
    def _pick_pressed(self, event):
        field = next((f for f in self.fields if f.kind == "multi"
                      and event.button.id == self.control_id(f.path)), None)
        if field is not None:
            event.stop()
            self.run_worker(self._pick(field), group="provider-pick", exclusive=True)

    async def _pick(self, field):
        cid = self.control_id(field.path)
        chosen = await self.app.push_screen_wait(PickPage(
            field.label, "Empty means all; Cancel keeps your previous choice.",
            list(field.choices), self.draft.data[field.path]))
        if chosen is not None:
            self.draft.set_value(field.path, chosen)
            self.query_one("#field-" + cid, ActionField).set_summary(", ".join(chosen) or "all")
            self.post_message(self.Changed())
        self.query_one("#" + cid).focus()

    from textual.message import Message

    class Changed(Message):
        pass

    @on(Input.Changed)
    @on(TextArea.Changed)
    @on(Checkbox.Changed)
    @on(Select.Changed)
    def _changed(self):
        self.post_message(self.Changed())

    def get_source(self, *, focus_errors=True):
        for field in self.fields:
            if field.kind == "multi":
                continue
            widget = self.query_one("#" + self.control_id(field.path))
            if field.kind in ("toggle", "signing-key"):
                value = widget.value
            elif field.kind == "textarea":
                value = widget.text
            else:
                value = widget.value.strip()
                if field.kind == "optional-positive-int":
                    try:
                        value = parse_top_n(value)
                    except ValueError:
                        if focus_errors:
                            widget.focus()
                            widget.scroll_visible()
                        raise
            self.draft.set_value(field.path, value)
        try:
            source = self.draft.to_source()
        except ValidationError as exc:
            location = [str(part) for part in exc.errors()[0]['loc'] if isinstance(part, str)]
            if location and location[0] == self.source.provider:
                location.pop(0)
            path = '.'.join(location)
            if path == 'extensions':
                path = 'extensions.ids'  # ExtensionSelection's model validator checks IDs.
            field = next((f for f in self.fields if path == f.path or path.startswith(f.path + '.')), None)
            if field is not None and focus_errors:
                widget = self.query_one('#' + self.control_id(field.path))
                widget.focus()
                widget.scroll_visible()
            raise
        if not source.name or source.name in self.existing_names:
            if focus_errors:
                self.focus_first()
            raise ValueError("Choose a nonempty, unique source name.")
        return source

    def get_source_for_save(self):
        """`get_source`, then make the signing key it asks for, if it asks."""
        return self._with_key(self.get_source())


class ProviderStep(WizardStep):
    """A provider's Add step: its editor, under a heading, with a note when
    adding replaces the config's existing source of that provider."""

    def __init__(self, editor, *, heading: str, replaces: str | None, error_id: str):
        super().__init__()
        self.editor = editor
        self._heading, self._replaces, self._error_id = heading, replaces, error_id

    def compose(self):
        yield Heading(self._heading)
        if self._replaces:
            yield Label(self._replaces, markup=False)
        yield self.editor
        yield Label("", id=self._error_id, markup=False)

    def focus_first(self):
        self.editor.form.focus_first()

    def get_sources(self):
        try:
            return [self.editor.form.get_source_for_save()]
        except ValueError as exc:
            self.query_one("#" + self._error_id, Label).update(words(exc))
            return []


class ProviderEditPage(Page):
    """A provider's Edit page around its editor: Cancel, or Save the source
    (through `save_source` when given, before dismissing)."""

    def __init__(self, editor, *, title: str, save_source=None):
        super().__init__()
        self.TITLE = title
        self.save_source = save_source
        self.editor = editor

    def compose_body(self):
        yield self.editor

    def compose_actions(self):
        yield Button("Cancel", id="btn-cancel", compact=True)
        yield Button("Save ✓", id="btn-save", variant="primary", compact=True)

    @on(Button.Pressed, "#btn-cancel")
    def _cancel(self):
        self.dismiss(None)

    @on(Button.Pressed, "#btn-save")
    async def _save(self):
        try:
            source = self.editor.form.get_source_for_save()
        except ValueError as exc:
            self.set_status(words(exc), "error")
            return
        if self.save_source is not None:
            try:
                await self.save_source(source)
            except Exception as exc:
                self.set_status(f"Not saved: {words(exc)}", "error")
                return
        self.dismiss(source)
